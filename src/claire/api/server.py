"""Claire HTTP API와 graph UI를 제공하는 ASGI 애플리케이션.

Starlette는 라우팅/응답 계층만 담당하고 Uvicorn은 단일 worker로 실행한다. 외부 Reverse Proxy는 TLS와 public hostname을 담당하지만, 애플리케이션은 forwarded header를 신뢰하지 않고 설정된 public URL의 authority를 직접 검증한다.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import contextvars
import dataclasses
from dataclasses import replace
import hashlib
import html
import json
import logging
import math
import re
import sqlite3
import string
import time
from collections import Counter
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime, timezone
import mimetypes
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode, urlsplit

from pydantic import ValidationError
from starlette.applications import Starlette
from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    PlainTextResponse,
    RedirectResponse,
    Response,
    StreamingResponse,
)
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles
from starlette.types import ASGIApp

from ..core import ids
from ..accounts import provider_policy as policy
from ..accounts import server_tier
from ..core.config import Settings, get_settings
from ..i18n import get_locale
from ..i18n import t as _t
from ..i18n.catalog import LOCALES_DIR
from ..ingest.extraction_mode import available_extraction_modes, parse_extraction_mode
from ..ingest.pipeline import IngestReport
from ..ingest.report_json import report_to_dict
from ..ingest.service import IngestService, IngestServicePool
from ..core.secret_scrub import install_log_scrubber, scrub_exception, scrub_text
from ..collaboration import contributions
from ..collaboration import cases
from ..collaboration import case_events
from ..collaboration import case_webhooks
from ..collaboration import theme_judgement
from ..collaboration import reputation
from ..collaboration import auto_contribution
from ..collaboration import worldview
from ..notifications import events as notification_events
from ..accounts import kb_access
from ..store import kb_cases
from ..store import permalinks
from ..store.media import MediaStoreError, get_media_store
from .activitypub_accept import prefers_activitypub
from ..store import document_renditions as renditions_store
from ..federation import remote_renditions
from ..federation.notes import normalize_handle as note_handle
from ..extract.rendition_templates import ADDITIONAL_RENDITION_TEMPLATES, PRIMARY_RENDITION_TEMPLATE, RENDITION_TEMPLATE_IDS
from ..accounts import connections as home_connections_mod
from ..accounts import user_home as user_home_mod
from ..store import accounts as accounts_store
from ..store import auth_db
from .routes import (
    FONTS,
    build_client_extraction_routes,
    build_interaction_timing_routes,
    build_providers_limits_routes,
    build_public_about_routes,
    build_public_site_routes,
    build_reference_routes,
)
from .v1 import build_v1_routes
from .v1._context import V1Context
from ..store import client_db
from ..store import kb_collab
from ..store import themes as themes_store
from ..store import federation as federation_store
from ..store import federation_client as federation_client_store
from ..store import federation_notes as notes_store
from ..federation import known_servers
from ..federation import portable
from ..federation.knowledge import remote_kbs
from ..federation.knowledge import grants as kf_grants
from ..federation.knowledge import offers as kf_offers
from ..store import db as dbm
from ..store.public_index import SqlitePublicIndexStore
from ..store.temporal import TemporalValidationError, normalize_utc_instant
from ..store.queries import theme_summary
from ..store import layer_bridges
from ..store.knowledge_base import KnowledgeBaseInfo, KnowledgeBaseManager, KnowledgeBaseNotFound, allowed_seed_kb_ids, get_kb_manager, resolve_seed_entities
from .accounts_routes import build_account_routes, clean_purged_account_sign_in_rows, import_idp_client_secrets, prepare_auth_db, prepare_client_db
from .accounts_routes.idp_status import end_sessions_of_accounts_without_grant as end_idp_sessions_without_grant
from .accounts_routes.idp_status import run_scheduler as _idp_status_scheduler
from .accounts_routes import common as accounts_common
from .accounts_routes.common import same_origin
from . import public_kb_routes
from .routes.public_about import build_public_hero_context
from .routes.public_observatory import build_federation_observatory_snapshot, render_observatory_stage_html, render_observatory_themes_html
from .citation_tags import render_citation_tags
from . import collections
from . import contributions_routes
from .namespace import SqliteNamespaceDirectory, _public_origin, kb_base_path, namespace_link, request_namespace
from .principal import PRINCIPAL_STATE_KEY, Principal, request_principal
from .response_cache import DbBodyCache
from ..ontology.label_language import display_label
from .mcp_tools import build_mcp_app
from ..core.ports import get_document_renderer, get_slide_renderer, get_web_ui_renderer
from .static_assets import BundleStaticFiles
from .security import (
    INGEST_REQUEST_MAX_BYTES,
    MAX_REQUEST_BODY,
    ErrorBoundaryMiddleware,
    LargePayloadBusy,
    LargePayloadGuard,
    WebRuntimeConfig,
    _validate_oauth_token,
    _validate_session,
    lookup_route_rule,
    read_json_body,
    read_session_cookie,
    request_auth_scope,
    request_id,
    request_origin_kind,
    resolve_optional_session_principal,
    step_up_response,
    wrap_listeners,
    wrap_public_web_app,
)

log = logging.getLogger("claire.api")
# The account of the requester in a shared knowledge base, for the provider context of the request (set by ``_get_theme_ctx``).
_kb_acting_account: contextvars.ContextVar[int | None] = contextvars.ContextVar("claire_kb_acting_account", default=None)
# 계정 자동 백업 주기 검사(초). 백업 주기 자체는 계정 정책(매일·매주)이 정한다.
ACCOUNT_BACKUP_SCHEDULER_START_DELAY = 60.0
ACCOUNT_BACKUP_SCHEDULER_INTERVAL = 600.0
_IMAGE_PATH_RE = re.compile(
    r"^images/[A-Za-z0-9_.-]+\.(?:jpg|jpeg|png|webp|gif)$"
)
_MAX_SEARCH_QUERY_LENGTH = 2000
_MAX_SEARCH_RESULTS = 50
_MAX_ANONYMOUS_SEARCH_RESULTS = 20
_MAX_EXPENSIVE_JOBS = 4
_MAX_ANONYMOUS_SEARCH_JOBS = 4
_PROGRESS_QUEUE_SIZE = 64

_sitemap_cache: dict[str, tuple[float, str, bytes]] = {}


def _load_document_merge_view(
    conn: sqlite3.Connection,
    *,
    document_id: str,
    kb: KnowledgeBaseInfo,
    is_member: bool,
    hides_sources: bool,
) -> dict[str, Any] | None:
    """Build permalink merge view metadata (Section 8.2/8.3) for ``document_id`` without redirecting."""
    from ..store.queries import documents_with_hidden_source

    state_row = conn.execute(
        "SELECT merge_id, role FROM document_merge_state WHERE document_id=? AND kb_id=?",
        (document_id, kb.id),
    ).fetchone()
    if state_row is None:
        return None
    merge_id = int(state_row["merge_id"])
    role = str(state_row["role"])
    merge_row = conn.execute(
        "SELECT id, kind, representative_document_id, compiled_document_id, split_at, split_reason FROM document_merges WHERE id=?",
        (merge_id,),
    ).fetchone()
    if merge_row is None:
        return None
    kind = str(merge_row["kind"])
    split_reason = str(merge_row["split_reason"]) if merge_row["split_reason"] else None

    member_rows = conn.execute(
        "SELECT mm.document_id, mm.position, d.title, d.url, d.hidden FROM document_merge_members mm LEFT JOIN documents d ON d.id = mm.document_id WHERE mm.merge_id=? ORDER BY mm.position ASC, mm.document_id ASC",
        (merge_id,),
    ).fetchall()
    all_member_ids = [str(r["document_id"]) for r in member_rows]
    hidden_source_ids: set[str] = set()
    if hides_sources and kb.account_id is not None and all_member_ids:
        hidden_source_ids = documents_with_hidden_source(conn, account_id=int(kb.account_id), kb_id=kb.id, document_ids=all_member_ids)

    def _doc_ref(target_id: str, title: str | None) -> dict[str, Any]:
        tok = permalinks.ensure_document(conn, target_id, kb.id)
        return {"id": target_id, "title": str(title or "(제목 없음)"), "permalink": permalinks.permalink_path(tok)}

    representative: dict[str, Any] | None = None
    compiled_document: dict[str, Any] | None = None
    successor: dict[str, Any] | None = None
    copies: list[dict[str, Any]] = []
    parts: list[dict[str, Any]] = []
    obo_relation: str | None = None

    if role == "copy" and merge_row["representative_document_id"]:
        rep_id = str(merge_row["representative_document_id"])
        rep_row = conn.execute("SELECT id, title, hidden FROM documents WHERE id=? AND kb_id=?", (rep_id, kb.id)).fetchone()
        if rep_row is not None and (is_member or not bool(rep_row["hidden"])):
            representative = _doc_ref(rep_id, rep_row["title"])
    elif role == "part" and merge_row["compiled_document_id"]:
        comp_id = str(merge_row["compiled_document_id"])
        comp_row = conn.execute("SELECT id, title, hidden FROM documents WHERE id=? AND kb_id=?", (comp_id, kb.id)).fetchone()
        if comp_row is not None and (is_member or not bool(comp_row["hidden"])):
            compiled_document = _doc_ref(comp_id, comp_row["title"])
    elif role == "representative":
        for row in member_rows:
            mid = str(row["document_id"])
            if mid == document_id or (not is_member and bool(row["hidden"])):
                continue
            if row["title"] is None and row["url"] is None:
                continue
            url_val = None if mid in hidden_source_ids else (str(row["url"]) if row["url"] else None)
            copies.append({**_doc_ref(mid, row["title"]), "url": url_val})
    elif role in ("compiled", "retired"):
        for row in member_rows:
            mid = str(row["document_id"])
            if not is_member and bool(row["hidden"]):
                continue
            if row["title"] is None and row["url"] is None:
                continue
            url_val = None if mid in hidden_source_ids else (str(row["url"]) if row["url"] else None)
            parts.append({**_doc_ref(mid, row["title"]), "position": int(row["position"]), "url": url_val})
        if role == "retired":
            if split_reason == "superseded":
                succ_row = conn.execute(
                    "SELECT id, compiled_document_id FROM document_merges WHERE supersedes=? ORDER BY id DESC LIMIT 1",
                    (merge_id,),
                ).fetchone()
                if succ_row is not None and succ_row["compiled_document_id"]:
                    succ_id = str(succ_row["compiled_document_id"])
                    succ_doc = conn.execute("SELECT id, title, hidden FROM documents WHERE id=? AND kb_id=?", (succ_id, kb.id)).fetchone()
                    if succ_doc is not None and (is_member or not bool(succ_doc["hidden"])):
                        successor = {**_doc_ref(succ_id, succ_doc["title"]), "obo_relation": "replaced_by"}
                        obo_relation = "replaced_by"
            if obo_relation is None:
                obo_relation = "consider"

    conn.commit()
    return {
        "id": merge_id,
        "kind": kind,
        "role": role,
        "split_reason": split_reason,
        "obo_relation": obo_relation,
        "representative": representative,
        "compiled_document": compiled_document,
        "successor": successor,
        "copies": copies,
        "parts": parts,
        "member_count": len(all_member_ids),
    }


def _render_document_merge_html(merge_view: dict[str, Any] | None) -> str:
    """Render server HTML banners and member lists for merged, compiled, and retired documents (Section 8.2)."""
    if not merge_view:
        return ""
    merge_id = int(merge_view["id"])
    role = str(merge_view["role"])
    if role == "copy":
        rep = merge_view.get("representative")
        if not rep:
            return ""
        href = html.escape(str(rep["permalink"]), quote=True)
        title = html.escape(str(rep["title"]), quote=True)
        return f'<aside class="sc-merge-banner" data-merge-role="copy" data-merge-id="{merge_id}" role="note"><span>Duplicate copy. Representative document: </span><a href="{href}">{title}</a></aside>'
    if role == "part":
        comp = merge_view.get("compiled_document")
        if not comp:
            return ""
        href = html.escape(str(comp["permalink"]), quote=True)
        title = html.escape(str(comp["title"]), quote=True)
        return f'<aside class="sc-merge-banner" data-merge-role="part" data-merge-id="{merge_id}" role="note"><span>Part of compiled document: </span><a href="{href}">{title}</a></aside>'
    if role == "representative":
        copies = merge_view.get("copies") or []
        if not copies:
            return ""
        items = "".join(
            f'<li><a href="{html.escape(str(c["permalink"]), quote=True)}">{html.escape(str(c["title"]), quote=True)}</a></li>'
            for c in copies
        )
        return f'<section class="sc-merge-section" data-merge-role="representative" data-merge-id="{merge_id}"><h2>Copies ({len(copies)})</h2><ul>{items}</ul></section>'
    if role == "compiled":
        parts = merge_view.get("parts") or []
        if not parts:
            return ""
        rows = "".join(
            f'<tr><td>{int(p["position"]) + 1}</td><td><a href="{html.escape(str(p["permalink"]), quote=True)}">{html.escape(str(p["title"]), quote=True)}</a></td>'
            + (f'<td>{html.escape(str(p["url"]), quote=True)}</td>' if p.get("url") else "<td></td>")
            + "</tr>"
            for p in parts
        )
        return f'<section class="sc-merge-section" data-merge-role="compiled" data-merge-id="{merge_id}"><h2>Parts ({len(parts)})</h2><table class="sc-merge-parts"><tbody>{rows}</tbody></table></section>'
    if role == "retired":
        obo = str(merge_view.get("obo_relation") or "consider")
        parts = merge_view.get("parts") or []
        parts_items = "".join(
            f'<li><a href="{html.escape(str(p["permalink"]), quote=True)}">{html.escape(str(p["title"]), quote=True)}</a></li>'
            for p in parts
        )
        parts_html = f'<section class="sc-merge-section" data-merge-role="retired-parts" data-merge-id="{merge_id}"><h2>Parts ({len(parts)})</h2><ol>{parts_items}</ol></section>' if parts else ""
        if obo == "replaced_by" and merge_view.get("successor"):
            succ = merge_view["successor"]
            href = html.escape(str(succ["permalink"]), quote=True)
            title = html.escape(str(succ["title"]), quote=True)
            banner = f'<aside class="sc-merge-banner" data-merge-role="retired" data-obo-relation="replaced_by" data-merge-id="{merge_id}" role="note"><span>This compilation was superseded (replaced_by): </span><a href="{href}">{title}</a></aside>'
            return banner + parts_html
        banner = f'<aside class="sc-merge-banner" data-merge-role="retired" data-obo-relation="consider" data-merge-id="{merge_id}" role="note"><span>This compilation was split. Consider the former parts below.</span></aside>'
        return banner + parts_html
    return ""


def _entity_language_kwargs(request: Request) -> dict[str, Any]:
    """Keyword for the query functions that select entity labels: the entity language of the account of the request. Empty when the account has none (and for an anonymous visitor), thus those calls do not change."""
    language = request_principal(request).entity_language
    return {"entity_language": language} if language else {}


async def _http_error(_request: Request, exc: HTTPException) -> JSONResponse:
    detail = exc.detail if isinstance(exc.detail, str) else "request failed"
    return JSONResponse(
        {"error": detail},
        status_code=exc.status_code,
        headers=exc.headers,
    )


# 정책 오류의 HTTP 상태(설계 §10.2 폴백 없음). 본문은 {"error": code, "remedy": 복구 방법}이다.
# not allowed 403, 예산·한도 429(재시도 가능, UTC 경계에 풀린다), 프로바이더 없음·키 거부 409(사용자 조치가 필요한 상태).
POLICY_ERROR_STATUS: dict[str, int] = {
    policy.ProviderNotAllowed.code: 403,
    policy.ProviderBudgetExceeded.code: 429,
    policy.ProviderNotConfigured.code: 409,
    policy.ProviderKeyRejected.code: 409,
}


def policy_error_body(exc: policy.ProviderPolicyError) -> dict[str, str]:
    """정책 오류의 응답 본문. 메시지(계정 번호·내부 사유)는 싣지 않고 코드와 복구 방법만 준다."""
    return {"error": exc.code, "remedy": scrub_text(exc.remedy or "")}


def policy_error_response(exc: policy.ProviderPolicyError) -> JSONResponse:
    return JSONResponse(policy_error_body(exc), status_code=POLICY_ERROR_STATUS.get(exc.code, 403))


async def _policy_error(_request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, policy.ProviderPolicyError)
    return policy_error_response(exc)


def _failure_result(exc: BaseException, label: str) -> dict[str, Any]:
    """스트림·작업 결과에 싣는 실패 본문. 정책 오류는 코드·복구 방법, 그 밖에는 키를 지운 메시지."""
    if isinstance(exc, policy.ProviderPolicyError):
        return {**policy_error_body(exc), "ok": False}
    return {"error": f"{label} failed: {scrub_exception(exc)}", "ok": False}


async def _json_object(request: Request, *, max_bytes: int = MAX_REQUEST_BODY) -> dict[str, Any]:
    body = await read_json_body(request, max_bytes=max_bytes)
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="json object required")
    return body


async def _read_large_json_object(request: Request, *, max_bytes: int = INGEST_REQUEST_MAX_BYTES) -> dict[str, Any]:
    guard = LargePayloadGuard(request)
    if not guard.check_initial():
        raise HTTPException(status_code=429, detail="server_busy", headers={"Retry-After": "1"})
    try:
        return await _json_object(guard.guarded_request(), max_bytes=max_bytes)
    except LargePayloadBusy as exc:
        raise HTTPException(status_code=429, detail="server_busy", headers={"Retry-After": "1"}) from exc
    finally:
        guard.release()


def _consume_task_result(task: asyncio.Task[Any]) -> None:
    """연결이 끊어진 뒤 끝나는 worker task의 예외를 회수한다."""

    try:
        task.exception()
    except (asyncio.CancelledError, Exception):  # noqa: BLE001
        pass


def _log_operation_failure(request: Request, operation: str, exc: Exception) -> None:
    """비밀이 섞일 수 있는 예외 문자열은 기록하지 않고 추적 정보만 남긴다."""

    log.warning(
        "%s failed request_id=%s error_type=%s",
        operation,
        request_id(request),
        type(exc).__name__,
    )


def create_app(
    settings: Settings | None = None,
    service: IngestService | Any | None = None,
) -> ASGIApp:
    """설정과 서비스를 주입할 수 있는 ASGI app factory."""

    s = settings or get_settings()
    # 프로바이더 오류 문자열에 섞인 키가 로그에 남지 않게 한다(§11.3).
    install_log_scrubber()
    dbm.set_telemetry_data_dir(s.data_dir)
    # Schema migration과 WAL 설정은 요청마다 반복하지 않고 프로세스 시작 시 한 번만 한다.
    conn = dbm.connect(s.db_file)
    try:
        dbm.init_db(conn)
    finally:
        conn.close()
    # auth.db(설계 §13.3)도 요청을 받기 전에 준비하고 지난 로그인 실패 기록을 정리한다.
    prepare_auth_db(s.data_dir)
    # A purged account keeps no link, password, or IdP record in auth.db (external IdP completion design XI2).
    clean_purged_account_sign_in_rows(s.db_file, s.data_dir)
    # The client secret of an IdP entry is in auth.db. The first start after the upgrade imports it from the variable or the secret file one time (XD2, XA10).
    import_idp_client_secrets(s.data_dir)
    # An account that an IdP signup created before the status check has no grant: its browser sessions end one time, so the next sign-in through the IdP stores one (XA17).
    end_idp_sessions_without_grant(s.db_file, s.data_dir)
    # client.db (DATA_STORE_LAYOUT_DESIGN.md, RD27): the communication data of accounts. init_db above already moved the feed tables of version 21 into it.
    prepare_client_db(s.db_file)

    runtime_cfg = WebRuntimeConfig.from_settings(s)
    # The Claire server of the project is a known server from the first start of a server with a public name (KNOWLEDGE_FEDERATION_DESIGN.md Section 6.2 rule 4). The step does its work one time, so a server that the admin removed stays removed.
    # Each host in the data that this server has is a known server too (FEDERATED_SERVER_MANAGEMENT_DESIGN.md Section 6.3 item 3). This step is here and not in the migration of claire.db, because it needs the host of this server: this server is not a known server of itself. It does its work one time.
    own_host = federation_store.iri_host(runtime_cfg.public_origin)
    conn = dbm.connect_existing(s.db_file)
    try:
        default_server = known_servers.add_default_server(conn, own_host=own_host, environment=runtime_cfg.environment, now=time.time())
        backfilled = None
        client = client_db.connect_client_existing(client_db.client_db_path(s.db_file), readonly=True)
        try:
            backfilled = known_servers.backfill_existing_data(conn, client, own_host=own_host, now=time.time())
        except sqlite3.Error:
            # The start continues. The step did not record that it is done, so the next start does it again; a row that it made stays.
            log.warning("known servers: the step that reads the data of this server did not complete", exc_info=True)
        finally:
            client.close()
        conn.commit()
    finally:
        conn.close()
    if default_server is not None:
        log.info("known servers: %s added as the default known server", default_server.domain)
    if backfilled:
        log.info("known servers: %d server(s) added from the data of this server", backfilled)
    svc = service or IngestService(s)
    theme_mgr = KnowledgeBaseManager(s)
    service_pool = IngestServicePool(s, svc, theme_manager=theme_mgr)
    namespace_directory = SqliteNamespaceDirectory(s.db_file)
    v1_ctx = V1Context.build(
        s,
        service=svc,
        theme_manager=theme_mgr,
        service_pool=service_pool,
        namespace_directory=namespace_directory,
    )
    active_expensive_jobs = 0
    active_anonymous_search_jobs = 0
    kb_collection_cache = DbBodyCache(max_bytes=8 * 1024 * 1024)
    contributions_cache = DbBodyCache(max_bytes=8 * 1024 * 1024)
    graph_body_cache = DbBodyCache()
    documents_list_cache = DbBodyCache(max_bytes=16 * 1024 * 1024)

    def _get_current_settings() -> Settings:
        return s

    def _set_current_settings(updated: Settings) -> None:
        nonlocal s
        s = updated
        theme_mgr.settings = updated
        v1_ctx.settings = updated

    account_routes = build_account_routes(s, runtime_cfg, settings_getter=_get_current_settings)

    def _kb_actor(request: Request, kb: KnowledgeBaseInfo, principal: Principal | None = None) -> kb_access.Actor:
        """The requester for the capability matrix (design Sections 6.2 and 6.6). ``principal`` is the session that a public route validated itself; without it the principal of the request decides."""
        principal = principal if principal is not None else request_principal(request)
        membership: tuple[str, str] | None = None
        if kb.is_shared and principal.account_id is not None:
            conn = dbm.connect_existing(s.db_file, readonly=True)
            try:
                row = kb_collab.get_membership(conn, kb.id, principal.account_id)
            finally:
                conn.close()
            if row is not None:
                membership = (str(row["role"]), str(row["state"]))
        scope = principal.scope if principal.scope in ("owner", "write", "readonly") else None
        return kb_access.Actor(
            account_id=principal.account_id if scope is not None else None,
            scope=scope,
            is_admin=principal.server_role == "admin",
            membership=membership,
        )

    def _kb_decide(request: Request, kb: KnowledgeBaseInfo, capability: str, principal: Principal | None = None) -> str:
        """One function decides each capability (design Section 6.9 rule 1). ``capability`` is a route capability (Section 6.2 rule 5)."""
        if capability == kb_access.NO_KB:
            raise RuntimeError("the route declares no knowledge base capability")
        if kb.is_personal:
            capability = kb_access.personal_capability(capability)
        elif capability == "write":
            # A write into the content is for the personal knowledge base only (CT4). Shared knowledge bases are public; contributions come with unit CT-4.
            return "forbidden"
        return kb_access.decide(
            is_personal=kb.is_personal,
            owner_account_id=kb.account_id,
            is_public=kb.is_public,
            capability=capability,
            actor=_kb_actor(request, kb, principal),
            single_mode=request_namespace(request).mode == "single",
            archived=kb.is_shared and kb.state == "archived",
        )

    def _require_kb(request: Request, kb: KnowledgeBaseInfo, capability: str) -> None:
        decision = _kb_decide(request, kb, capability)
        if decision == "not_found":
            raise HTTPException(status_code=404, detail="theme not found")
        if decision == "forbidden":
            if kb.is_shared and capability == "write":
                detail = "kb_ingest_by_contribution"
            elif kb.is_shared and kb.state == "archived" and capability in kb_access.ARCHIVED_BLOCKED:
                detail = "kb_archived"
            else:
                detail = "kb_capability_required"
            raise HTTPException(status_code=403, detail=detail)

    def _request_capability(request: Request) -> str:
        """The capability that the route of ``request`` declares in ``ROUTE_POLICY`` (design Section 6.2 rule 5)."""
        rule = lookup_route_rule(request.method, str(request.scope.get("path") or request.url.path))
        if rule is None:
            raise RuntimeError("request without a route rule")
        return rule.capability

    def _sees_hidden(request: Request, kb: KnowledgeBaseInfo) -> bool:
        """Hidden documents: in a personal knowledge base only for its account; in a shared knowledge base only for reviewers (design Section 6.2 ``review``)."""
        if kb.is_shared:
            return _kb_decide(request, kb, "review") == "allow"
        principal = request_principal(request)
        return principal.account_id is not None and principal.account_id == kb.account_id and request_auth_scope(request) != "anonymous"

    def _hides_sources(request: Request, kb: KnowledgeBaseInfo) -> bool:
        """True when the requester is not the account of a personal knowledge base: then the account setting ``personal_source_public`` decides about the sources (schema v37, ``queries.documents_with_hidden_source``). The sources of a shared knowledge base are public."""
        if not kb.is_personal or kb.account_id is None:
            return False
        principal = request_principal(request)
        return not (principal.account_id is not None and principal.account_id == kb.account_id and request_auth_scope(request) != "anonymous")

    def _apply_source_rule(conn: sqlite3.Connection, kb: KnowledgeBaseInfo, documents: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Remove the source of each document whose source the requester must not see (``_hides_sources`` is true for the caller)."""
        from ..store.queries import documents_with_hidden_source, hide_document_source

        hidden = documents_with_hidden_source(conn, account_id=int(kb.account_id or 0), kb_id=kb.id, document_ids=[str(d.get("id") or "") for d in documents])
        return [hide_document_source(d) if str(d.get("id") or "") in hidden else d for d in documents]

    def _theme_accessible(request: Request, theme: KnowledgeBaseInfo) -> bool:
        return _kb_decide(request, theme, _request_capability(request)) == "allow"

    def _can_edit_worldview(request: Request, kb: KnowledgeBaseInfo) -> bool:
        if kb.state == "archived":
            return False
        return _kb_decide(request, kb, "maintain") == "allow" and request_auth_scope(request) == "owner"

    def _visible_active_jobs(request: Request, data_dir: Path, kb: KnowledgeBaseInfo) -> list[dict[str, Any]]:
        """The jobs of the requester's account, and the other jobs of ``kb`` (without payload and account) for a requester who sees the hidden documents of ``kb`` (``active.jobs_for_requester``). The job folder is common to all knowledge bases; a reader of a public or shared knowledge base does not get the jobs of other accounts."""
        from ..ingest.active import get_active_jobs, jobs_for_requester

        principal = request_principal(request)
        account_id = principal.account_id if request_auth_scope(request) != "anonymous" else None
        return jobs_for_requester(get_active_jobs(data_dir), account_id=account_id, kb_id=kb.id, sees_kb_jobs=_sees_hidden(request, kb))

    def _job_kb_id(request: Request, theme: KnowledgeBaseInfo) -> int:
        """작업 조회 대상 지식 베이스: 선택 규칙(``_get_theme_ctx``)이 정한 것이다."""
        return theme.id

    def _select_kb(request: Request) -> KnowledgeBaseInfo:
        """Select the knowledge base of the request and check the capability of the route (design Sections 5.2 and 6.9, CT23).

        1. A namespaced route: only the path selects. A pinned path selects that knowledge base; else the personal knowledge base of the account of the namespace.
        2. A route without a namespace (surface ``any`` or ``system``): the parameter ``kb`` (number) is required, else 400 ``kb_required``.
        The query ``theme``, the body ``theme``, and the header ``X-Claire-Theme`` are unknown fields and are ignored.
        """
        try:
            ns = request_namespace(request)
        except Exception:
            ns = None
        rule = lookup_route_rule(request.method, str(request.scope.get("path") or request.url.path))
        surface = rule.surface if rule is not None else "namespaced"
        try:
            if surface in ("any", "system"):
                raw = request.query_params.get("kb")
                if raw is None or not str(raw).strip():
                    raise HTTPException(status_code=400, detail="kb_required")
                theme = theme_mgr.get_kb_by_reference(raw)
            elif ns is not None and ns.pinned_kb_id is not None:
                theme = theme_mgr.get_kb(ns.pinned_kb_id)
            else:
                if ns is None or ns.account_id is None:
                    raise HTTPException(status_code=404, detail="theme not found")
                theme = theme_mgr.personal_kb_for(ns.account_id)
        except KnowledgeBaseNotFound as exc:
            # 없는 지식 베이스를 다른 것으로 바꾸지 않는다. 접근 불가와 같은 응답이라 비공개 지식 베이스의 존재가 드러나지 않는다.
            raise HTTPException(status_code=404, detail="theme not found") from exc
        if theme.is_shared:
            _require_kb(request, theme, _request_capability(request))
        elif not _theme_accessible(request, theme):
            raise HTTPException(status_code=404, detail="theme not found")
        return theme

    def _get_theme_settings(request: Request) -> tuple[KnowledgeBaseInfo, Settings]:
        """The knowledge base of the request (``_select_kb``) and its settings. A route that does not start provider work uses this function: the ingest service of ``_get_theme_ctx`` needs the provider context of the account (reads of ``claire.db`` and ``auth.db``, and the personal key), which a read of rows does not need."""
        theme = _select_kb(request)
        try:
            theme_settings = theme_mgr.get_settings_for_kb(theme.id, s)
        except KnowledgeBaseNotFound as exc:
            raise HTTPException(status_code=404, detail="theme not found") from exc
        if theme.is_shared:
            # Design Section 13.1 rule 5: work in a shared knowledge base runs with the provider context of the requester, never with the one of the server.
            acting = request_principal(request).account_id
            _kb_acting_account.set(acting)
            if acting is not None and hasattr(theme_settings, "model_copy"):
                theme_settings = theme_settings.model_copy(update={"account_id": acting})
        return theme, theme_settings

    def _get_theme_ctx(
        request: Request, body: dict[str, Any] | None = None
    ) -> tuple[KnowledgeBaseInfo, Settings, IngestService]:
        """The knowledge base of the request (``_select_kb``), its settings, and its ingest service. ``body`` is not read: no body field selects a knowledge base."""
        del body
        theme, theme_settings = _get_theme_settings(request)
        try:
            if theme.is_shared:
                theme_svc = service_pool.get_service(theme.id, acting_account_id=request_principal(request).account_id)
            else:
                theme_svc = service_pool.get_service(theme.id)
        except KnowledgeBaseNotFound as exc:
            raise HTTPException(status_code=404, detail="theme not found") from exc
        return theme, theme_settings, theme_svc

    def _get_personal_kb_ctx(request: Request) -> tuple[KnowledgeBaseInfo, Settings, IngestService]:
        """Ingest writes only to the personal knowledge base of the account of the credential (design Section 5.2 rule 3, CT4). The route takes no knowledge base reference; a path that pins another knowledge base gets 403."""
        principal = request_principal(request)
        if principal.account_id is None:
            raise HTTPException(status_code=401, detail="authentication required")
        try:
            ns = request_namespace(request)
        except Exception:
            ns = None
        if ns is not None and ns.account_id is not None and ns.account_id != principal.account_id:
            # A write in the namespace of another account stays hidden (404), as before.
            raise HTTPException(status_code=404, detail="theme not found")
        try:
            theme = theme_mgr.personal_kb_for(principal.account_id)
            if ns is not None and ns.pinned_kb_id is not None and ns.pinned_kb_id != theme.id:
                raise HTTPException(status_code=403, detail="kb_ingest_by_contribution")
            theme_settings = theme_mgr.get_settings_for_kb(theme.id, s)
            theme_svc = service_pool.get_service(theme.id)
        except KnowledgeBaseNotFound as exc:
            raise HTTPException(status_code=404, detail="theme not found") from exc
        return theme, theme_settings, theme_svc

    def _validate_request_effort(
        theme_svc: IngestService, theme_settings: Settings, effort: str | None
    ) -> str | None:
        """Validate explicit ingest/reingest/regenerate effort without fallback."""
        if not effort:
            return None
        try:
            return policy.validate_ingest_effort(
                getattr(theme_svc, "s", theme_settings),
                effort,
                ctx=getattr(theme_svc, "provider_context", None),
                allow_mock_standard=True,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    def _regenerate_renditions(body: dict[str, Any], *, body_regenerated: bool, full_extraction: bool, refetch: bool) -> tuple[str, ...] | None:
        """Validate the request field ``renditions`` of ``/regenerate``: the rendition templates to make again. A request that regenerates the body must name them (no hidden default); the full extraction always makes the 대표 정리본 again, and a refetch removes the additional renditions as stale."""
        from ..extract.rendition_templates import PRIMARY_RENDITION_TEMPLATE, RENDITION_TEMPLATE_IDS

        raw = body.get("renditions")
        if not body_regenerated:
            if raw not in (None, []):
                raise HTTPException(status_code=400, detail="renditions apply only to a component that regenerates the body (detail, graph, or all)")
            return None
        if not isinstance(raw, list) or not raw or not all(isinstance(t, str) for t in raw):
            raise HTTPException(status_code=400, detail=f"renditions required: a non-empty list of rendition templates to make again ({', '.join(RENDITION_TEMPLATE_IDS)})")
        unknown = [t for t in raw if t not in RENDITION_TEMPLATE_IDS]
        if unknown:
            raise HTTPException(status_code=400, detail=f"invalid rendition templates: {unknown}")
        if full_extraction and PRIMARY_RENDITION_TEMPLATE not in raw:
            raise HTTPException(status_code=400, detail="graph, all, and refetch always make the standard rendition again: renditions must contain 'standard'")
        if refetch and any(t != PRIMARY_RENDITION_TEMPLATE for t in raw):
            raise HTTPException(status_code=400, detail="refetch removes the additional renditions as stale: renditions can contain 'standard' only")
        return tuple(t for t in RENDITION_TEMPLATE_IDS if t in raw)

    def _is_agent_plugin_request(request: Request) -> bool:
        """True when an OAuth 2.1 access token of an agent plugin authenticates the request (AGENT_DRIVEN_EXTRACTION_AND_EMBEDDING_DESIGN.md decision AED4-rev). A browser session, a session token sent as a bearer, and a manual API token are not agent plugins."""
        from ..ingest.client_extraction import resolve_oauth_client_id

        principal = request_principal(request)
        if principal.channel != "bearer" or principal.account_id is None:
            return False
        if principal.client_id:
            return True
        credential_id = principal.credential_id or ""
        if not credential_id:
            return False
        conn = dbm.connect_existing(s.db_file, readonly=True)
        try:
            return resolve_oauth_client_id(conn, account_id=int(principal.account_id), credential_id=credential_id, credential_kind="bearer") is not None
        finally:
            conn.close()

    async def _refuse_server_api_for_agent_plugin(request: Request) -> None:
        """A request of an agent plugin never runs server HTTP ingest/reingest/regenerate routes (AED4-rev): 403 ``agent_plugin_provider_refused``. The agent plugin must stage and extract sources itself (``/api/client-extraction/*``, MCP ``extract_*``)."""
        if await asyncio.to_thread(_is_agent_plugin_request, request):
            raise HTTPException(status_code=403, detail="agent_plugin_provider_refused")

    def _request_renditions(body: dict[str, Any]) -> list[str]:
        """The additional renditions of an ingest request: the required body field ``renditions`` (DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md Section 5.3 rule 1). A missing field or another value gets 400 ``invalid_renditions``."""
        from ..ingest.renditions import parse_rendition_selection

        try:
            return parse_rendition_selection(body.get("renditions"))
        except ValueError:
            raise HTTPException(status_code=400, detail="invalid_renditions") from None

    async def _request_extraction_mode(request: Request, body: dict[str, Any]) -> str:
        """The extraction mode of an ingest request: the required body field ``extraction_mode``, ``provider`` (the server API extracts at once) or ``client`` (the source waits in the queue for an agent plugin). No default: a missing or unknown value gets 400 ``invalid_extraction_mode``."""
        await _refuse_server_api_for_agent_plugin(request)
        try:
            mode = parse_extraction_mode(body.get("extraction_mode"))
        except ValueError:
            raise HTTPException(status_code=400, detail="invalid_extraction_mode") from None
        return mode

    # --- 프로바이더 정책 (설계 §10.1–§10.4) ---------------------------------------------

    def _account_limits_context(account_id: int | None) -> policy.ProviderContext | None:
        """테마 소유 계정의 한도용 컨텍스트. 관리자(또는 호스트 운영자)면 None.

        한도(테마·문서·일 적재 수)는 키 상태와 관계없이 서버 등급 값으로 판정하므로 키를 복호화하지 않는다.
        계정 행이 없으면 관리자 계정 번호일 때만 관리자로 보고, 그 밖에는 fail-closed로 거부한다.
        """
        if account_id is None:
            return None
        conn = dbm.connect_existing(s.db_file, readonly=True)
        try:
            row = conn.execute("SELECT role FROM accounts WHERE id=?", (int(account_id),)).fetchone()
            if row is None:
                if int(account_id) == dbm.ADMIN_ACCOUNT_ID:
                    return None
                raise policy.ProviderNotAllowed(
                    f"account {account_id}: not found", remedy="관리자에게 문의한다."
                )
            if str(row[0]) == "admin":
                return None
            tier = server_tier.load_server_tier(conn)
        finally:
            conn.close()
        return policy.ProviderContext(
            account_id=int(account_id),
            is_admin=False,
            source="none",
            provider="none",
            model="",
            embed_model="",
            effort="none",
            credential_key="tier",
            tier=tier,
        )

    def _provider_account_of(theme: KnowledgeBaseInfo) -> int | None:
        """The account whose provider context pays the work: the owner of a personal knowledge base; in a shared knowledge base the requester (design Section 13.1 rule 5). A shared knowledge base without a requester account is refused."""
        if not theme.is_shared:
            return getattr(theme, "account_id", None)
        acting = _kb_acting_account.get()
        if acting is None:
            raise policy.ProviderNotAllowed("shared knowledge base: no requester account", remedy="Sign in to use this function.")
        return acting

    def _theme_provider_context(theme: KnowledgeBaseInfo, theme_svc: Any | None = None) -> policy.ProviderContext | None:
        """테마 작업의 프로바이더 컨텍스트. 서비스가 붙인 컨텍스트(L4-a2i)를 먼저 쓰고, 없으면 테마 소유 계정으로 정한다."""
        ctx = getattr(theme_svc, "provider_context", None) if theme_svc is not None else None
        if isinstance(ctx, policy.ProviderContext):
            return ctx
        account_id = _provider_account_of(theme)
        if _account_limits_context(account_id) is None:
            if account_id is None:
                return None
            # The server administrator: the personal key context when a key is registered, else None (the server credentials).
            try:
                admin_ctx = policy.resolve_provider_context(account_id, settings=s)
            except policy.ProviderNotAllowed:
                return None
            return None if admin_ctx.is_admin else admin_ctx
        return policy.resolve_provider_context(account_id, settings=s)

    def _require_theme_feature_sync(theme: KnowledgeBaseInfo, theme_svc: Any | None, feature: str) -> None:
        if feature in policy.ADMIN_ONLY_FEATURES:
            # 관리자 전용 기능은 키 상태를 보기 전에 거부한다(멤버 키 복호화 불필요).
            ctx = getattr(theme_svc, "provider_context", None) if theme_svc is not None else None
            if isinstance(ctx, policy.ProviderContext):
                policy.require_feature(ctx, feature)
                return
            policy.require_feature(_account_limits_context(_provider_account_of(theme)), feature)
            return
        policy.require_feature(_theme_provider_context(theme, theme_svc), feature)

    async def _require_theme_feature(theme: KnowledgeBaseInfo, theme_svc: Any | None, feature: str) -> None:
        """멤버 테마에서 기능이 허용되지 않으면 ``ProviderNotAllowed``(→ 403). 관리자 테마는 그대로 통과한다."""
        await asyncio.to_thread(_require_theme_feature_sync, theme, theme_svc, feature)

    def _reembed_required(theme: KnowledgeBaseInfo) -> bool:
        """테마의 고정 임베딩 공간과 지금 소유 계정 컨텍스트의 임베딩이 다른가(§10.4). 판정할 수 없으면 False."""
        from types import SimpleNamespace

        from ..store.knowledge_base import embed_mismatch
        from ..store.vectors import resolve_embed_identity

        try:
            # The embeddings of a shared knowledge base use the provider of the server (CT24).
            ctx = None if theme.is_shared else _theme_provider_context(theme)
        except policy.ProviderPolicyError:
            return False
        if ctx is None:
            pin = resolve_embed_identity(service_pool_provider(), s)
        elif ctx.provider in ("", "none"):
            return False
        else:
            pin = resolve_embed_identity(SimpleNamespace(name=ctx.provider, embed_model=ctx.embed_model), s)
        conn = dbm.connect_existing(s.db_file, readonly=True)
        try:
            row = conn.execute(
                "SELECT embed_provider, embed_model FROM knowledge_bases WHERE id=?", (theme.id,)
            ).fetchone()
        except Exception:  # noqa: BLE001 - 열이 없는 레거시 DB
            row = None
        finally:
            conn.close()
        if row is None:
            return False
        fresh = SimpleNamespace(embed_provider=row[0], embed_model=row[1])
        return embed_mismatch(fresh, pin.provider, pin.model)  # type: ignore[arg-type]

    def service_pool_provider() -> Any:
        return getattr(service_pool, "shared_provider", None) or getattr(svc, "provider", None)

    def _reserve_expensive_job() -> None:
        nonlocal active_expensive_jobs
        from ..ingest.queue_manager import get_queue_coordinator

        coord_active = get_queue_coordinator(s.data_dir).active_job_count()
        if max(active_expensive_jobs, coord_active) >= _MAX_EXPENSIVE_JOBS:
            raise HTTPException(status_code=503, detail="server is busy")
        active_expensive_jobs += 1

    def _release_expensive_job(_task: asyncio.Task[Any] | None = None) -> None:
        nonlocal active_expensive_jobs
        active_expensive_jobs -= 1

    async def _run_expensive(func: Any, /, *args: Any, **kwargs: Any) -> Any:
        _reserve_expensive_job()
        try:
            task = asyncio.create_task(asyncio.to_thread(func, *args, **kwargs))
        except BaseException:
            _release_expensive_job()
            raise
        task.add_done_callback(_release_expensive_job)
        task.add_done_callback(_consume_task_result)
        # 요청이 끊겨도 sync worker는 중단할 수 없다. task를 shield해 실제 worker가
        # 끝날 때까지 admission slot이 유지되게 한다.
        return await asyncio.shield(task)

    def _reserve_anonymous_search_job() -> None:
        nonlocal active_anonymous_search_jobs
        if active_anonymous_search_jobs >= _MAX_ANONYMOUS_SEARCH_JOBS:
            raise HTTPException(
                status_code=429,
                detail="too many search requests",
                headers={"Retry-After": "1"},
            )
        active_anonymous_search_jobs += 1

    def _release_anonymous_search_job(
        _task: asyncio.Task[Any] | None = None,
    ) -> None:
        nonlocal active_anonymous_search_jobs
        active_anonymous_search_jobs -= 1

    async def _run_anonymous_search(
        func: Any,
        /,
        *args: Any,
        **kwargs: Any,
    ) -> Any:
        _reserve_anonymous_search_job()
        try:
            task = asyncio.create_task(asyncio.to_thread(func, *args, **kwargs))
        except BaseException:
            _release_anonymous_search_job()
            raise
        task.add_done_callback(_release_anonymous_search_job)
        task.add_done_callback(_consume_task_result)
        return await asyncio.shield(task)

    async def health(_request: Request) -> JSONResponse:
        from ..ops.health import liveness_report

        report = await asyncio.to_thread(liveness_report, s)
        ok = bool(report.get("ok"))
        return JSONResponse({"ok": ok}, status_code=200 if ok else 503)

    async def whoami(request: Request) -> JSONResponse:
        scope = request_auth_scope(request)
        if scope not in {"owner", "write", "readonly", "anonymous"}:
            raise HTTPException(status_code=401, detail="authentication required")
        # §9.1 O10: 주체 범위(호환), 서버 모드, 네임스페이스와의 관계. USERNAME은 싣지 않는다(S9).
        namespace = request_namespace(request)
        principal = request_principal(request)
        if principal.account_id is None or principal.account_id != namespace.account_id:
            relation = "visitor"
        elif principal.scope == "owner":
            relation = "owner"
        else:
            relation = "delegate"
        is_admin = bool(principal.server_role == "admin" and principal.scope == "owner" and principal.account_id is not None)
        answer: dict[str, Any] = {"scope": scope, "server": {"mode": namespace.mode}, "relation": relation, "is_admin": is_admin}
        if namespace.pinned_kb_id is not None:
            def _shared_whoami() -> dict[str, Any]:
                kb = theme_mgr.get_kb(namespace.pinned_kb_id)
                actor = _kb_actor(request, kb)
                caps = sorted(c for c in ("read", "review", "curate", "maintain", "document_merge", "remove", "settings", "people", "contribute_direct") if _kb_decide(request, kb, c) == "allow")
                active_role = actor.membership[0] if (actor.membership is not None and actor.membership[1] == "active") else None
                return {
                    "kb_kind": "shared",
                    "kb_number": ids.format_public_id(kb.number) if kb.number is not None else None,
                    "kb_archived": kb.state == "archived",
                    "kb_capabilities": caps,
                    "kb_role": active_role,
                }

            try:
                answer.update(await asyncio.to_thread(_shared_whoami))
            except KnowledgeBaseNotFound:
                raise HTTPException(status_code=404, detail="theme not found") from None
        else:
            answer["kb_kind"] = "personal"
        return JSONResponse(answer)

    async def stats(request: Request) -> JSONResponse:
        theme, theme_settings, theme_svc = _get_theme_ctx(request)
        include_hidden = _sees_hidden(request, theme)

        def _counts() -> dict[str, Any]:
            conn = dbm.connect_existing(theme_settings.db_file, readonly=True)
            try:
                c = dict(dbm.counts(conn, include_hidden=include_hidden, kb_id=theme.id))
                c["kb_id"] = theme.id
                c["theme_label"] = theme.label
                return c
            finally:
                conn.close()

        res = await asyncio.to_thread(_counts)
        if request_auth_scope(request) in ("owner", "write"):
            res["ingest_effort"] = policy.describe_ingest_effort_options(
                getattr(theme_svc, "s", theme_settings),
                ctx=getattr(theme_svc, "provider_context", None),
                provider_error=getattr(theme_svc, "provider_error", None),
            )
            # The extraction modes of the ingest dialog, in the display order (AED4-rev): the API first when the account has one, then the agent plugin queue.
            res["extraction_modes"] = available_extraction_modes(
                getattr(theme_svc, "s", theme_settings),
                ctx=getattr(theme_svc, "provider_context", None),
                provider_error=getattr(theme_svc, "provider_error", None),
            )
        from ..ingest.active import get_primary_active_job

        jobs = _visible_active_jobs(request, theme_settings.data_dir, theme)
        primary = get_primary_active_job(
            theme_settings.data_dir, kb_id=_job_kb_id(request, theme), jobs=jobs
        )

        res["active_jobs"] = jobs
        if primary:
            res["ingesting"] = bool(primary.get("active"))
            res["active_ingest"] = primary
        else:
            res["ingesting"] = False
            res["active_ingest"] = None
        return JSONResponse(res)

    async def active_ingest_route(request: Request) -> JSONResponse:
        theme, theme_settings = _get_theme_settings(request)
        from ..ingest.active import get_primary_active_job

        jobs = _visible_active_jobs(request, theme_settings.data_dir, theme)
        primary = get_primary_active_job(
            theme_settings.data_dir, kb_id=_job_kb_id(request, theme), jobs=jobs
        )
        res = dict(primary) if primary else {"active": False}
        res["active_jobs"] = jobs
        return JSONResponse(res)

    def _collection_filter(request: Request, name: str, allowed: tuple[str, ...]) -> str | None:
        """A filter of a collection (design Section 7). An unknown value gets 400; the filter is not guessed."""
        raw = request.query_params.get(name)
        if raw is None:
            return None
        if raw not in allowed:
            raise HTTPException(status_code=400, detail=f"invalid_{name}")
        return raw

    # Fields of ``KnowledgeBaseInfo.to_dict`` that are internal: the file path of the database, internal account IDs, and settings of the operator. Only a requester with the capability ``settings`` gets them.
    _KB_INTERNAL_FIELDS = ("db_path", "seq", "account_id", "created_by_account_id", "visibility_epoch", "fqdn", "ga_measurement_id", "default_focus", "active_space_id", "target_space_id")

    def _kb_dict(kb: KnowledgeBaseInfo) -> dict[str, Any]:
        item = kb.to_dict()
        # Keep presentation_enabled false in API responses while presentations are sealed for redesign.
        item["presentation_enabled"] = False
        return item

    def _kb_public_dict(kb: KnowledgeBaseInfo, *, settings_view: bool) -> dict[str, Any]:
        item = _kb_dict(kb)
        if not settings_view:
            for name in _KB_INTERNAL_FIELDS:
                item.pop(name, None)
        return item

    def _kb_collection_item(request: Request, kb: KnowledgeBaseInfo, *, role: str | None, origin: str, membership_state: str | None) -> dict[str, Any]:
        """One knowledge base of a collection. The settings view (legacy hosts, re-embed state) only goes to a requester with the capability ``settings``.

        ``membership_state``: the state of the membership of the requester in the knowledge base (``active``, ``pending``, ``banned``), or None (no membership, an anonymous requester, a personal knowledge base).
        """
        is_settings_view = _kb_decide(request, kb, "settings") == "allow"
        include_hidden = (request_principal(request).account_id == kb.account_id) if kb.is_personal else _kb_decide(request, kb, "review") == "allow"
        t_stats = {"documents": 0, "entities": 0, "relations": 0}
        # A personal knowledge base has no knowledge type (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md rule U1): ``knowledge_type`` and ``effective_knowledge_type`` are null.
        eff_kt: str | None = kb.effective_knowledge_type
        abs_db = theme_mgr.get_settings_for_kb(kb.id, s).db_file
        if abs_db.is_file():
            conn = dbm.connect_existing(abs_db, readonly=True)
            try:
                t_stats = theme_summary(conn, include_hidden=include_hidden, kb_id=kb.id)
                eff_kt = layer_bridges.layer_kb_worldview(conn, kb.id)
            finally:
                conn.close()
        item = _kb_public_dict(kb, settings_view=is_settings_view)
        if kb.is_personal:
            item["knowledge_type"] = None
        item["effective_knowledge_type"] = eff_kt
        item["stats"] = t_stats
        item["url"] = f"{origin}{kb_base_path(kb.number)}" if (kb.is_shared and kb.number is not None) else None
        if role is not None:
            item["role"] = role
        item["membership_state"] = membership_state
        if is_settings_view:
            item["reembed_required"] = _reembed_required(kb)
            if kb.is_shared:
                # A shared knowledge base without an active moderator has the admin as its only moderator (design Section 10.2). The admin console shows these first.
                conn = dbm.connect_existing(s.db_file, readonly=True)
                try:
                    item["active_moderators"] = len(kb_collab.active_moderators(conn, kb.id))
                finally:
                    conn.close()
        return item

    def _membership_states(account_id: int | None) -> dict[int, str]:
        """The state of each membership of the requester: ``{kb_id: state}``. An anonymous requester has none."""
        if account_id is None:
            return {}
        conn = dbm.connect_existing(s.db_file, readonly=True)
        try:
            return kb_collab.account_membership_states(conn, int(account_id))
        finally:
            conn.close()

    def _collection_response(request: Request, *, collection_url: str, items: list[dict[str, Any]], extra: dict[str, Any]) -> Response:
        """A collection with pages (namespace design Section 6.5). ``items`` are newest first and each has the string ``number``."""
        query = collections.parse_collection_query(request.query_params)
        anonymous = request_auth_scope(request) == "anonymous"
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
            data = collections.collection_page(
                collection_url=collection_url,
                query=query,
                items=page_items,
                item_number="number",
                is_first_page=query.max_id is None and query.min_id is None and query.since_id is None,
            )
        else:
            data = collections.collection_root(collection_url=collection_url, total_items=len(items))
            data.update(extra)
        etag = collections.collection_etag([json.dumps(data, sort_keys=True, default=str)])
        hdrs = collections.collection_cache_headers(anonymous=anonymous, etag=etag)
        if request.headers.get("if-none-match") == etag:
            return Response(status_code=304, headers=hdrs)
        return JSONResponse(data, headers=hdrs)

    async def kb_collection_route(request: Request) -> Response:
        """``/kb`` and ``/@{u}/kb`` (design Section 7, CT9).

        - ``/kb``: the shared knowledge bases of the server. ``?joined=true``: only those where the requester is an active member. ``personal_kb``: the personal knowledge base of the requester.
        - ``/@{u}/kb``: the shared knowledge bases where ``u`` is an active member. ``personal_kb``: the personal knowledge base of ``u`` when the requester can read it.
        - ``?knowledge_type=real`` or ``?knowledge_type=fictional`` selects one knowledge type.
        """
        ns = request_namespace(request)
        principal = request_principal(request)
        knowledge_type = _collection_filter(request, "knowledge_type", ("real", "fictional"))
        joined = _collection_filter(request, "joined", ("true", "false")) == "true"
        origin = _public_origin(request)
        # The roles shown are those of the requester at the root, and those of ``u`` under ``/@{u}/``.
        role_account = principal.account_id if ns.account_id is None else ns.account_id
        personal_account = role_account
        if ns.account_id is None:
            collection_url = f"{origin}/kb"
            if collections.wants_html(request):
                location = f"/themes?{request.url.query}" if request.url.query else "/themes"
                return Response(status_code=308, headers={"Location": location})
        else:
            collection_url = f"{origin}{ns.prefix}/kb"
            if collections.wants_html(request):
                html_text = get_web_ui_renderer().render_workspace_html(
                    s,
                    include_private=principal.account_id == ns.account_id and principal.scope in ("owner", "readonly"),
                    kb=None,
                    host=request.headers.get("host"),
                    request=request,
                    account_id=ns.account_id,
                )
                headers: dict[str, str] = {"Referrer-Policy": accounts_common.FORM_PAGE_REFERRER_POLICY}
                if ns.mode == "network" and ns.account_id is not None:
                    _, is_profile_public, _ = await asyncio.to_thread(_profile_actor_info, ns.account_id)
                    if not is_profile_public:
                        html_text = html_text.replace('<meta name="robots" content="index, follow"/>', '<meta name="robots" content="noindex, nofollow"/>', 1)
                        headers["X-Robots-Tag"] = "noindex, nofollow"
                return HTMLResponse(html_text, headers=headers)

        query = collections.parse_collection_query(request.query_params)
        anonymous = request_auth_scope(request) == "anonymous"
        scope = principal.scope if principal.scope in ("owner", "write", "readonly") else None
        actor_account_id = principal.account_id if scope is not None else None
        is_admin = principal.server_role == "admin"
        single_mode = ns.mode == "single"
        prov = service_pool_provider()
        prov_key = (getattr(prov, "name", None), getattr(prov, "embed_model", None))

        # Read change tokens before checking cache or querying DB so 304 and 200 share one fast path.
        db_token = dbm.db_change_token(s.db_file)
        auth_path = auth_db.auth_db_path(s.data_dir)
        auth_token = dbm.db_change_token(auth_path) if auth_path.is_file() else (0, 0, 0, 0)
        cache_token = (db_token, auth_token) if (db_token is not None and auth_token is not None) else None
        body_key = (
            "kb_collection",
            str(s.db_file),
            ns.account_id,
            ns.prefix,
            ns.mode,
            origin,
            knowledge_type,
            joined,
            query,
            principal.account_id,
            scope,
            is_admin,
            anonymous,
            prov_key,
        )
        cached = kb_collection_cache.get(cache_token, body_key)
        if cached is not None:
            etag_bytes, _, body = cached.partition(b"\n")
            etag = etag_bytes.decode("utf-8")
            hdrs = collections.collection_cache_headers(anonymous=anonymous, etag=etag)
            if request.headers.get("if-none-match") == etag:
                return Response(status_code=304, headers=hdrs)
            return Response(body, media_type="application/json", headers=hdrs)

        def _build() -> tuple[str, bytes]:
            from ..store.knowledge_base import embed_mismatch
            from ..store.queries import _has_merge_tables
            from ..store.vectors import resolve_embed_identity

            shared = theme_mgr.list_shared_kbs(knowledge_type=knowledge_type)
            roles: dict[int, str] = {}
            states: dict[int, str] = {}
            my_memberships: dict[int, tuple[str, str]] = {}
            personal_kb: KnowledgeBaseInfo | None = None
            if personal_account is not None:
                try:
                    personal_kb = theme_mgr.personal_kb_for(personal_account)
                except KnowledgeBaseNotFound:
                    personal_kb = None

            conn = dbm.connect_existing(s.db_file, readonly=True) if s.db_file.is_file() else None
            try:
                if conn is not None:
                    if principal.account_id is not None:
                        m_rows = conn.execute("SELECT kb_id, role, state FROM kb_memberships WHERE account_id=?", (int(principal.account_id),)).fetchall()
                        states = {int(r[0]): str(r[2]) for r in m_rows}
                        my_memberships = {int(r[0]): (str(r[1]), str(r[2])) for r in m_rows}
                        if role_account == principal.account_id:
                            roles = {int(r[0]): str(r[1]) for r in m_rows if str(r[2]) == "active"}
                        elif role_account is not None:
                            roles = kb_collab.account_memberships(conn, role_account, state="active")
                    elif role_account is not None:
                        roles = kb_collab.account_memberships(conn, role_account, state="active")

                if ns.account_id is not None or joined:
                    shared = [t for t in shared if t.id in roles]

                actor_no_membership = kb_access.Actor(account_id=actor_account_id, scope=scope, is_admin=is_admin, membership=None)
                if personal_kb is not None:
                    if kb_access.decide(
                        is_personal=True,
                        owner_account_id=personal_kb.account_id,
                        is_public=personal_kb.is_public,
                        capability=kb_access.personal_capability("read"),
                        actor=actor_no_membership,
                        single_mode=single_mode,
                        archived=False,
                    ) != "allow":
                        personal_kb = None

                def _actor_for(kb: KnowledgeBaseInfo) -> kb_access.Actor:
                    if kb.is_personal or actor_account_id is None:
                        return actor_no_membership
                    return kb_access.Actor(account_id=actor_account_id, scope=scope, is_admin=is_admin, membership=my_memberships.get(kb.id))

                def _decide(kb: KnowledgeBaseInfo, capability: str) -> str:
                    cap = kb_access.personal_capability(capability) if kb.is_personal else capability
                    return kb_access.decide(
                        is_personal=kb.is_personal,
                        owner_account_id=kb.account_id,
                        is_public=kb.is_public,
                        capability=cap,
                        actor=_actor_for(kb),
                        single_mode=single_mode,
                        archived=kb.is_shared and kb.state == "archived",
                    )

                target_kbs = [*shared, *([personal_kb] if personal_kb is not None else [])]
                kb_flags: dict[int, tuple[bool, bool]] = {}
                for kb in target_kbs:
                    is_settings_view = _decide(kb, "settings") == "allow"
                    include_hidden = (principal.account_id == kb.account_id) if kb.is_personal else _decide(kb, "review") == "allow"
                    kb_flags[kb.id] = (is_settings_view, include_hidden)

                ent_counts: dict[int, int] = {}
                rel_counts: dict[int, int] = {}
                doc_counts_by_vis: dict[bool, dict[int, int]] = {}
                kb_meta: dict[int, tuple[int, str | None, str | None, str, str]] = {}
                mod_counts: dict[int, int] = {}
                if conn is not None and target_kbs:
                    target_ids = [int(kb.id) for kb in target_kbs]
                    has_dms = _has_merge_tables(conn)
                    join_sql = " LEFT JOIN document_merge_state dms ON dms.document_id = d.id" if has_dms else ""
                    base_doc_where = ["(dms.role IS NULL OR dms.role IN ('representative', 'compiled'))"] if has_dms else []
                    needed_vis = {kb_flags[kb.id][1] for kb in target_kbs}
                    for inc_hidden in needed_vis:
                        doc_counts_by_vis[inc_hidden] = {}
                    settings_shared_ids = [int(kb.id) for kb in shared if kb_flags[kb.id][0]]

                    for idx in range(0, len(target_ids), 500):
                        chunk = target_ids[idx : idx + 500]
                        marks = ",".join("?" for _ in chunk)
                        for row in conn.execute(f"SELECT kb_id, count(*) FROM entities WHERE kb_id IN ({marks}) GROUP BY kb_id", chunk).fetchall():
                            ent_counts[int(row[0])] = int(row[1])
                        for row in conn.execute(f"SELECT kb_id, count(*) FROM relations WHERE kb_id IN ({marks}) GROUP BY kb_id", chunk).fetchall():
                            rel_counts[int(row[0])] = int(row[1])
                        for row in conn.execute(
                            f"SELECT id, is_personal, knowledge_type, effective_knowledge_type, embed_provider, embed_model FROM knowledge_bases WHERE id IN ({marks})",
                            chunk,
                        ).fetchall():
                            kb_meta[int(row[0])] = (int(row[1] or 0), row[2], row[3], str(row[4] or ""), str(row[5] or ""))
                        for inc_hidden in needed_vis:
                            where_parts = [*base_doc_where, f"d.kb_id IN ({marks})"]
                            if not inc_hidden:
                                where_parts.append("d.hidden = 0")
                                where_parts.append("coalesce(d.extraction_status, 'extracted') != 'pending'")
                            where_sql = " WHERE " + " AND ".join(where_parts)
                            for row in conn.execute(f"SELECT d.kb_id, count(*) FROM documents d{join_sql}{where_sql} GROUP BY d.kb_id", chunk).fetchall():
                                doc_counts_by_vis[inc_hidden][int(row[0])] = int(row[1])

                    for idx in range(0, len(settings_shared_ids), 500):
                        chunk = settings_shared_ids[idx : idx + 500]
                        marks = ",".join("?" for _ in chunk)
                        for row in conn.execute(
                            f"SELECT m.kb_id, count(*) FROM kb_memberships m JOIN accounts a ON a.id = m.account_id WHERE m.role='moderator' AND m.state='active' AND a.status='active' AND m.kb_id IN ({marks}) GROUP BY m.kb_id",
                            chunk,
                        ).fetchall():
                            mod_counts[int(row[0])] = int(row[1])
            finally:
                if conn is not None:
                    conn.close()

            shared_pin = resolve_embed_identity(prov, s) if any(kb_flags[kb.id][0] for kb in shared) else None

            def _format_item(kb: KnowledgeBaseInfo, *, role: str | None, membership_state: str | None) -> dict[str, Any]:
                is_settings_view, include_hidden = kb_flags[kb.id]
                if conn is not None:
                    t_stats = {
                        "documents": doc_counts_by_vis.get(include_hidden, {}).get(kb.id, 0),
                        "entities": ent_counts.get(kb.id, 0),
                        "relations": rel_counts.get(kb.id, 0),
                    }
                    meta_row = kb_meta.get(kb.id)
                    if meta_row is None or meta_row[0] == 1:
                        eff_kt: str | None = None
                    elif meta_row[2] == "real" or (meta_row[2] is None and meta_row[1] == "real"):
                        eff_kt = "real"
                    elif meta_row[2] == "fictional" or (meta_row[2] is None and meta_row[1] == "fictional"):
                        eff_kt = "fictional"
                    else:
                        eff_kt = None
                else:
                    t_stats = {"documents": 0, "entities": 0, "relations": 0}
                    eff_kt = kb.effective_knowledge_type

                item = _kb_public_dict(kb, settings_view=is_settings_view)
                if kb.is_personal:
                    item["knowledge_type"] = None
                item["effective_knowledge_type"] = eff_kt
                item["stats"] = t_stats
                item["url"] = f"{origin}{kb_base_path(kb.number)}" if (kb.is_shared and kb.number is not None) else None
                if role is not None:
                    item["role"] = role
                item["membership_state"] = membership_state
                if is_settings_view:
                    if kb.is_shared:
                        meta_row = kb_meta.get(kb.id)
                        if meta_row is not None and shared_pin is not None:
                            fresh = replace(kb, embed_provider=str(meta_row[3] or ""), embed_model=str(meta_row[4] or ""))
                            item["reembed_required"] = embed_mismatch(fresh, shared_pin.provider, shared_pin.model)
                        else:
                            item["reembed_required"] = False
                        item["active_moderators"] = mod_counts.get(kb.id, 0)
                    else:
                        item["reembed_required"] = _reembed_required(kb)
                return item

            items = [_format_item(t, role=roles.get(t.id), membership_state=states.get(t.id)) for t in shared]
            personal = _format_item(personal_kb, role=None, membership_state=None) if personal_kb is not None else None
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
                data = collections.collection_page(
                    collection_url=collection_url,
                    query=query,
                    items=page_items,
                    item_number="number",
                    is_first_page=query.max_id is None and query.min_id is None and query.since_id is None,
                )
            else:
                data = collections.collection_root(collection_url=collection_url, total_items=len(items))
                data.update({"knowledge_bases": items, "personal_kb": personal, "multi_theme": True})
            etag_val = collections.collection_etag([json.dumps(data, sort_keys=True, default=str)])
            return etag_val, bytes(JSONResponse(data).body)

        etag, body = await asyncio.to_thread(_build)
        kb_collection_cache.put(cache_token, body_key, etag.encode("utf-8") + b"\n" + body)
        hdrs = collections.collection_cache_headers(anonymous=anonymous, etag=etag)
        if request.headers.get("if-none-match") == etag:
            return Response(status_code=304, headers=hdrs)
        return Response(body, media_type="application/json", headers=hdrs)

    async def themes_collection_route(request: Request) -> Response:
        """``/themes``: the collection of themes (design Section 7)."""
        ns = request_namespace(request)
        if ns.account_id is not None:
            return PlainTextResponse("Not Found", status_code=404)
        knowledge_type = _collection_filter(request, "knowledge_type", ("real", "fictional"))
        origin = _public_origin(request)
        if collections.wants_html(request):
            return await asyncio.to_thread(_public_page, request, view="themes_list", title=_t("kb.pub.themes_title"))

        def _build() -> list[dict[str, Any]]:
            conn = dbm.connect_existing(s.db_file, readonly=True)
            try:
                rows = themes_store.list_themes(conn, knowledge_type=knowledge_type)
                remote_by_id = {kb.id: kb for kb in remote_kbs.list_all(conn)}
                out = []
                for row in rows:
                    number = ids.format_public_id(int(row["number"]))
                    raw_top = row.get("top_entities")
                    if isinstance(raw_top, list):
                        parsed_top = raw_top
                    else:
                        try:
                            parsed_top = json.loads(raw_top or "[]")
                        except (ValueError, TypeError):
                            parsed_top = []
                    top_entities = [str(name) for name in parsed_top if str(name or "").strip()][:4] if isinstance(parsed_top, list) else []
                    r_members = themes_store.remote_members(conn, theme_id=int(row["id"]))
                    peer_servers = sorted({remote_by_id[int(m["remote_kb_id"])].domain for m in r_members if int(m["remote_kb_id"]) in remote_by_id and remote_by_id[int(m["remote_kb_id"])].domain})
                    out.append({
                        "number": number,
                        "url": f"{origin}/themes/{number}",
                        "label": row["label"],
                        "description": row["description"],
                        "knowledge_type": row["knowledge_type"],
                        "state": row["state"],
                        "knowledge_bases": len(themes_store.theme_members(conn, int(row["id"]))),
                        # KNOWLEDGE_FEDERATION_DESIGN.md Section 8.2: the shared knowledge bases of other servers in this theme.
                        "remote_knowledge_bases": sum(1 for m in r_members if int(m["remote_kb_id"]) in remote_by_id),
                        "top_entities": top_entities,
                        "peer_servers": peer_servers,
                        "last_activity_at": row["last_activity_at"],
                    })
                return out
            finally:
                conn.close()

        items = await asyncio.to_thread(_build)
        return _collection_response(request, collection_url=f"{origin}/themes", items=items, extra={"themes": items})

    FEDERATION_RECENT_MAX = 20
    SIMILAR_MAX = 12
    SIMILAR_SEEDS_MAX = 20

    def _recent_activity(origin: str) -> list[dict[str, Any]]:
        """The recent activity across servers for the root page, the newest first (``knowledge_federation.recent``, KNOWLEDGE_FEDERATION_DESIGN.md Section 8.3 rule 3).

        The kinds are ``remote_knowledge_base`` (a new shared knowledge base of another server), ``accepted_contribution`` (another server approved a contribution of an account of this server; the account is named only when its profile is public), and ``curation`` (a shared knowledge base of this server copied documents of another server). No item has a document. The list of the federated servers is not public (owner decision, 2026-11-19).
        """
        from ..federation.knowledge import recent as kf_recent

        def _local_kb(kb_id: int) -> dict[str, Any] | None:
            try:
                kb = theme_mgr.get_kb(int(kb_id))
            except KnowledgeBaseNotFound:
                return None
            if not kb.is_shared or not kb.is_public or kb.number is None:
                return None
            return {"number": ids.format_public_id(kb.number), "label": kb.label, "url": f"{origin}{kb_base_path(kb.number)}"}

        conn = dbm.connect_existing(s.db_file, readonly=True)
        try:
            return kf_recent.recent_activity(conn, local_kb=_local_kb, domain_of=lambda iri: urlsplit(iri).hostname or None, limit=FEDERATION_RECENT_MAX)
        finally:
            conn.close()

    async def kb_similar_route(request: Request) -> Response:
        """``GET /api/kb/similar?knowledge_type=&label=&seed=``: the shared knowledge bases of this server and of other servers that are near a subject, for the dialog that makes a shared knowledge base (KNOWLEDGE_FEDERATION_DESIGN.md Section 8.3 rule 4).

        ``type`` is necessary. ``label`` and each ``seed`` (a seed entity, at most 20) are the text that the account typed. With no text, the answer has the knowledge bases of the type, the ones of this server first, and ``matched`` is false. With text, it has the knowledge bases with a score above 0, the highest score first (``theme_judgement.subject_score``).
        """
        knowledge_type = _collection_filter(request, "knowledge_type", ("real", "fictional"))
        if knowledge_type is None:
            raise HTTPException(status_code=400, detail="knowledge_type_required")
        label = request.query_params.get("label", "")
        seeds = request.query_params.getlist("seed")
        if len(label) > 200 or len(seeds) > SIMILAR_SEEDS_MAX or any(len(seed) > 200 for seed in seeds):
            raise HTTPException(status_code=400, detail="invalid_request")
        origin = _public_origin(request).rstrip("/")

        def _build() -> dict[str, Any]:
            shared = theme_mgr.list_shared_kbs(knowledge_type=knowledge_type)
            conn = dbm.connect_existing(s.db_file, readonly=True)
            try:
                local_keys = {int(row["kb_id"]): theme_judgement.signature_keys(row) for row in themes_store.load_signatures(conn)}
                candidates: list[tuple[dict[str, Any], set[tuple[str, str]]]] = [
                    ({"remote": False, "server": None, "number": ids.format_public_id(kb.number), "label": kb.label, "description": kb.description, "knowledge_type": kb.knowledge_type, "url": f"{origin}{kb_base_path(kb.number)}"}, local_keys.get(kb.id, set()))
                    for kb in shared
                    if kb.number is not None
                ]
                for remote in remote_kbs.list_all(conn, knowledge_type=knowledge_type):
                    candidates.append(({"remote": True, "server": remote.domain, "number": None, "label": remote.label, "description": remote.description, "knowledge_type": remote.knowledge_type, "url": remote.url}, {(etype, norm) for etype, norm, _weight in remote_kbs.signature_rows(remote)}))
            finally:
                conn.close()
            scored = [(theme_judgement.subject_score(label=label, seed_names=seeds, candidate_label=item["label"], candidate_keys=keys), item) for item, keys in candidates]
            matched = bool(theme_judgement.subject_terms(label=label, seed_names=seeds))
            if matched:
                scored = sorted((entry for entry in scored if entry[0]), key=lambda entry: -float(entry[0] or 0.0))
            return {"matched": matched, "knowledge_bases": [{**item, "score": score} for score, item in scored[:SIMILAR_MAX]]}

        return JSONResponse(await asyncio.to_thread(_build), headers={"Cache-Control": "no-store"})

    def _directory_viewer_nav(request: Request, principal: Principal) -> tuple[int | None, str | None, str]:
        """Resolve viewer account ID, username, and auth nav links for directory and profile templates."""
        viewer_id = principal.account_id
        if viewer_id is None:
            cookie_present, cookie_token = read_session_cookie(request.scope, secure_cookie=runtime_cfg.secure_cookie)
            if cookie_present and cookie_token:
                conn_s = dbm.connect_existing(s.db_file, readonly=True)
                try:
                    binding = accounts_store.validate_session_binding(conn_s, cookie_token, readonly=True)
                    if binding is not None:
                        viewer_id = binding.account_id
                finally:
                    conn_s.close()
        viewer_username = None
        if viewer_id is not None:
            try:
                viewer_username = namespace_directory.account(viewer_id).username
            except Exception:
                pass
        if viewer_id is not None:
            home_url = f"/@{viewer_username}/" if viewer_username else "/account/profile"
            nav_auth = (
                f'<a href="{html.escape(home_url)}">{html.escape(_t("directory.my_workspace"))}</a>'
                f'<form method="post" action="/logout"><button type="submit" class="link">{html.escape(_t("common.action.logout"))}</button></form>'
            )
        else:
            nav_auth = f'<a href="/login">{html.escape(_t("directory.login"))}</a>'
        return viewer_id, viewer_username, nav_auth

    async def public_directory_route(request: Request, *, root_page: bool = False) -> Response:
        """``GET /directory``: the public account directory, in both server modes (HTML or JSON with the collection contract). With ``root_page``, the root page of network mode: the themes, the recent activity across servers, and the first accounts."""
        query = collections.parse_collection_query(request.query_params)
        principal = request_principal(request)

        def _fetch_data() -> tuple[int, list[Any]]:
            conn = dbm.connect_existing(s.db_file, readonly=True)
            try:
                store = SqlitePublicIndexStore(conn)
                total = store.count_public_accounts()
                accs = store.list_public_accounts(
                    limit=query.limit,
                    max_id=query.max_id,
                    min_id=query.min_id,
                    since_id=query.since_id,
                    include_themes=True,
                )
                return total, accs
            finally:
                conn.close()

        total_items, accounts = await asyncio.to_thread(_fetch_data)
        base_origin = _public_origin(request).rstrip("/")
        collection_url = f"{base_origin}/directory"

        account_id, username, nav_auth = await asyncio.to_thread(_directory_viewer_nav, request, principal)

        if root_page:
            locale = get_locale()

            def _render_root_home() -> tuple[bytes, str]:
                live_settings = account_routes.context.current_settings() or s
                hero = build_public_hero_context(live_settings, locale=locale)
                appbar_html = public_kb_routes.public_appbar_html(request, account_routes.context, active="home")
                workspace_href = (f"/@{username}/" if username else "/account/profile") if account_id is not None else None
                theme_views = _active_theme_views(origin=base_origin)
                recent = _recent_activity(base_origin)
                obs_snap = build_federation_observatory_snapshot(s.db_file, settings=live_settings, origin=base_origin, theme_views=theme_views, recent=recent)
                observatory_stage_html = render_observatory_stage_html(obs_snap, locale=locale, workspace_href=workspace_href)
                themes_html = render_observatory_themes_html(theme_views, locale=locale, public_profiles=obs_snap["public_profiles"], workspace_href=workspace_href)
                recent_json = json.dumps({"recent": recent}, ensure_ascii=False).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
                recent_host_html = f'<script type="application/json" id="public-home-recent-data">{recent_json}</script><div id="public-home-recent"></div>'
                content_html = themes_html + recent_host_html

                rendered_resp = accounts_common.render_template(
                    "public_home.html",
                    text={"page_title": _t("home_obs.title")},
                    markup={
                        "common_appbar_html": appbar_html,
                        "observatory_stage_html": observatory_stage_html,
                        "content_html": content_html,
                        "footer_links_html": hero["footer_links_html"],
                    },
                )
                body_bytes = bytes(rendered_resp.body)
                etag = collections.collection_etag([locale, str(account_id or ""), hashlib.sha256(body_bytes).hexdigest()])
                return body_bytes, etag

            body_bytes, etag = await asyncio.to_thread(_render_root_home)
            headers = collections.collection_cache_headers(anonymous=(account_id is None), etag=etag)
            headers["Vary"] += ", Accept-Language"
            headers["Referrer-Policy"] = accounts_common.FORM_PAGE_REFERRER_POLICY
            if request.headers.get("if-none-match") == etag:
                return Response(status_code=304, headers=headers)
            if request.method == "HEAD":
                return Response(status_code=200, headers=headers, media_type="text/html; charset=utf-8")
            return HTMLResponse(body_bytes, status_code=200, headers=headers)

        if collections.wants_html(request):
            locale = get_locale()

            def _render_directory_html() -> tuple[bytes, str]:
                appbar_html = public_kb_routes.public_appbar_html(request, account_routes.context, active="directory")
                directory_footer_links_html = (
                    f'<a href="/">{html.escape(_t("kb.pub.nav_home"))}</a>'
                    f'<a href="/themes">{html.escape(_t("kb.pub.nav_themes"))}</a>'
                    f'<a href="/about">{html.escape(_t("nav.about"))}</a>'
                )

                if account_id is not None:
                    workspace_href = f"/@{username}/" if username else "/account/profile"
                    page_actions_html = (
                        f'<a class="claire-btn pri" href="{html.escape(workspace_href)}"><span data-icon="home"></span><span>{html.escape(_t("directory.my_workspace"))}</span></a>'
                        f'<form method="post" action="/logout"><button type="submit" class="claire-btn sec">{html.escape(_t("common.action.logout"))}</button></form>'
                    )
                else:
                    page_actions_html = f'<a class="claire-btn pri" href="/login">{html.escape(_t("directory.login"))}</a>'

                if not accounts:
                    if account_id is not None:
                        btn_html = f'<a class="claire-btn pri" href="{html.escape(f"/@{username}/" if username else "/account/profile")}">{html.escape(_t("directory.go_workspace"))}</a>'
                    else:
                        btn_html = f'<a class="claire-btn pri" href="/login">{html.escape(_t("directory.login"))}</a>'
                    content_html = (
                        '<section class="empty-state">'
                        f'<h2>{html.escape(_t("directory.empty_title"))}</h2>'
                        f'<p>{html.escape(_t("directory.empty"))}</p>'
                        f'{btn_html}'
                        '</section>'
                    )
                else:
                    cards = []
                    for a in accounts:
                        t_items = []
                        for t in a.themes:
                            t_url = f"/@{html.escape(a.username)}/themes/{t.number}/" if t.number else f"/@{html.escape(a.username)}/"
                            t_items.append(
                                f'<li><a href="{html.escape(t_url)}">{html.escape(t.label)}</a><span class="themes-count">({html.escape(_t("directory.theme_docs", count=t.documents))})</span></li>'
                            )
                        if t_items:
                            themes_html = f'<ul class="themes-list">{"".join(t_items)}</ul>'
                        else:
                            themes_html = f'<p class="obs-subtitle">{html.escape(_t("directory.no_themes"))}</p>'

                        card = (
                            '<article class="account-card">'
                            '<div class="account-header">'
                            f'<a class="account-name" href="/@{html.escape(a.username)}/">{html.escape(a.display_name or a.username)}'
                            f'<span class="account-handle">@{html.escape(a.username)}</span></a>'
                            f'<span class="badge">{html.escape(_t("directory.badge", themes=a.public_themes, documents=a.public_documents))}</span>'
                            '</div>'
                            f'{themes_html}'
                            '</article>'
                        )
                        cards.append(card)
                    content_html = f'<div class="obs-directory-grid">{"".join(cards)}</div>'

                pagination_parts = []
                if query.page:
                    if len(accounts) == query.limit:
                        last_id = ids.format_public_id(accounts[-1].public_id)
                        pagination_parts.append(f'<a href="/directory?page=true&max_id={last_id}">{html.escape(_t("directory.next"))} &rarr;</a>')
                    if query.max_id is not None and accounts:
                        first_id = ids.format_public_id(accounts[0].public_id)
                        pagination_parts.insert(0, f'<a href="/directory?page=true&min_id={first_id}">&larr; {html.escape(_t("directory.prev"))}</a>')
                pagination_html = f'<div class="pagination">{"".join(pagination_parts)}</div>' if pagination_parts else ""

                rendered_resp = accounts_common.render_template(
                    "public_directory.html",
                    text={
                        "title": _t("directory.title"),
                        "subtitle": _t("directory.subtitle"),
                    },
                    markup={
                        "common_appbar_html": appbar_html,
                        "page_actions_html": page_actions_html,
                        "content_html": content_html,
                        "pagination_html": pagination_html,
                        "footer_links_html": directory_footer_links_html,
                    },
                )
                body_bytes = bytes(rendered_resp.body)
                # Include locale, viewer identity, content hash, and pagination hash in the entity tag.
                etag_parts = [
                    locale,
                    str(account_id or ""),
                    hashlib.sha256(content_html.encode("utf-8")).hexdigest(),
                    hashlib.sha256(pagination_html.encode("utf-8")).hexdigest(),
                ] + [f"{a.public_id}:{a.public_themes}:{a.public_documents}" for a in accounts]
                etag = collections.collection_etag(etag_parts if etag_parts else ["empty"])
                return body_bytes, etag

            body_bytes, etag = await asyncio.to_thread(_render_directory_html)
            headers = collections.collection_cache_headers(anonymous=(account_id is None), etag=etag)
            headers["Vary"] += ", Accept-Language"
            headers["Referrer-Policy"] = accounts_common.FORM_PAGE_REFERRER_POLICY
            if request.headers.get("if-none-match") == etag:
                return Response(status_code=304, headers=headers)
            if request.method == "HEAD":
                return Response(status_code=200, headers=headers, media_type="text/html; charset=utf-8")
            return HTMLResponse(body_bytes, status_code=200, headers=headers)

        # JSON response
        if not query.page:
            root_data = collections.collection_root(collection_url=collection_url, total_items=total_items)
            etag = collections.collection_etag([f"root:{total_items}"])
            headers = collections.collection_cache_headers(anonymous=(account_id is None), etag=etag)
            if request.headers.get("if-none-match") == etag:
                return Response(status_code=304, headers=headers)
            if request.method == "HEAD":
                return Response(status_code=200, headers=headers, media_type="application/json")
            return JSONResponse(root_data, headers=headers)

        items = []
        etag_parts = []
        for a in accounts:
            num_str = ids.format_public_id(a.public_id)
            item_dict: dict[str, Any] = {
                "public_id": num_str,
                "username": a.username,
                "display_name": a.display_name,
                "url": f"{base_origin}/@{a.username}/",
                "public_themes": a.public_themes,
                "public_documents": a.public_documents,
                "created_at": a.created_at,
            }
            if a.themes:
                item_dict["themes"] = [
                    {
                        "number": str(t.number) if t.number is not None else str(t.id),
                        "url": f"{base_origin}/@{a.username}/themes/{t.number}/" if t.number else f"{base_origin}/@{a.username}/",
                        "label": t.label,
                        "is_personal": t.is_personal,
                        "documents": t.documents,
                    }
                    for t in a.themes
                ]
            items.append(item_dict)
            etag_parts.append(f"{a.public_id}:{a.public_themes}:{a.public_documents}")

        is_first_page = (query.max_id is None and query.min_id is None and query.since_id is None)
        page_data = collections.collection_page(
            collection_url=collection_url,
            query=query,
            items=items,
            item_number="public_id",
            is_first_page=is_first_page,
        )
        etag = collections.collection_etag(etag_parts if etag_parts else ["empty"])
        headers = collections.collection_cache_headers(anonymous=principal.is_anonymous, etag=etag)
        if request.headers.get("if-none-match") == etag:
            return Response(status_code=304, headers=headers)
        if request.method == "HEAD":
            return Response(status_code=200, headers=headers, media_type="application/json")
        return JSONResponse(page_data, headers=headers)

    async def public_tag_route(request: Request) -> Response:
        """Public ``/tags/{tag}`` page listing public notes tagged with ``tag`` (FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN FN6)."""
        import nh3
        from ..federation import notes as notes_text

        norm_tag = notes_text.normalize_hashtag(str(request.path_params.get("tag") or ""))
        if not norm_tag or len(norm_tag) > notes_text.NOTE_HASHTAG_MAX_CHARS or not any(ch.isalpha() for ch in norm_tag) or "/" in norm_tag:
            return Response("Not Found", status_code=404, media_type="text/plain; charset=utf-8")

        locale = get_locale()

        def _render_tag_html() -> tuple[bytes, str, int | None]:
            viewer_id, _viewer_username, _nav = _directory_viewer_nav(request, request_principal(request))
            base_origin = _public_origin(request).rstrip("/")
            conn = dbm.connect_existing(s.db_file, readonly=True)
            actors: dict[int, tuple[str, str]] = {}
            try:
                for row in conn.execute("SELECT id, username, display_name FROM accounts WHERE status='active' AND username IS NOT NULL").fetchall():
                    actors[int(row[0])] = (str(row[1]), str(row[2] or row[1]))
            finally:
                conn.close()
            matches: list[tuple[str, str, str, str, float]] = []
            cpath = client_db.client_db_path(s.db_file)
            if actors and cpath.is_file():
                client = client_db.connect_client_existing(cpath, readonly=True)
                try:
                    rows = client.execute("SELECT public_id, account_id, content_html, tags_json, published_at FROM federation_notes WHERE deleted_at IS NULL AND visibility='public' ORDER BY public_id DESC LIMIT 200").fetchall()
                finally:
                    client.close()
                for public_id, aid, content_html_raw, tags_raw, published_at in rows:
                    if int(aid) not in actors:
                        continue
                    try:
                        tags = json.loads(tags_raw)
                    except ValueError:
                        continue
                    if not isinstance(tags, list) or not any(isinstance(t, str) and notes_text.normalize_hashtag(t) == norm_tag for t in tags):
                        continue
                    u_name, d_name = actors[int(aid)]
                    safe_html = nh3.clean(str(content_html_raw or ""))
                    note_url = f"{base_origin}/ap/objects/{int(public_id)}"
                    matches.append((u_name, d_name, safe_html, note_url, float(published_at)))
                    if len(matches) >= 50:
                        break
            appbar_html = public_kb_routes.public_appbar_html(request, account_routes.context, active="directory")
            footer_links_html = (
                f'<a href="/">{html.escape(_t("kb.pub.nav_home"))}</a>'
                f'<a href="/directory">{html.escape(_t("directory.title"))}</a>'
                f'<a href="/about">{html.escape(_t("nav.about"))}</a>'
            )
            page_actions_html = f'<a class="claire-btn sec" href="/directory">{html.escape(_t("directory.title"))}</a>'
            if not matches:
                content_html = f'<section class="empty-state"><h2>#{html.escape(norm_tag)}</h2><p>{html.escape(_t("home.timeline.empty"))}</p></section>'
            else:
                cards = []
                for u_name, d_name, safe_html, note_url, published_at in matches[:50]:
                    ts = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(published_at))
                    cards.append(
                        '<article class="account-card">'
                        '<div class="account-header">'
                        f'<a class="account-name" href="/@{html.escape(u_name)}/">{html.escape(d_name)}<span class="account-handle">@{html.escape(u_name)}</span></a>'
                        f'<span class="badge"><a href="{html.escape(note_url, quote=True)}">{html.escape(ts)}</a></span>'
                        '</div>'
                        f'<div class="obs-note-body">{safe_html}</div>'
                        '</article>'
                    )
                content_html = f'<div class="obs-directory-grid">{"".join(cards)}</div>'
            rendered_resp = accounts_common.render_template(
                "public_directory.html",
                text={"title": f"#{norm_tag}", "subtitle": f"#{norm_tag} ({len(matches)})"},
                markup={
                    "common_appbar_html": appbar_html,
                    "page_actions_html": page_actions_html,
                    "content_html": content_html,
                    "pagination_html": "",
                    "footer_links_html": footer_links_html,
                },
            )
            body_bytes = bytes(rendered_resp.body)
            etag = collections.collection_etag([locale, str(viewer_id or ""), norm_tag, hashlib.sha256(body_bytes).hexdigest()])
            return body_bytes, etag, viewer_id

        body_bytes, etag, viewer_id = await asyncio.to_thread(_render_tag_html)
        headers = collections.collection_cache_headers(anonymous=(viewer_id is None), etag=etag)
        headers["Vary"] += ", Accept-Language"
        headers["Referrer-Policy"] = accounts_common.FORM_PAGE_REFERRER_POLICY
        if request.headers.get("if-none-match") == etag:
            return Response(status_code=304, headers=headers)
        if request.method == "HEAD":
            return Response(status_code=200, headers=headers, media_type="text/html; charset=utf-8")
        return HTMLResponse(body_bytes, status_code=200, headers=headers)

    # Knowledge base lifecycle (SHARED_KNOWLEDGE_BASES_AND_THEMES_DESIGN.md Section 10.1). The body field and its type of each setting. A field with another name is unknown and is ignored (CT23).
    _KB_TEXT_FIELDS = ("label", "description", "ga_measurement_id")
    _KB_BOOL_FIELDS = ("is_public", "presentation_enabled", "scribe_federation")
    _KB_SHARED_FIELDS = ("join_policy", "knowledge_type", "state", "scribe_note_visibility", "scribe_federation_scope")

    def _kb_settings_from_body(body: dict[str, Any]) -> dict[str, Any]:
        """The settings of a request body, with the types checked. A wrong type gets 400 with the name of the field."""
        if "fqdn" in body and body["fqdn"]:
            raise HTTPException(status_code=400, detail="FQDN assignment is deprecated and no longer supported")
        values: dict[str, Any] = {}
        for name in (*_KB_TEXT_FIELDS, *_KB_SHARED_FIELDS):
            if name in body:
                if name == "scribe_note_visibility" and body[name] is None:
                    values[name] = None
                    continue
                if not isinstance(body[name], str):
                    raise HTTPException(status_code=400, detail=f"{name}_invalid")
                values[name] = body[name]
        for name in _KB_BOOL_FIELDS:
            if name in body:
                if not isinstance(body[name], bool):
                    raise HTTPException(status_code=400, detail=f"{name}_invalid")
                values[name] = body[name]
        if "seed_entities" in body:
            values["seed_entities"] = body["seed_entities"]
        return values

    async def kb_create_route(request: Request) -> Response:
        """``POST /kb``: each active account makes shared knowledge bases, without a limit (CT3). The founder selects the knowledge type (required, CT12), can give seed entities, initial contributors, and Scribe Federation options, and becomes the first moderator (CT8)."""
        principal = request_principal(request)
        if principal.account_id is None:
            raise HTTPException(status_code=401, detail="authentication required")
        raw_body = await _json_object(request)
        values = _kb_settings_from_body(raw_body)
        if values.get("presentation_enabled") is True:
            raise HTTPException(status_code=400, detail="presentation_sealed")
        label = str(values.get("label") or "").strip()
        if not label:
            raise HTTPException(status_code=400, detail="label is required")
        if values.get("knowledge_type") not in ("real", "fictional"):
            raise HTTPException(status_code=400, detail="knowledge_type_required")
        for name in ("join_policy", "state"):
            if name in values:
                # A new shared knowledge base is ``active`` with the join policy ``approval`` (design Section 10.1). The settings route changes them.
                raise HTTPException(status_code=400, detail=f"{name}_not_at_create")
        if values.get("is_public", True) is False:
            raise HTTPException(status_code=400, detail="a shared knowledge base is always public")
        contributor_accounts = raw_body.get("contributor_accounts")
        if contributor_accounts is not None and (not isinstance(contributor_accounts, list) or not all(isinstance(x, str) for x in contributor_accounts)):
            raise HTTPException(status_code=400, detail="contributor_accounts_invalid")
        copy_members_from_kbs = raw_body.get("copy_members_from_kbs")
        if copy_members_from_kbs is not None and (not isinstance(copy_members_from_kbs, list) or not all(isinstance(x, str) for x in copy_members_from_kbs)):
            raise HTTPException(status_code=400, detail="copy_members_from_kbs_invalid")
        contributor_role = raw_body.get("contributor_role", "member")
        if not isinstance(contributor_role, str) or contributor_role not in ("member", "collaborator"):
            raise HTTPException(status_code=400, detail="contributor_role_invalid")
        if contributor_role == "collaborator":
            refused_step_up = step_up_response(principal)
            if refused_step_up is not None:
                return refused_step_up  # type: ignore[return-value]
        if "seed_entities" in values and values["seed_entities"] is not None:
            def _resolve_create_seeds() -> list[dict[str, Any]]:
                conn = dbm.connect_existing(s.db_file, readonly=True)
                try:
                    pool = allowed_seed_kb_ids(conn, account_id=principal.account_id)
                    return list(resolve_seed_entities(conn, values["seed_entities"], allowed_kb_ids=pool))
                finally:
                    conn.close()

            try:
                values["seed_entities"] = await asyncio.to_thread(_resolve_create_seeds)
            except ValueError as val_err:
                raise HTTPException(status_code=400, detail=str(val_err)) from val_err
        try:
            kb = await asyncio.to_thread(
                cases.create_shared_kb_with_contributors,
                theme_mgr,
                label=label,
                description=str(values.get("description") or "").strip(),
                ga_measurement_id=str(values.get("ga_measurement_id") or "").strip(),
                presentation_enabled=False,
                founder_account_id=int(principal.account_id),
                knowledge_type=values["knowledge_type"],
                seed_entities=values.get("seed_entities"),
                contributor_accounts=contributor_accounts,
                copy_members_from_kbs=copy_members_from_kbs,
                contributor_role=contributor_role,
                scribe_federation=bool(values.get("scribe_federation", False)),
                scribe_note_visibility=values.get("scribe_note_visibility"),
                scribe_federation_scope=str(values.get("scribe_federation_scope") or "local_only"),
            )
        except cases.CaseServiceError as exc:
            if exc.code == "invalid_request":
                raise HTTPException(status_code=exc.status, detail=exc.message) from exc
            return JSONResponse({"error": exc.code, "message": exc.message, **(dict(exc.details) if exc.details else {})}, status_code=exc.status)
        except ValueError as val_err:
            raise HTTPException(status_code=400, detail=str(val_err)) from val_err
        except Exception as exc:
            _log_operation_failure(request, "kb create", exc)
            raise HTTPException(status_code=500, detail="failed to make the knowledge base") from exc
        await asyncio.to_thread(_after_kb_founded, kb.id, int(principal.account_id))
        return JSONResponse({"ok": True, "knowledge_base": _kb_dict(kb)}, status_code=201)

    def _after_kb_founded(kb_id: int, founder_account_id: int) -> None:
        """A new shared knowledge base: each mutual collaborator of the founder becomes a collaborator at once (design Section 9.10 rule 2), then the automatic rules run (Section 9.9 rule 4: a new shared knowledge base with seed entities)."""
        conn = dbm.connect_existing(s.db_file)
        try:
            granted = auto_contribution.grant_mutual_collaborators(conn, kb_id=kb_id, founder_account_id=founder_account_id)
            conn.commit()
            if granted:
                notification_events.kb_role_given(s.db_file, kb_id=kb_id, account_ids=granted, role="collaborator", actor_account_id=founder_account_id)
        finally:
            conn.close()
        _auto_run_all()

    async def kb_settings_route(request: Request) -> Response:
        """``PATCH /kb/{number}/`` and ``PATCH /@{u}/`` (``PATCH /`` under the prefix): change the settings of the knowledge base that the path selects. A shared one needs the capability ``settings``; a personal one takes its account."""
        raw_body = await _json_object(request)
        values = _kb_settings_from_body(raw_body)
        worldview_override = raw_body.get("worldview_override", False)
        if not isinstance(worldview_override, bool):
            raise HTTPException(status_code=400, detail="worldview_override_invalid")
        reason_raw = raw_body.get("reason")
        if reason_raw is not None and not isinstance(reason_raw, str):
            raise HTTPException(status_code=400, detail="reason_invalid")
        kb = _select_kb(request)
        principal = request_principal(request)
        if kb.is_shared and principal.server_role != "admin":
            # The capability ``settings`` of a shared knowledge base has label, description, seed entities, join policy, knowledge type, and archive (design Section 6.2). The analytics ID and the presentation switch stay with the admin.
            refused = sorted(set(values) & {"ga_measurement_id", "presentation_enabled"})
            if refused:
                raise HTTPException(status_code=403, detail=f"{refused[0]}_admin_only")
        if values.get("presentation_enabled") is True:
            raise HTTPException(status_code=400, detail="presentation_sealed")

        def _read_old_effective() -> str | None:
            """The knowledge type before the change. None for a personal knowledge base, which has no knowledge type (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md rule U1)."""
            if s.db_file.is_file():
                conn = dbm.connect_existing(s.db_file, readonly=True)
                try:
                    return worldview.kb_knowledge_type(conn, kb.id)
                except (LookupError, ValueError):
                    pass
                finally:
                    conn.close()
            return kb.effective_knowledge_type

        old_effective = await asyncio.to_thread(_read_old_effective)
        if worldview_override and principal.server_role != "admin":
            return JSONResponse(
                {
                    "error": "worldview_firewall_admin_only",
                    "details": {
                        "source_worldview": old_effective,
                        "target_worldview": values.get("knowledge_type") or old_effective,
                        "operation": "update_kb",
                    },
                },
                status_code=403,
            )
        override_used = False
        cleaned_reason: str | None = None
        update_kwargs = dict(values)
        if kb.is_shared and "seed_entities" in values and values["seed_entities"] is not None:
            def _resolve_patch_seeds() -> list[dict[str, Any]]:
                conn = dbm.connect_existing(s.db_file, readonly=True)
                try:
                    pool = allowed_seed_kb_ids(conn, account_id=principal.account_id, target_kb_id=kb.id)
                    return list(resolve_seed_entities(conn, values["seed_entities"], allowed_kb_ids=pool))
                finally:
                    conn.close()

            try:
                resolved_patch_seeds = await asyncio.to_thread(_resolve_patch_seeds)
            except ValueError as v_err:
                raise HTTPException(status_code=400, detail=str(v_err)) from v_err
            values["seed_entities"] = resolved_patch_seeds
            update_kwargs["seed_entities"] = resolved_patch_seeds
        is_fictional_to_real = kb.is_shared and "knowledge_type" in values and old_effective == "fictional" and values["knowledge_type"] == "real"
        if is_fictional_to_real:
            if principal.server_role != "admin":
                return JSONResponse(
                    {
                        "error": "worldview_firewall_blocked",
                        "details": {"source_worldview": "fictional", "target_worldview": "real", "operation": "update_kb"},
                    },
                    status_code=403,
                )
            if not worldview_override:
                return JSONResponse(
                    {
                        "error": "worldview_override_required",
                        "details": {"source_worldview": "fictional", "target_worldview": "real", "operation": "update_kb"},
                    },
                    status_code=409,
                )
            refused_step_up = step_up_response(principal)
            if refused_step_up is not None:
                return refused_step_up
            try:
                cleaned_reason = worldview.validate_override_reason(reason_raw)
            except worldview.WorldviewFirewallError as exc:
                return JSONResponse(
                    {
                        "error": exc.code,
                        "message": str(exc),
                        "details": {"source_worldview": "fictional", "target_worldview": "real", "operation": "update_kb"},
                    },
                    status_code=exc.status_code,
                )
            override_used = True
            update_kwargs.update(
                {
                    "allow_worldview_override": True,
                    "actor_account_id": int(principal.account_id) if principal.account_id is not None else None,
                    "reason": cleaned_reason,
                    "operation": "update_kb",
                }
            )
        try:
            updated = await asyncio.to_thread(theme_mgr.update_kb, kb.id, **update_kwargs)
        except worldview.WorldviewFirewallError as fw_err:
            return JSONResponse({"error": fw_err.code, "details": fw_err.to_details()}, status_code=fw_err.status_code)
        except KeyError as k_err:
            raise HTTPException(status_code=404, detail="theme not found") from k_err
        except ValueError as v_err:
            if str(v_err) in ("scribe_federation_terminated", "scribe_federation_use_terminate"):
                return JSONResponse({"error": str(v_err)}, status_code=409)
            raise HTTPException(status_code=400, detail=str(v_err)) from v_err
        except Exception as exc:
            _log_operation_failure(request, "kb settings", exc)
            raise HTTPException(status_code=500, detail="failed to change the knowledge base") from exc
        if updated.is_shared:
            def _log() -> None:
                conn = dbm.connect_existing(s.db_file)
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
                        other_fields = sorted(set(values) - {"knowledge_type"})
                        if other_fields:
                            kb_collab.log_moderation(conn, kb_id=updated.id, actor_account_id=principal.account_id, action="settings", target=",".join(other_fields))
                    else:
                        kb_collab.log_moderation(conn, kb_id=updated.id, actor_account_id=principal.account_id, action="settings", target=",".join(sorted(values)))
                    conn.commit()
                finally:
                    conn.close()
                if override_used and principal.account_id is not None:
                    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(s.data_dir))
                    try:
                        auth_db.record_admin_audit(
                            auth_conn,
                            actor_account_id=int(principal.account_id),
                            action="kb_worldview_override",
                            detail={
                                "kb_id": updated.id,
                                "kb_number": updated.to_dict()["number"],
                                "from_worldview": old_effective,
                                "to_worldview": "real",
                                "operation": "update_kb",
                                "reason": cleaned_reason,
                            },
                        )
                    finally:
                        auth_conn.close()

            await asyncio.to_thread(_log)
            if "seed_entities" in values:
                await asyncio.to_thread(_auto_run_all)  # design Section 9.9 rule 4: a shared knowledge base gets seed entities
        return JSONResponse({"ok": True, "knowledge_base": _kb_dict(updated)})

    async def kb_delete_route(request: Request) -> JSONResponse:
        """``DELETE /kb/{number}/``: delete a shared knowledge base with its documents and graph (design Section 10.1: admin only, step-up). Without ``?apply=true`` the answer is the plan only (PRINCIPLES D3)."""
        kb = _select_kb(request)
        raw_apply = request.query_params.get("apply")
        if raw_apply not in (None, "true", "false"):
            raise HTTPException(status_code=400, detail="invalid_apply")
        if kb.is_personal:
            raise HTTPException(status_code=400, detail="kb_personal_cannot_delete")

        def _plan() -> dict[str, int]:
            conn = dbm.connect_existing(s.db_file, readonly=True)
            try:
                plan = dict(theme_summary(conn, include_hidden=True, kb_id=kb.id))
                plan["members"] = conn.execute("SELECT COUNT(*) FROM kb_memberships WHERE kb_id=?", (kb.id,)).fetchone()[0]
                plan["contributions"] = conn.execute("SELECT COUNT(*) FROM kb_contributions WHERE kb_id=?", (kb.id,)).fetchone()[0]
                return plan
            finally:
                conn.close()

        plan = await asyncio.to_thread(_plan)
        if raw_apply != "true":
            return JSONResponse({"ok": True, "applied": False, "knowledge_base": _kb_dict(kb), "would_delete": plan})
        try:
            deleted = await asyncio.to_thread(theme_mgr.delete_kb, kb.id, purge=True)
        except ValueError as v_err:
            raise HTTPException(status_code=400, detail=str(v_err)) from v_err
        except Exception as exc:
            _log_operation_failure(request, "kb delete", exc)
            raise HTTPException(status_code=500, detail="failed to delete the knowledge base") from exc
        if hasattr(service_pool, "remove_service"):
            service_pool.remove_service(deleted.id)
        principal = request_principal(request)
        if principal.account_id is not None:
            def _audit() -> None:
                auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(s.data_dir))
                try:
                    auth_db.record_admin_audit(auth_conn, actor_account_id=int(principal.account_id), action="kb_delete", detail={"kb_number": deleted.to_dict()["number"], "deleted": plan})
                finally:
                    auth_conn.close()

            await asyncio.to_thread(_audit)
        return JSONResponse({"ok": True, "applied": True, "deleted": _kb_dict(deleted), "would_delete": plan})

    # --- Membership and moderation (SHARED_KNOWLEDGE_BASES_AND_THEMES_DESIGN.md Section 10.2) ---

    _MEMBER_ACTIONS = ("approve", "ban", "remove")
    _MEMBER_ROLES = ("member", "collaborator")  # the role ``moderator`` has its own admin route
    _MAX_REASON_LENGTH = 500

    def _shared_kb_of_path(request: Request) -> KnowledgeBaseInfo:
        """The shared knowledge base that the path pins. A personal knowledge base has no members: 404."""
        kb = _select_kb(request)
        if not kb.is_shared:
            raise HTTPException(status_code=404, detail="theme not found")
        return kb

    def _member_view(row: dict[str, Any], *, mode: str) -> dict[str, Any]:
        """One member for a response. The account is its public number. The username is included in network mode for any account with a USERNAME (decision GD8)."""
        view: dict[str, Any] = {
            "number": ids.format_public_id(int(row["membership_public_id"])),
            "account": ids.format_public_id(int(row["account_public_id"])),
            "display_name": row["display_name"],
            "role": row["role"],
            "state": row["state"],
            "requested_at": row["requested_at"],
            "decided_at": row["decided_at"],
        }
        if mode == "network" and row["username"]:
            view["username"] = row["username"]
        return view

    def _member_row(conn: sqlite3.Connection, kb_id: int, account_id: int) -> dict[str, Any] | None:
        rows = [r for r in kb_collab.members_with_accounts(conn, kb_id, states=kb_collab.MEMBERSHIP_STATES) if r["account_id"] == account_id]
        return rows[0] if rows else None

    def _account_of_path(conn: sqlite3.Connection, request: Request) -> accounts_store.Account:
        """The account of the path parameter ``account`` (its public number). An account that is not there, or is not ``active``, gets 404."""
        try:
            public_id = ids.parse_public_id(str(request.path_params.get("account") or ""))
        except ValueError:
            raise HTTPException(status_code=404, detail="account_not_found") from None
        account = accounts_store.AccountStore(conn).find_by_public_id(public_id)
        if account is None or account.status != "active":
            raise HTTPException(status_code=404, detail="account_not_found")
        return account

    def _reason_of(body: dict[str, Any]) -> str:
        reason = body.get("reason", "")
        if not isinstance(reason, str) or len(reason) > _MAX_REASON_LENGTH:
            raise HTTPException(status_code=400, detail="reason_invalid")
        return reason.strip()

    async def kb_join_route(request: Request) -> JSONResponse:
        """``POST /kb/{number}/membership``: ``open`` makes an active member, ``approval`` a pending one. A banned account and an archived knowledge base get 403."""
        kb = _shared_kb_of_path(request)
        principal = request_principal(request)
        if kb.state == "archived":
            raise HTTPException(status_code=403, detail="kb_archived")
        mode = request_namespace(request).mode

        def _join() -> tuple[dict[str, Any], bool]:
            conn = dbm.connect_existing(s.db_file)
            try:
                account_id = int(principal.account_id)
                current = kb_collab.get_membership(conn, kb.id, account_id)
                created = current is None
                if created:
                    kb_collab.add_membership(conn, kb_id=kb.id, account_id=account_id, role="member", state="active" if kb.join_policy == "open" else "pending")
                    conn.commit()
                    if kb.join_policy != "open":
                        notification_events.kb_join_request(s.db_file, kb_id=kb.id, actor_account_id=account_id)
                row = _member_row(conn, kb.id, account_id)
                assert row is not None
                return _member_view(row, mode=mode), created
            finally:
                conn.close()

        member, created = await asyncio.to_thread(_join)
        return JSONResponse({"ok": True, "membership": member}, status_code=201 if created else 200)

    async def kb_leave_route(request: Request) -> JSONResponse:
        """``DELETE /kb/{number}/membership``: leave, or withdraw a join request. The last moderator cannot leave (409)."""
        kb = _shared_kb_of_path(request)
        principal = request_principal(request)

        def _leave() -> None:
            conn = dbm.connect_existing(s.db_file)
            try:
                account_id = int(principal.account_id)
                current = kb_collab.get_membership(conn, kb.id, account_id)
                if current is None:
                    raise HTTPException(status_code=404, detail="membership_not_found")
                if current["role"] == "moderator" and current["state"] == "active" and kb_collab.active_moderators(conn, kb.id) == [account_id]:
                    raise HTTPException(status_code=409, detail="last_moderator")
                kb_collab.delete_membership(conn, kb.id, account_id)
                if current["state"] == "active" and current["role"] != "member":
                    # A role ends: a role change (design Section 6.8 rule 3).
                    kb_collab.log_moderation(conn, kb_id=kb.id, actor_account_id=account_id, action="leave", target=str(request_principal_public_id(conn, account_id)), reason=current["role"])
                conn.commit()
            finally:
                conn.close()

        await asyncio.to_thread(_leave)
        return JSONResponse({"ok": True})

    def request_principal_public_id(conn: sqlite3.Connection, account_id: int) -> str:
        return ids.format_public_id(accounts_store.AccountStore(conn).get(account_id).public_id)

    async def kb_members_route(request: Request) -> Response:
        """``GET /kb/{number}/members``: the active members with their roles, for each reader. An account with the capability ``people`` also gets the pending and the banned entries."""
        kb = _shared_kb_of_path(request)
        sees_all = _kb_decide(request, kb, "people") == "allow"
        mode = request_namespace(request).mode

        def _members() -> list[dict[str, Any]]:
            conn = dbm.connect_existing(s.db_file, readonly=True)
            try:
                states = kb_collab.MEMBERSHIP_STATES if sees_all else ("active",)
                return [_member_view(r, mode=mode) for r in kb_collab.members_with_accounts(conn, kb.id, states=states)]
            finally:
                conn.close()

        items = await asyncio.to_thread(_members)
        collection_url = f"{_public_origin(request)}{kb_base_path(kb.number)}members"
        return _collection_response(request, collection_url=collection_url, items=items, extra={"members": items})

    async def kb_moderation_log_route(request: Request) -> Response:
        """``GET /kb/{number}/moderation-log`` (capability ``people``): the moderation log of the shared knowledge base, the newest first. ``actor`` null is the server, or an account that is gone."""
        kb = _shared_kb_of_path(request)

        def _log() -> list[dict[str, Any]]:
            conn = dbm.connect_existing(s.db_file, readonly=True)
            try:
                store = accounts_store.AccountStore(conn)
                actors: dict[int, dict[str, Any] | None] = {}
                items = []
                for row in reversed(kb_collab.list_moderation_log(conn, kb.id)):
                    actor_id = row["actor_account_id"]
                    if actor_id is not None and int(actor_id) not in actors:
                        try:
                            account = store.get(int(actor_id))
                            actors[int(actor_id)] = {"account": ids.format_public_id(account.public_id), "display_name": account.display_name}
                        except accounts_store.AccountNotFound:
                            actors[int(actor_id)] = None
                    # ``number`` is the cursor of the collection pages: the sequence number of the entry in the log.
                    items.append({"number": str(int(row["id"])), "action": row["action"], "actor": None if actor_id is None else actors[int(actor_id)], "target": row["target"], "reason": row["reason"], "created_at": row["created_at"]})
                return items
            finally:
                conn.close()

        items = await asyncio.to_thread(_log)
        return _collection_response(request, collection_url=f"{_public_origin(request)}{kb_base_path(kb.number)}moderation-log", items=items, extra={"log": items})

    async def kb_auto_denials_route(request: Request) -> JSONResponse:
        """``GET /kb/{number}/auto-denials`` (capability ``people``): private list of accounts denied future auto-contributions and auto-contributors."""
        kb = _shared_kb_of_path(request)

        def _load() -> dict[str, Any]:
            conn = dbm.connect_existing(s.db_file, readonly=True)
            try:
                store = accounts_store.AccountStore(conn)
                denial_rows = kb_collab.list_auto_denials(conn, kb.id)
                denied_map = {row["account_id"]: row for row in denial_rows}
                stats_rows = conn.execute(
                    "SELECT contributor_account_id, SUM(CASE WHEN origin='auto' THEN 1 ELSE 0 END) AS auto_count, "
                    "MAX(CASE WHEN origin='auto' THEN contributed_at ELSE NULL END) AS last_auto_at "
                    "FROM kb_contributions WHERE kb_id=? AND contributor_account_id IS NOT NULL GROUP BY contributor_account_id",
                    (kb.id,),
                ).fetchall()
                stats_by_account = {
                    int(r["contributor_account_id"]): {
                        "auto_count": int(r["auto_count"] or 0),
                        "last_auto_at": None if r["last_auto_at"] is None else float(r["last_auto_at"]),
                    }
                    for r in stats_rows
                }
                roles_by_account = {
                    int(m["account_id"]): str(m["role"])
                    for m in kb_collab.list_memberships(conn, kb.id, state="active")
                }
                account_ids = set(denied_map) | {aid for aid, st in stats_by_account.items() if int(st["auto_count"] or 0) > 0}
                account_cache: dict[int, accounts_store.Account] = {}
                for aid in account_ids:
                    try:
                        account_cache[aid] = store.get(aid)
                    except accounts_store.AccountNotFound:
                        continue
                denials = []
                for row in denial_rows:
                    acc = account_cache.get(row["account_id"])
                    if acc is None:
                        continue
                    denials.append(
                        {
                            "account": ids.format_public_id(acc.public_id),
                            "username": acc.username,
                            "display_name": acc.display_name,
                            "denied_at": row["created_at"],
                        }
                    )
                contributors = []
                for aid, acc in account_cache.items():
                    st = stats_by_account.get(aid, {"auto_count": 0, "last_auto_at": None})
                    contributors.append(
                        {
                            "account": ids.format_public_id(acc.public_id),
                            "username": acc.username,
                            "display_name": acc.display_name,
                            "role": roles_by_account.get(aid),
                            "auto_count": st["auto_count"],
                            "last_auto_at": st["last_auto_at"],
                            "denied": aid in denied_map,
                        }
                    )
                def _contrib_sort_key(item: dict[str, Any]) -> tuple[bool, float, str, str]:
                    last_at = item["last_auto_at"]
                    return (
                        not bool(item["denied"]),
                        -float(last_at) if isinstance(last_at, (int, float)) else 0.0,
                        str(item["display_name"] or "").casefold(),
                        str(item["account"]),
                    )

                contributors.sort(key=_contrib_sort_key)
                return {"denials": denials, "contributors": contributors}
            finally:
                conn.close()

        return JSONResponse(await asyncio.to_thread(_load))

    async def kb_auto_denial_route(request: Request) -> JSONResponse:
        """``PUT`` / ``DELETE /kb/{number}/auto-denials/{account}`` (capability ``people``, no step-up): privately deny or re-allow future auto-contributions."""
        kb = _shared_kb_of_path(request)
        principal = request_principal(request)
        deny = request.method == "PUT"

        def _update() -> dict[str, Any]:
            conn = dbm.connect_existing(s.db_file)
            try:
                actor_id = int(principal.account_id) if principal.account_id is not None else None
                target = _account_of_path(conn, request)
                if deny and actor_id is not None and target.id == actor_id:
                    raise HTTPException(status_code=400, detail="self_not_allowed")
                target_number = ids.format_public_id(target.public_id)
                if deny:
                    if kb_collab.set_auto_denial(conn, kb_id=kb.id, account_id=target.id, denied_by_account_id=actor_id):
                        kb_collab.log_moderation(conn, kb_id=kb.id, actor_account_id=actor_id, action="auto_deny", target=target_number)
                else:
                    if kb_collab.remove_auto_denial(conn, kb_id=kb.id, account_id=target.id):
                        kb_collab.log_moderation(conn, kb_id=kb.id, actor_account_id=actor_id, action="auto_allow", target=target_number)
                conn.commit()
                return {"ok": True, "denied": deny}
            finally:
                conn.close()

        return JSONResponse(await asyncio.to_thread(_update))

    async def kb_member_change_route(request: Request) -> Response:
        """``PATCH /kb/{number}/members/{account}`` (capability ``people``): ``{"action": "approve" | "ban" | "remove"}``, or ``{"role": "collaborator" | "member"}``. A role change needs a recent sign-in in a session (design Section 6.8). A moderator cannot change another moderator."""
        kb = _shared_kb_of_path(request)
        principal = request_principal(request)
        body = await _json_object(request)
        action, role = body.get("action"), body.get("role")
        if (action is None) == (role is None):
            raise HTTPException(status_code=400, detail="action_or_role_required")
        if action is not None and action not in _MEMBER_ACTIONS:
            raise HTTPException(status_code=400, detail="action_invalid")
        if role is not None and role not in _MEMBER_ROLES:
            raise HTTPException(status_code=400, detail="role_invalid")
        reason = _reason_of(body)
        if role is not None:
            refused = step_up_response(principal)
            if refused is not None:
                return refused
        mode = request_namespace(request).mode

        def _change() -> dict[str, Any] | None:
            conn = dbm.connect_existing(s.db_file)
            try:
                actor_id = int(principal.account_id)
                target = _account_of_path(conn, request)
                if target.id == actor_id:
                    raise HTTPException(status_code=400, detail="self_not_allowed")
                current = kb_collab.get_membership(conn, kb.id, target.id)
                if current is not None and current["role"] == "moderator" and current["state"] == "active":
                    # Only the admin changes a moderator, and only by the admin route (``/api/admin/kb/{number}/moderators/{account}``: recent sign-in and admin audit, design Sections 6.8 and 10.2). This route never ends a moderator role, also not by ``ban`` or ``remove``.
                    raise HTTPException(status_code=403, detail="moderator_protected")
                log_action = action if action is not None else f"role_{role}"
                if action == "approve":
                    if current is None or current["state"] != "pending":
                        raise HTTPException(status_code=409, detail="not_pending")
                    kb_collab.update_membership(conn, kb_id=kb.id, account_id=target.id, role="member", state="active", decided_by_account_id=actor_id)
                elif action == "ban":
                    if current is None:
                        kb_collab.add_membership(conn, kb_id=kb.id, account_id=target.id, role="member", state="banned", decided_by_account_id=actor_id)
                    else:
                        kb_collab.update_membership(conn, kb_id=kb.id, account_id=target.id, role="member", state="banned", decided_by_account_id=actor_id)
                elif action == "remove":
                    if current is None:
                        raise HTTPException(status_code=404, detail="membership_not_found")
                    kb_collab.delete_membership(conn, kb.id, target.id)
                else:
                    # Design Section 6.2 rule 4: a collaborator must be an active member first. To remove the role makes it a member again.
                    if current is None or current["state"] != "active":
                        raise HTTPException(status_code=409, detail="not_active_member")
                    kb_collab.update_membership(conn, kb_id=kb.id, account_id=target.id, role=role, decided_by_account_id=actor_id)
                kb_collab.log_moderation(conn, kb_id=kb.id, actor_account_id=actor_id, action=log_action, target=ids.format_public_id(target.public_id), reason=reason)
                conn.commit()
                if action == "approve":
                    notification_events.kb_join_approved(s.db_file, kb_id=kb.id, account_id=target.id, actor_account_id=actor_id)
                elif role == "collaborator" and (current is None or current["role"] != "collaborator"):
                    notification_events.kb_role_given(s.db_file, kb_id=kb.id, account_ids=[target.id], role="collaborator", actor_account_id=actor_id)
                row = _member_row(conn, kb.id, target.id)
                return None if row is None else _member_view(row, mode=mode)
            finally:
                conn.close()

        member = await asyncio.to_thread(_change)
        return JSONResponse({"ok": True, "member": member})

    def _case_bff_error(exc: cases.CaseServiceError) -> JSONResponse:
        extra = dict(exc.details) if exc.details else {}
        return JSONResponse({"error": exc.code, "message": exc.message, **extra}, status_code=exc.status)

    def _actor_for_shared_kb(conn: sqlite3.Connection, request: Request, kb: KnowledgeBaseInfo) -> kb_access.Actor:
        principal = request_principal(request)
        scope = principal.scope if principal.scope in ("owner", "write", "readonly") else None
        account_id = int(principal.account_id) if (principal.account_id is not None and scope is not None) else None
        membership: tuple[str, str] | None = None
        if account_id is not None:
            m_row = kb_collab.get_membership(conn, kb.id, account_id)
            if m_row is not None:
                membership = (str(m_row["role"]), str(m_row["state"]))
        return kb_access.Actor(
            account_id=account_id,
            scope=scope,
            is_admin=principal.server_role == "admin",
            membership=membership,
        )

    def _bff_origin_and_host(request: Request) -> tuple[str, str]:
        origin = _public_origin(request)
        parsed = urlsplit(origin)
        host = (parsed.netloc or parsed.path or request.headers.get("host") or "localhost").strip().lower()
        return origin, host

    def _parse_ext_id(raw: str | int, *, code: str = "invalid_id") -> int:
        try:
            num = ids.parse_public_id(raw)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=code) from exc
        if num < ids.MIN_CURRENT_NUMBER:
            raise HTTPException(status_code=400, detail=code)
        return num

    async def kb_members_bulk_route(request: Request) -> Response:
        from .v1.schemas import BulkMembersRequest

        kb = _shared_kb_of_path(request)
        principal = request_principal(request)
        if principal.account_id is None:
            raise HTTPException(status_code=401, detail="authentication required")
        actor_account_id = int(principal.account_id)
        raw = await _json_object(request)
        try:
            body = BulkMembersRequest.model_validate(raw)
        except ValidationError as exc:
            return JSONResponse({"error": "validation_error", "details": exc.errors()}, status_code=422)
        if body.role == "collaborator":
            refused = step_up_response(principal)
            if refused is not None:
                return refused

        def _work() -> dict[str, Any]:
            conn = dbm.connect_existing(s.db_file)
            try:
                result = cases.add_bulk_contributors(
                    conn,
                    kb=kb,
                    actor_account_id=actor_account_id,
                    contributor_accounts=body.contributor_accounts,
                    copy_members_from_kbs=body.copy_members_from_kbs,
                    role=body.role,
                )
                conn.commit()
                return result
            finally:
                conn.close()

        try:
            result = await asyncio.to_thread(_work)
        except cases.CaseServiceError as exc:
            return _case_bff_error(exc)
        return JSONResponse({"ok": True, **result})

    async def kb_scribe_terminate_route(request: Request) -> Response:
        from .v1.schemas import TerminateScribeFederationRequest

        kb = _shared_kb_of_path(request)
        principal = request_principal(request)
        if principal.account_id is None:
            raise HTTPException(status_code=401, detail="authentication required")
        actor_account_id = int(principal.account_id)
        refused = step_up_response(principal)
        if refused is not None:
            return refused
        raw = await _json_object(request)
        try:
            body = TerminateScribeFederationRequest.model_validate(raw)
        except ValidationError as exc:
            return JSONResponse({"error": "validation_error", "details": exc.errors()}, status_code=422)

        def _work() -> dict[str, Any]:
            conn = dbm.connect_existing(s.db_file)
            try:
                result = cases.terminate_scribe_federation(conn, kb=kb, actor_account_id=actor_account_id, confirm=body.confirm)
                if kb.number is not None:
                    federation_store.add_outbox_task(conn, account_id=-int(kb.number), kind="update_actor", object_public_id=None, now=time.time())
                acct = accounts_store.AccountStore(conn).get(int(result["scribe_terminated_by_account_id"]))
                conn.commit()
                return {
                    "scribe_federation_state": result["scribe_federation_state"],
                    "scribe_terminated_at": result["scribe_terminated_at"],
                    "scribe_terminated_by_account": ids.format_public_id(acct.public_id),
                    "follower_count": result["follower_count"],
                }
            finally:
                conn.close()

        try:
            result = await asyncio.to_thread(_work)
        except cases.CaseServiceError as exc:
            return _case_bff_error(exc)
        return JSONResponse({"ok": True, **result})

    async def kb_cases_route(request: Request) -> Response:
        from .v1.pagination import decode_number_cursor, encode_number_cursor, parse_limit
        from .v1.schemas import CreateCaseRequest

        kb = _shared_kb_of_path(request)
        kb_num = ids.format_public_id(kb.number) if kb.number is not None else str(kb.id)
        if request.method in ("GET", "HEAD"):
            from .v1 import cases as v1_cases
            status_filter = request.query_params.get("status")
            try:
                limit = parse_limit(request.query_params.get("limit"), default=50, maximum=100)
            except ValueError as exc:
                return JSONResponse({"error": "invalid_limit", "message": str(exc)}, status_code=400)
            raw_cur = request.query_params.get("cursor")
            max_pub: int | None = None
            if raw_cur is not None and raw_cur.strip():
                val = raw_cur.strip()
                if val.isascii() and val.isdigit():
                    max_pub = _parse_ext_id(val, code="invalid_cursor")
                else:
                    try:
                        max_pub = decode_number_cursor(val)
                    except ValueError:
                        return JSONResponse({"error": "invalid_cursor"}, status_code=400)

            def _list() -> dict[str, Any]:
                conn = dbm.connect_existing(s.db_file, readonly=True)
                try:
                    rows = cases.list_cases(conn, kb=kb, status=status_filter, limit=limit + 1, max_public_id=max_pub)
                    total_row = conn.execute(
                        "SELECT COUNT(*) FROM kb_cases WHERE kb_id=?" + (" AND status=?" if status_filter is not None else ""),
                        (kb.id, status_filter) if status_filter is not None else (kb.id,),
                    ).fetchone()
                    total = int(total_row[0]) if total_row is not None else 0
                finally:
                    conn.close()
                has_more = len(rows) > limit
                page = rows[:limit]
                next_cur = encode_number_cursor(int(page[-1]["public_id"])) if has_more and page else None
                return {"items": [v1_cases.serialize_case_summary(r, kb_number=kb_num) for r in page], "next_cursor": next_cur, "total": total}

            try:
                payload = await asyncio.to_thread(_list)
            except cases.CaseServiceError as exc:
                return _case_bff_error(exc)
            return JSONResponse(payload)

        from .v1 import cases as v1_cases
        raw = await _json_object(request)
        try:
            body = CreateCaseRequest.model_validate(raw)
        except ValidationError as exc:
            return JSONResponse({"error": "validation_error", "details": exc.errors()}, status_code=422)
        initial_items = [{"item_kind": i.item_kind, "item_id": i.item_id, "note": i.note} for i in body.initial_items]

        def _create() -> tuple[dict[str, Any], list[dict[str, Any]]]:
            emitted: list[dict[str, Any]] = []
            conn = dbm.connect_existing(s.db_file)
            try:
                actor = _actor_for_shared_kb(conn, request, kb)
                created = cases.create_case(conn, kb=kb, actor=actor, title=body.title, summary=body.summary, initial_items=initial_items, agent_id=body.agent_id, emitted_events=emitted)
                detail = cases.get_case_detail(conn, kb=kb, case_public_id=int(created["public_id"]))
                conn.commit()
                return {"case": v1_cases.serialize_case_detail(detail, kb_number=kb_num)}, emitted
            finally:
                conn.close()

        try:
            payload, emitted = await asyncio.to_thread(_create)
        except cases.CaseServiceError as exc:
            return _case_bff_error(exc)
        cases.notify_case_events_committed(emitted)
        return JSONResponse(payload, status_code=201)

    async def kb_case_detail_route(request: Request) -> Response:
        from .v1 import cases as v1_cases
        from .v1.schemas import UpdateCaseRequest

        kb = _shared_kb_of_path(request)
        kb_num = ids.format_public_id(kb.number) if kb.number is not None else str(kb.id)
        case_pub = _parse_ext_id(str(request.path_params.get("case_id") or ""), code="case_not_found")
        if request.method in ("GET", "HEAD"):
            def _get() -> dict[str, Any]:
                conn = dbm.connect_existing(s.db_file, readonly=True)
                try:
                    detail = cases.get_case_detail(conn, kb=kb, case_public_id=case_pub)
                    return {"case": v1_cases.serialize_case_detail(detail, kb_number=kb_num)}
                finally:
                    conn.close()

            try:
                payload = await asyncio.to_thread(_get)
            except cases.CaseServiceError as exc:
                return _case_bff_error(exc)
            return JSONResponse(payload)

        raw = await _json_object(request)
        try:
            body = UpdateCaseRequest.model_validate(raw)
        except ValidationError as exc:
            return JSONResponse({"error": "validation_error", "details": exc.errors()}, status_code=422)

        def _patch() -> tuple[dict[str, Any], list[dict[str, Any]]]:
            emitted: list[dict[str, Any]] = []
            conn = dbm.connect_existing(s.db_file)
            try:
                actor = _actor_for_shared_kb(conn, request, kb)
                updated = cases.update_case(conn, kb=kb, case_public_id=case_pub, actor=actor, title=body.title, summary=body.summary, status=body.status, emitted_events=emitted)
                conn.commit()
                return {"case": v1_cases.serialize_case_summary(updated, kb_number=kb_num)}, emitted
            finally:
                conn.close()

        try:
            payload, emitted = await asyncio.to_thread(_patch)
        except cases.CaseServiceError as exc:
            return _case_bff_error(exc)
        cases.notify_case_events_committed(emitted)
        return JSONResponse(payload)

    async def kb_case_items_route(request: Request) -> Response:
        from .v1 import cases as v1_cases
        from .v1.schemas import AddCaseItemRequest

        kb = _shared_kb_of_path(request)
        case_pub = _parse_ext_id(str(request.path_params.get("case_id") or ""), code="case_not_found")
        raw = await _json_object(request)
        try:
            body = AddCaseItemRequest.model_validate(raw)
        except ValidationError as exc:
            return JSONResponse({"error": "validation_error", "details": exc.errors()}, status_code=422)

        def _link() -> tuple[dict[str, Any], bool, list[dict[str, Any]]]:
            emitted: list[dict[str, Any]] = []
            conn = dbm.connect_existing(s.db_file)
            try:
                actor = _actor_for_shared_kb(conn, request, kb)
                item, created = cases.link_case_item(conn, kb=kb, case_public_id=case_pub, actor=actor, item_kind=body.item_kind, item_id=body.item_id, note=body.note, agent_id=body.agent_id, emitted_events=emitted)
                detail = cases.get_case_detail(conn, kb=kb, case_public_id=case_pub)
                conn.commit()
                enriched = next((i for i in detail["items"] if i["item_kind"] == item["item_kind"] and i["item_id"] == item["item_id"]), item)
                return {"created": created, "item": v1_cases.serialize_case_item(enriched)}, created, emitted
            finally:
                conn.close()

        try:
            payload, created, emitted = await asyncio.to_thread(_link)
        except cases.CaseServiceError as exc:
            return _case_bff_error(exc)
        cases.notify_case_events_committed(emitted)
        return JSONResponse(payload, status_code=201 if created else 200)

    async def kb_case_item_delete_route(request: Request) -> Response:
        kb = _shared_kb_of_path(request)
        case_pub = _parse_ext_id(str(request.path_params.get("case_id") or ""), code="case_not_found")
        item_kind = str(request.path_params.get("item_kind") or "").strip()
        item_id = str(request.path_params.get("item_id") or "").strip()

        def _unlink() -> dict[str, Any]:
            conn = dbm.connect_existing(s.db_file)
            try:
                actor = _actor_for_shared_kb(conn, request, kb)
                removed = cases.unlink_case_item(conn, kb=kb, case_public_id=case_pub, actor=actor, item_kind=item_kind, item_id=item_id)
                conn.commit()
                return {"removed": removed}
            finally:
                conn.close()

        try:
            payload = await asyncio.to_thread(_unlink)
        except cases.CaseServiceError as exc:
            return _case_bff_error(exc)
        return JSONResponse(payload)

    async def kb_case_digest_route(request: Request) -> Response:
        from .v1 import cases as v1_cases

        kb = _shared_kb_of_path(request)
        kb_num = ids.format_public_id(kb.number) if kb.number is not None else str(kb.id)
        case_pub = _parse_ext_id(str(request.path_params.get("case_id") or ""), code="case_not_found")
        origin, _ = _bff_origin_and_host(request)

        def _digest() -> dict[str, Any]:
            conn = dbm.connect_existing(s.db_file, readonly=True)
            try:
                actor = _actor_for_shared_kb(conn, request, kb)
                digest = cases.build_case_digest(conn, kb=kb, case_public_id=case_pub, actor=actor, origin=origin)
                return v1_cases.serialize_case_digest(digest, kb_number=kb_num)
            finally:
                conn.close()

        try:
            payload = await asyncio.to_thread(_digest)
        except cases.CaseServiceError as exc:
            return _case_bff_error(exc)
        return JSONResponse(payload)

    async def kb_case_research_route(request: Request) -> Response:
        from .v1 import cases as v1_cases
        from .v1.schemas import CaseResearchRequest

        kb = _shared_kb_of_path(request)
        kb_num = ids.format_public_id(kb.number) if kb.number is not None else str(kb.id)
        case_pub = _parse_ext_id(str(request.path_params.get("case_id") or ""), code="case_not_found")
        origin, host = _bff_origin_and_host(request)
        raw = await _json_object(request)
        try:
            body = CaseResearchRequest.model_validate(raw)
        except ValidationError as exc:
            return JSONResponse({"error": "validation_error", "details": exc.errors()}, status_code=422)
        parent_pub = _parse_ext_id(body.parent_id, code="timeline_parent_not_found") if body.parent_id is not None else None
        sources = [{"title": src.title, "url": src.url, "snippet": src.snippet, "kind": src.kind, "id": src.id} for src in body.sources]

        def _research() -> tuple[dict[str, Any], list[dict[str, Any]]]:
            emitted: list[dict[str, Any]] = []
            conn = dbm.connect_existing(s.db_file)
            try:
                actor = _actor_for_shared_kb(conn, request, kb)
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
                return v1_cases.serialize_case_research(result, kb_number=kb_num), emitted
            finally:
                conn.close()

        try:
            payload, emitted = await asyncio.to_thread(_research)
        except cases.CaseServiceError as exc:
            return _case_bff_error(exc)
        cases.notify_case_events_committed(emitted)
        return JSONResponse(payload, status_code=201)

    async def kb_timeline_permissions_route(request: Request) -> Response:
        from .v1 import cases as v1_cases

        kb = _shared_kb_of_path(request)
        origin, host = _bff_origin_and_host(request)
        agent_id = request.query_params.get("agent_id")
        raw_case = request.query_params.get("case_id")
        case_pub = _parse_ext_id(raw_case, code="case_not_found") if raw_case is not None else None

        def _eval() -> dict[str, Any]:
            conn = dbm.connect_existing(s.db_file, readonly=True)
            try:
                actor = _actor_for_shared_kb(conn, request, kb)
                res = cases.evaluate_timeline_permissions(conn, kb=kb, actor=actor, agent_id=agent_id, case_public_id=case_pub, origin=origin, handle_host=host)
                return v1_cases.serialize_timeline_permissions(res)
            finally:
                conn.close()

        try:
            payload = await asyncio.to_thread(_eval)
        except cases.CaseServiceError as exc:
            return _case_bff_error(exc)
        return JSONResponse(payload)

    async def kb_timeline_media_route(request: Request) -> Response:
        from .v1.schemas import CreateScribeMediaRequest

        kb = _shared_kb_of_path(request)
        origin, host = _bff_origin_and_host(request)
        ctype = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        raw_bytes: bytes | None = None
        spec: dict[str, Any] | None = None
        kind = ""
        agent_id: str | None = None
        case_pub: int | None = None
        alt_text = ""

        if ctype == "multipart/form-data":
            form = await request.form(max_part_size=12 * 1024 * 1024)
            kind = str(form.get("kind") or "").strip()
            raw_agent = form.get("agent_id")
            agent_id = str(raw_agent).strip() if isinstance(raw_agent, str) and raw_agent.strip() else None
            if "case_id" in form:
                raw_case = form.get("case_id")
                if not isinstance(raw_case, str):
                    return JSONResponse({"error": "case_not_found"}, status_code=400)
                case_pub = _parse_ext_id(raw_case.strip(), code="case_not_found")
            raw_alt = form.get("alt_text")
            alt_text = str(raw_alt).strip() if isinstance(raw_alt, str) else ""
            raw_spec = form.get("spec")
            if isinstance(raw_spec, str) and raw_spec.strip():
                try:
                    parsed_spec = json.loads(raw_spec)
                except json.JSONDecodeError as exc:
                    return JSONResponse({"error": "invalid_media_spec"}, status_code=400)
                if not isinstance(parsed_spec, dict):
                    return JSONResponse({"error": "invalid_media_spec"}, status_code=400)
                spec = parsed_spec
            upload = form.get("file") or form.get("upload")
            if isinstance(upload, UploadFile):
                raw_bytes = await upload.read()
        else:
            raw = await _json_object(request, max_bytes=12 * 1024 * 1024)
            try:
                body = CreateScribeMediaRequest.model_validate(raw)
            except ValidationError as exc:
                return JSONResponse({"error": "validation_error", "details": exc.errors()}, status_code=422)
            kind = body.kind
            agent_id = body.agent_id
            case_pub = _parse_ext_id(body.case_id, code="case_not_found") if body.case_id is not None else None
            alt_text = body.alt_text
            spec = body.spec
            if body.content_base64 is not None:
                try:
                    raw_bytes = base64.b64decode(body.content_base64.encode("ascii"), validate=True)
                except (ValueError, binascii.Error, UnicodeEncodeError):
                    return JSONResponse({"error": "invalid_media_base64"}, status_code=400)

        conn = dbm.connect_existing(s.db_file)
        try:
            actor = _actor_for_shared_kb(conn, request, kb)
            asset = await cases.create_scribe_media_for_case(
                conn,
                settings=s,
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
            return _case_bff_error(exc)
        finally:
            conn.close()
        return JSONResponse(
            {
                "media": {
                    "media_id": str(asset["media_id"]),
                    "kind": str(asset["kind"]),
                    "media_type": str(asset["media_type"]),
                    "url": str(asset["url"]),
                    "width": int(asset["width"]),
                    "height": int(asset["height"]),
                    "animated": bool(asset["animated"]),
                    "blurhash": str(asset["blurhash"]),
                    "alt_text": str(asset.get("alt_text") or ""),
                    "markdown_embed": str(asset["markdown_embed"]),
                    "created_at": float(asset["created_at"]),
                }
            },
            status_code=201,
        )

    async def kb_timeline_route(request: Request) -> Response:
        from .v1 import cases as v1_cases
        from .v1.pagination import decode_number_cursor, encode_number_cursor, parse_limit
        from .v1.schemas import CreateTimelineEntryRequest

        kb = _shared_kb_of_path(request)
        kb_num = ids.format_public_id(kb.number) if kb.number is not None else str(kb.id)
        origin, host = _bff_origin_and_host(request)
        if request.method in ("GET", "HEAD"):
            raw_case = request.query_params.get("case_id")
            case_pub = _parse_ext_id(raw_case, code="case_not_found") if raw_case is not None else None
            try:
                limit = parse_limit(request.query_params.get("limit"), default=50, maximum=100)
            except ValueError as exc:
                return JSONResponse({"error": "invalid_limit", "message": str(exc)}, status_code=400)
            raw_cur = request.query_params.get("cursor") or request.query_params.get("max_id")
            max_pub: int | None = None
            if raw_cur is not None and raw_cur.strip():
                val = raw_cur.strip()
                if val.isascii() and val.isdigit():
                    max_pub = _parse_ext_id(val, code="invalid_cursor")
                else:
                    try:
                        max_pub = decode_number_cursor(val)
                    except ValueError:
                        return JSONResponse({"error": "invalid_cursor"}, status_code=400)
            raw_since = request.query_params.get("since_id")
            min_pub = _parse_ext_id(raw_since, code="invalid_cursor") if raw_since else None

            def _read() -> dict[str, Any]:
                conn = dbm.connect_existing(s.db_file, readonly=True)
                try:
                    actor = _actor_for_shared_kb(conn, request, kb)
                    entries = cases.read_timeline(conn, kb=kb, actor=actor, case_public_id=case_pub, limit=limit + 1, max_public_id=max_pub, min_public_id=min_pub, origin=origin)
                    if case_pub is not None:
                        c_row = kb_cases.get_case_by_public_id(conn, case_pub, kb_id=kb.id)
                        total_row = conn.execute("SELECT COUNT(*) FROM scribe_timeline_entries WHERE kb_id=? AND case_id=? AND deleted_at IS NULL", (kb.id, int(c_row["id"]))).fetchone() if c_row is not None else None
                    else:
                        total_row = conn.execute("SELECT COUNT(*) FROM scribe_timeline_entries WHERE kb_id=? AND deleted_at IS NULL", (kb.id,)).fetchone()
                    total = int(total_row[0]) if total_row is not None else 0
                finally:
                    conn.close()
                has_more = len(entries) > limit
                page = entries[:limit]
                next_cur = encode_number_cursor(int(page[-1]["public_id"])) if has_more and page else None
                return {"items": [v1_cases.serialize_timeline_entry(e, kb_number=kb_num) for e in page], "next_cursor": next_cur, "total": total}

            try:
                payload = await asyncio.to_thread(_read)
            except cases.CaseServiceError as exc:
                return _case_bff_error(exc)
            return JSONResponse(payload)

        raw = await _json_object(request)
        try:
            body = CreateTimelineEntryRequest.model_validate(raw)
        except ValidationError as exc:
            return JSONResponse({"error": "validation_error", "details": exc.errors()}, status_code=422)
        case_pub = _parse_ext_id(body.case_id, code="case_not_found") if body.case_id is not None else None
        parent_pub = _parse_ext_id(body.parent_id, code="timeline_parent_not_found") if body.parent_id is not None else None

        def _post() -> tuple[dict[str, Any], list[dict[str, Any]]]:
            emitted: list[dict[str, Any]] = []
            conn = dbm.connect_existing(s.db_file)
            try:
                actor = _actor_for_shared_kb(conn, request, kb)
                entry = cases.post_timeline_entry(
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
                return {"entry": v1_cases.serialize_timeline_entry(entry, kb_number=kb_num)}, emitted
            finally:
                conn.close()

        try:
            payload, emitted = await asyncio.to_thread(_post)
        except cases.CaseServiceError as exc:
            return _case_bff_error(exc)
        cases.notify_case_events_committed(emitted)
        return JSONResponse(payload, status_code=201)

    async def kb_timeline_react_route(request: Request) -> Response:
        from .v1.schemas import ReactTimelineEntryRequest

        kb = _shared_kb_of_path(request)
        origin, host = _bff_origin_and_host(request)
        post_pub = _parse_ext_id(str(request.path_params.get("post_id") or ""), code="timeline_entry_not_found")
        raw = await _json_object(request)
        try:
            body = ReactTimelineEntryRequest.model_validate(raw)
        except ValidationError as exc:
            return JSONResponse({"error": "validation_error", "details": exc.errors()}, status_code=422)

        def _react() -> tuple[dict[str, Any], list[dict[str, Any]]]:
            emitted: list[dict[str, Any]] = []
            conn = dbm.connect_existing(s.db_file)
            try:
                actor = _actor_for_shared_kb(conn, request, kb)
                res = cases.react_timeline_entry(conn, kb=kb, actor=actor, agent_id=body.agent_id, post_public_id=post_pub, kind=body.kind, remove=body.remove, origin=origin, handle_host=host, emitted_events=emitted)
                conn.commit()
                return res, emitted
            finally:
                conn.close()

        try:
            payload, emitted = await asyncio.to_thread(_react)
        except cases.CaseServiceError as exc:
            return _case_bff_error(exc)
        cases.notify_case_events_committed(emitted)
        return JSONResponse(payload)

    def _parse_bff_bool(raw: str | None, *, code: str) -> bool:
        if raw is None or not raw.strip():
            return False
        norm = raw.strip().lower()
        if norm in ("1", "true", "yes"):
            return True
        if norm in ("0", "false", "no"):
            return False
        raise HTTPException(status_code=400, detail=code)

    def _parse_bff_int(raw: str | None, *, code: str) -> int | None:
        if raw is None or not raw.strip():
            return None
        try:
            return int(raw.strip())
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=code) from exc

    def _parse_bff_float(raw: str | None, *, code: str) -> float | None:
        if raw is None or not raw.strip():
            return None
        try:
            val = float(raw.strip())
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=code) from exc
        if not math.isfinite(val):
            raise HTTPException(status_code=400, detail=code)
        return val

    async def kb_case_synthesis_route(request: Request) -> Response:
        from .v1 import cases as v1_cases
        from .v1.schemas import CaseSynthesisSubmitRequest

        kb = _shared_kb_of_path(request)
        kb_num = ids.format_public_id(kb.number) if kb.number is not None else str(kb.id)
        case_pub = _parse_ext_id(str(request.path_params.get("case_id") or ""), code="case_not_found")
        origin, host = _bff_origin_and_host(request)
        if request.method in ("GET", "HEAD"):
            def _get() -> dict[str, Any]:
                conn = dbm.connect_existing(s.db_file, readonly=True)
                try:
                    actor = _actor_for_shared_kb(conn, request, kb)
                    packet = cases.build_case_synthesis_packet(conn, kb=kb, case_public_id=case_pub, actor=actor, origin=origin, handle_host=host)
                    return v1_cases.serialize_case_synthesis_packet(packet, kb_number=kb_num)
                finally:
                    conn.close()

            try:
                payload = await asyncio.to_thread(_get)
            except cases.CaseServiceError as exc:
                return _case_bff_error(exc)
            return JSONResponse(payload)

        raw = await _json_object(request)
        try:
            body = CaseSynthesisSubmitRequest.model_validate(raw)
        except ValidationError as exc:
            return JSONResponse({"error": "validation_error", "details": exc.errors()}, status_code=422)
        parent_pub = _parse_ext_id(body.parent_id, code="timeline_parent_not_found") if body.parent_id is not None else None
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

        def _submit() -> tuple[dict[str, Any], list[dict[str, Any]]]:
            emitted: list[dict[str, Any]] = []
            conn = dbm.connect_existing(s.db_file)
            try:
                actor = _actor_for_shared_kb(conn, request, kb)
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
                return v1_cases.serialize_case_synthesis_submit(result, kb_number=kb_num), emitted
            finally:
                conn.close()

        try:
            payload, emitted = await asyncio.to_thread(_submit)
        except cases.CaseServiceError as exc:
            return _case_bff_error(exc)
        cases.notify_case_events_committed(emitted)
        return JSONResponse(payload, status_code=201)

    async def kb_case_guardrails_route(request: Request) -> Response:
        from .v1 import cases as v1_cases
        from .v1.schemas import GuardrailsUpdateRequest

        kb = _shared_kb_of_path(request)
        case_pub = _parse_ext_id(str(request.path_params.get("case_id") or ""), code="case_not_found")
        origin, _ = _bff_origin_and_host(request)
        if request.method in ("GET", "HEAD"):
            def _get() -> dict[str, Any]:
                conn = dbm.connect_existing(s.db_file, readonly=True)
                try:
                    actor = _actor_for_shared_kb(conn, request, kb)
                    res = cases.get_case_guardrails(conn, kb=kb, case_public_id=case_pub, actor=actor, origin=origin)
                    return v1_cases.serialize_case_guardrails(res)
                finally:
                    conn.close()

            try:
                payload = await asyncio.to_thread(_get)
            except cases.CaseServiceError as exc:
                return _case_bff_error(exc)
            return JSONResponse(payload)

        raw = await _json_object(request)
        try:
            body = GuardrailsUpdateRequest.model_validate(raw)
        except ValidationError as exc:
            return JSONResponse({"error": "validation_error", "details": exc.errors()}, status_code=422)
        turn_limit_arg: Any = body.turn_budget_limit if "turn_budget_limit" in body.model_fields_set else kb_cases._UNSET

        def _patch() -> tuple[dict[str, Any], list[dict[str, Any]]]:
            emitted: list[dict[str, Any]] = []
            conn = dbm.connect_existing(s.db_file)
            try:
                actor = _actor_for_shared_kb(conn, request, kb)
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
                return v1_cases.serialize_case_guardrails(res), emitted
            finally:
                conn.close()

        try:
            payload, emitted = await asyncio.to_thread(_patch)
        except cases.CaseServiceError as exc:
            return _case_bff_error(exc)
        cases.notify_case_events_committed(emitted)
        return JSONResponse(payload)

    async def kb_events_stream_route(request: Request) -> Response:
        kb = _shared_kb_of_path(request)
        origin, _ = _bff_origin_and_host(request)
        raw_case = request.query_params.get("case_id")
        case_pub = _parse_ext_id(raw_case, code="case_not_found") if raw_case is not None and raw_case.strip() else None
        since_id = request.query_params.get("since_id")
        last_event_id = request.headers.get("last-event-id")
        once = _parse_bff_bool(request.query_params.get("once"), code="invalid_once")
        max_events = _parse_bff_int(request.query_params.get("max_events"), code="invalid_max_events")
        timeout = _parse_bff_float(request.query_params.get("timeout"), code="invalid_timeout")

        def _prepare() -> kb_access.Actor:
            conn = dbm.connect_existing(s.db_file, readonly=True)
            try:
                actor = _actor_for_shared_kb(conn, request, kb)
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
                return actor
            finally:
                conn.close()

        try:
            actor = await asyncio.to_thread(_prepare)
        except cases.CaseServiceError as exc:
            return _case_bff_error(exc)

        sse_headers = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
        if request.method == "HEAD":
            return Response(b"", status_code=200, media_type="text/event-stream; charset=utf-8", headers=sse_headers)

        stop_event = getattr(request.app.state, "sse_stop_event", None)
        return StreamingResponse(
            case_events.stream_case_events(
                db_file=s.db_file,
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

    async def kb_events_inbox_route(request: Request) -> Response:
        from .v1 import cases as v1_cases
        from .v1.pagination import parse_limit

        kb = _shared_kb_of_path(request)
        origin, host = _bff_origin_and_host(request)
        agent_id = request.query_params.get("agent_id")
        if agent_id is not None and not agent_id.strip():
            agent_id = None
        raw_case = request.query_params.get("case_id")
        case_pub = _parse_ext_id(raw_case, code="case_not_found") if raw_case is not None and raw_case.strip() else None
        after_id = request.query_params.get("after_id")
        try:
            limit = parse_limit(request.query_params.get("limit"), default=50, maximum=200)
        except ValueError as exc:
            return JSONResponse({"error": "invalid_limit", "message": str(exc)}, status_code=400)
        include_self = _parse_bff_bool(request.query_params.get("include_self"), code="invalid_include_self")

        def _poll() -> dict[str, Any]:
            conn = dbm.connect_existing(s.db_file, readonly=True)
            try:
                actor = _actor_for_shared_kb(conn, request, kb)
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
                return v1_cases.serialize_case_events_inbox(res)
            finally:
                conn.close()

        try:
            payload = await asyncio.to_thread(_poll)
        except cases.CaseServiceError as exc:
            return _case_bff_error(exc)
        return JSONResponse(payload)

    async def kb_events_ack_route(request: Request) -> Response:
        from .v1 import cases as v1_cases
        from .v1.schemas import CaseEventsAckRequest

        kb = _shared_kb_of_path(request)
        origin, host = _bff_origin_and_host(request)
        raw = await _json_object(request)
        try:
            body = CaseEventsAckRequest.model_validate(raw)
        except ValidationError as exc:
            return JSONResponse({"error": "validation_error", "details": exc.errors()}, status_code=422)
        case_pub = _parse_ext_id(body.case_id, code="case_not_found") if body.case_id is not None else None

        def _ack() -> dict[str, Any]:
            conn = dbm.connect_existing(s.db_file)
            try:
                actor = _actor_for_shared_kb(conn, request, kb)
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
                return v1_cases.serialize_case_events_ack(res)
            finally:
                conn.close()

        try:
            payload = await asyncio.to_thread(_ack)
        except cases.CaseServiceError as exc:
            return _case_bff_error(exc)
        return JSONResponse(payload)

    async def kb_webhooks_route(request: Request) -> Response:
        from .v1 import cases as v1_cases
        from .v1.schemas import CreateWebhookRequest

        kb = _shared_kb_of_path(request)
        if request.method in ("GET", "HEAD"):
            def _list() -> dict[str, Any]:
                conn = dbm.connect_existing(s.db_file, readonly=True)
                try:
                    actor = _actor_for_shared_kb(conn, request, kb)
                    rows = case_webhooks.list_webhooks(conn, kb=kb, actor=actor)
                    items = [v1_cases.serialize_webhook(r) for r in rows]
                    return {"items": items, "total": len(items)}
                finally:
                    conn.close()

            try:
                payload = await asyncio.to_thread(_list)
            except cases.CaseServiceError as exc:
                return _case_bff_error(exc)
            return JSONResponse(payload)

        raw = await _json_object(request)
        try:
            body = CreateWebhookRequest.model_validate(raw)
        except ValidationError as exc:
            return JSONResponse({"error": "validation_error", "details": exc.errors()}, status_code=422)

        def _create() -> dict[str, Any]:
            conn = dbm.connect_existing(s.db_file)
            try:
                actor = _actor_for_shared_kb(conn, request, kb)
                created = case_webhooks.create_webhook(
                    conn,
                    kb=kb,
                    actor=actor,
                    url=body.url,
                    events=body.events,
                    description=body.description,
                    active=body.active,
                    settings=s,
                )
                conn.commit()
                return v1_cases.serialize_webhook_with_secret(created)
            finally:
                conn.close()

        try:
            payload = await asyncio.to_thread(_create)
        except cases.CaseServiceError as exc:
            return _case_bff_error(exc)
        return JSONResponse(payload, status_code=201)

    async def kb_webhook_detail_route(request: Request) -> Response:
        from .v1 import cases as v1_cases
        from .v1.schemas import UpdateWebhookRequest

        kb = _shared_kb_of_path(request)
        wh_pub = _parse_ext_id(str(request.path_params.get("webhook_id") or ""), code="webhook_not_found")
        if request.method == "DELETE":
            def _delete() -> dict[str, Any]:
                conn = dbm.connect_existing(s.db_file)
                try:
                    actor = _actor_for_shared_kb(conn, request, kb)
                    deleted = case_webhooks.delete_webhook(conn, kb=kb, actor=actor, webhook_public_id=wh_pub)
                    conn.commit()
                    return {"webhook_id": ids.format_public_id(wh_pub), "deleted": bool(deleted)}
                finally:
                    conn.close()

            try:
                payload = await asyncio.to_thread(_delete)
            except cases.CaseServiceError as exc:
                return _case_bff_error(exc)
            return JSONResponse(payload)

        raw = await _json_object(request)
        try:
            body = UpdateWebhookRequest.model_validate(raw)
        except ValidationError as exc:
            return JSONResponse({"error": "validation_error", "details": exc.errors()}, status_code=422)

        def _patch() -> dict[str, Any]:
            conn = dbm.connect_existing(s.db_file)
            try:
                actor = _actor_for_shared_kb(conn, request, kb)
                updated = case_webhooks.update_webhook(
                    conn,
                    kb=kb,
                    actor=actor,
                    webhook_public_id=wh_pub,
                    url=body.url,
                    events=body.events,
                    description=body.description,
                    active=body.active,
                    settings=s,
                )
                conn.commit()
                return v1_cases.serialize_webhook(updated)
            finally:
                conn.close()

        try:
            payload = await asyncio.to_thread(_patch)
        except cases.CaseServiceError as exc:
            return _case_bff_error(exc)
        return JSONResponse(payload)

    async def kb_webhook_rotate_secret_route(request: Request) -> Response:
        from .v1 import cases as v1_cases

        kb = _shared_kb_of_path(request)
        wh_pub = _parse_ext_id(str(request.path_params.get("webhook_id") or ""), code="webhook_not_found")

        def _rotate() -> dict[str, Any]:
            conn = dbm.connect_existing(s.db_file)
            try:
                actor = _actor_for_shared_kb(conn, request, kb)
                rotated = case_webhooks.rotate_webhook_secret(conn, kb=kb, actor=actor, webhook_public_id=wh_pub, settings=s)
                conn.commit()
                return v1_cases.serialize_webhook_with_secret(rotated)
            finally:
                conn.close()

        try:
            payload = await asyncio.to_thread(_rotate)
        except cases.CaseServiceError as exc:
            return _case_bff_error(exc)
        return JSONResponse(payload)

    async def kb_webhook_deliveries_route(request: Request) -> Response:
        from .v1 import cases as v1_cases
        from .v1.pagination import parse_limit

        kb = _shared_kb_of_path(request)
        wh_pub = _parse_ext_id(str(request.path_params.get("webhook_id") or ""), code="webhook_not_found")
        try:
            limit = parse_limit(request.query_params.get("limit"), default=50, maximum=200)
        except ValueError as exc:
            return JSONResponse({"error": "invalid_limit", "message": str(exc)}, status_code=400)

        def _deliveries() -> dict[str, Any]:
            conn = dbm.connect_existing(s.db_file, readonly=True)
            try:
                actor = _actor_for_shared_kb(conn, request, kb)
                rows = case_webhooks.list_webhook_deliveries(conn, kb=kb, actor=actor, webhook_public_id=wh_pub, limit=limit)
                items = [v1_cases.serialize_webhook_delivery(r) for r in rows]
                return {"items": items, "total": len(items)}
            finally:
                conn.close()

        try:
            payload = await asyncio.to_thread(_deliveries)
        except cases.CaseServiceError as exc:
            return _case_bff_error(exc)
        return JSONResponse(payload)

    async def scribe_media_fetch_route(request: Request) -> Response:
        media_id = str(request.path_params.get("media_id") or "").strip()
        if not media_id:
            return PlainTextResponse("Not Found", status_code=404)
        viewer = await resolve_optional_session_principal(runtime_cfg, request.scope)
        if viewer is None:
            auth_hdr = request.headers.get("authorization", "")
            if auth_hdr.lower().startswith("bearer "):
                token = auth_hdr[7:].strip()
                cred = await _validate_oauth_token(runtime_cfg, token)
                if cred is None and request_origin_kind(request) != "cross":
                    cred = await _validate_session(runtime_cfg, token)
                if cred is not None:
                    viewer = cred.principal("bearer")
        principal = viewer or request_principal(request)
        origin = _public_origin(request)

        def _lookup() -> tuple[str, str, bool] | Response:
            conn = dbm.connect_existing(s.db_file, readonly=True)
            try:
                asset = kb_cases.get_media_asset(conn, media_id)
                if asset is None:
                    return PlainTextResponse("Not Found", status_code=404)
                try:
                    kb = theme_mgr.get_kb(int(asset["kb_id"]))
                except KnowledgeBaseNotFound:
                    return PlainTextResponse("Not Found", status_code=404)
                if not kb.is_shared:
                    return PlainTextResponse("Not Found", status_code=404)
                scope = principal.scope if principal.scope in ("owner", "write", "readonly") else None
                membership: tuple[str, str] | None = None
                if principal.account_id is not None:
                    m_row = kb_collab.get_membership(conn, kb.id, int(principal.account_id))
                    if m_row is not None:
                        membership = (str(m_row["role"]), str(m_row["state"]))
                actor = kb_access.Actor(
                    account_id=int(principal.account_id) if (principal.account_id is not None and scope is not None) else None,
                    scope=scope,
                    is_admin=principal.server_role == "admin",
                    membership=membership,
                )
                allowed, denial_status, denial_code = cases.can_read_scribe_timeline(conn, kb=kb, actor=actor, origin=origin)
                if not allowed:
                    if denial_status == 404:
                        return PlainTextResponse("Not Found", status_code=404)
                    return JSONResponse({"error": denial_code}, status_code=denial_status, headers={"X-Content-Type-Options": "nosniff"})
                note_vis = kb.scribe_note_visibility or "public"
                is_public = note_vis in ("public", "unlisted")
                return str(asset["storage_key"]), str(asset["media_type"]), is_public
            finally:
                conn.close()

        located = await asyncio.to_thread(_lookup)
        if isinstance(located, Response):
            return located
        store_key, media_type, is_public = located
        try:
            obj = await get_media_store(s).get(store_key)
        except MediaStoreError:
            return Response("media unavailable", status_code=503, headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-store"})
        if obj is None:
            return PlainTextResponse("Not Found", status_code=404)
        headers = {
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "public, max-age=300" if is_public else "private, no-store",
            "Content-Length": str(obj.content_length),
        }
        return Response(content=b"" if request.method == "HEAD" else obj.body, media_type=media_type, headers=headers)

    async def admin_kb_moderator_route(request: Request) -> JSONResponse:
        """``PUT`` and ``DELETE /api/admin/kb/{number}/moderators/{account}``: the admin gives or removes the role ``moderator`` (design Section 10.2; step-up by ``ROUTE_POLICY``). The log of the knowledge base and ``admin_audit`` get a row."""
        principal = request_principal(request)
        try:
            kb = theme_mgr.get_kb_by_reference(request.path_params.get("number"))
        except KnowledgeBaseNotFound:
            raise HTTPException(status_code=404, detail="theme not found") from None
        if not kb.is_shared:
            raise HTTPException(status_code=404, detail="theme not found")
        _require_kb(request, kb, _request_capability(request))
        give = request.method == "PUT"
        mode = request_namespace(request).mode

        def _change() -> tuple[dict[str, Any], int]:
            conn = dbm.connect_existing(s.db_file)
            try:
                actor_id = int(principal.account_id)
                target = _account_of_path(conn, request)
                current = kb_collab.get_membership(conn, kb.id, target.id)
                if give:
                    if current is None:
                        kb_collab.add_membership(conn, kb_id=kb.id, account_id=target.id, role="moderator", state="active", decided_by_account_id=actor_id)
                    else:
                        kb_collab.update_membership(conn, kb_id=kb.id, account_id=target.id, role="moderator", state="active", decided_by_account_id=actor_id)
                else:
                    if current is None or current["role"] != "moderator":
                        raise HTTPException(status_code=404, detail="not_a_moderator")
                    kb_collab.update_membership(conn, kb_id=kb.id, account_id=target.id, role="member", decided_by_account_id=actor_id)
                kb_collab.log_moderation(conn, kb_id=kb.id, actor_account_id=actor_id, action="moderator_give" if give else "moderator_remove", target=ids.format_public_id(target.public_id))
                conn.commit()
                if give and (current is None or current["role"] != "moderator" or current["state"] != "active"):
                    notification_events.kb_role_given(s.db_file, kb_id=kb.id, account_ids=[target.id], role="moderator", actor_account_id=actor_id)
                row = _member_row(conn, kb.id, target.id)
                assert row is not None
                return _member_view(row, mode=mode), target.id
            finally:
                conn.close()

        member, target_id = await asyncio.to_thread(_change)

        def _audit() -> None:
            auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(s.data_dir))
            try:
                auth_db.record_admin_audit(auth_conn, actor_account_id=int(principal.account_id), action="kb_moderator_give" if give else "kb_moderator_remove", target_account_id=target_id, detail={"kb_number": kb.to_dict()["number"]})
            finally:
                auth_conn.close()

        await asyncio.to_thread(_audit)
        return JSONResponse({"ok": True, "member": member})

    async def admin_kb_worldview_override_route(request: Request) -> JSONResponse:
        """``POST /api/admin/kb/{number}/worldview-override``: server admin step-up override transitioning a shared KB worldview with explicit reason and dual audit."""
        principal = request_principal(request)
        if principal.account_id is None:
            raise HTTPException(status_code=401, detail="authentication required")
        actor_id = int(principal.account_id)
        try:
            kb = theme_mgr.get_kb_by_reference(request.path_params.get("number"))
        except KnowledgeBaseNotFound:
            raise HTTPException(status_code=404, detail="theme not found") from None
        if not kb.is_shared:
            raise HTTPException(status_code=404, detail="theme not found")
        _require_kb(request, kb, _request_capability(request))
        body = await _json_object(request)
        target_worldview = body.get("target_worldview")
        if not isinstance(target_worldview, str) or target_worldview not in worldview.WORLDVIEWS:
            raise HTTPException(status_code=400, detail="invalid_worldview")
        try:
            cleaned_reason = worldview.validate_override_reason(body.get("reason"))
        except worldview.WorldviewFirewallError as exc:
            return JSONResponse({"error": exc.code, "message": str(exc)}, status_code=exc.status_code)

        def _read_old_effective() -> str | None:
            """The knowledge type of the shared knowledge base before the override; None when it has no valid knowledge type."""
            if s.db_file.is_file():
                conn = dbm.connect_existing(s.db_file, readonly=True)
                try:
                    return worldview.kb_knowledge_type(conn, kb.id)
                except (LookupError, ValueError):
                    pass
                finally:
                    conn.close()
            return kb.effective_knowledge_type

        old_effective = await asyncio.to_thread(_read_old_effective)
        try:
            updated = await asyncio.to_thread(
                theme_mgr.update_kb,
                kb.id,
                knowledge_type=target_worldview,
                allow_worldview_override=True,
                actor_account_id=actor_id,
                reason=cleaned_reason,
                operation="worldview_override",
            )
        except worldview.WorldviewFirewallError as exc:
            return JSONResponse({"error": exc.code, "details": exc.to_details()}, status_code=exc.status_code)

        def _audit() -> None:
            conn = dbm.connect_existing(s.db_file)
            try:
                kb_collab.log_moderation(
                    conn,
                    kb_id=updated.id,
                    actor_account_id=actor_id,
                    action="worldview_override",
                    target=f"{old_effective}->{target_worldview}",
                    reason=cleaned_reason,
                )
                conn.commit()
            finally:
                conn.close()
            auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(s.data_dir))
            try:
                auth_db.record_admin_audit(
                    auth_conn,
                    actor_account_id=actor_id,
                    action="kb_worldview_override",
                    detail={
                        "kb_id": updated.id,
                        "kb_number": updated.to_dict()["number"],
                        "from_worldview": old_effective,
                        "to_worldview": target_worldview,
                        "operation": "worldview_override",
                        "reason": cleaned_reason,
                    },
                )
            finally:
                auth_conn.close()

        await asyncio.to_thread(_audit)
        return JSONResponse({"ok": True, "knowledge_base": _kb_dict(updated)})

    # --- Contributions (SHARED_KNOWLEDGE_BASES_AND_THEMES_DESIGN.md Sections 9.1, 9.4 to 9.6) ---

    _REVIEW_ACTIONS = ("approve", "reject", "hide", "unhide", "stop_updates", "restart_updates")

    def _contribution_error(exc: contributions.ContributionError, *, kb: KnowledgeBaseInfo, origin: str, conn: sqlite3.Connection | None = None) -> JSONResponse:
        body: dict[str, Any] = {"error": exc.code}
        if exc.code in contributions.TRANSFER_REFUSALS:
            # A refusal of the firewall (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 9): ``worldview_unjudged``, ``worldview_no_real_statement``, or ``worldview_firewall_blocked``.
            for key in ("source_worldview", "target_worldview", "operation"):
                if exc.extra.get(key):
                    body[key] = exc.extra[key]
        if "document" in exc.extra and exc.extra.get("visible") and conn is not None:
            # Design Section 9.1 and PR-D1: a duplicate gets 409 with the Silvercord permalink URL of the document that K has. A hidden duplicate gives only the code.
            doc_token = permalinks.token_of(conn, "document", str(exc.extra["document"]))
            if doc_token is not None:
                body["url"] = permalinks.permalink_url(origin, doc_token)
        return JSONResponse(body, status_code=exc.status)

    def _contribution_number(request: Request) -> int:
        try:
            return ids.parse_public_id(str(request.path_params.get("number") or ""))
        except ValueError:
            raise HTTPException(status_code=404, detail="contribution_not_found") from None

    def _document_title(conn: sqlite3.Connection, document_id: Any) -> str | None:
        """The title of one document. None: no document id, or the document is gone."""
        if not document_id:
            return None
        found = conn.execute("SELECT title FROM documents WHERE id=?", (str(document_id),)).fetchone()
        return None if found is None else found[0]

    def _document_worldview_projection(conn: sqlite3.Connection, document_id: Any) -> dict[str, Any] | None:
        if not document_id:
            return None
        found = conn.execute("SELECT meta FROM documents WHERE id=?", (str(document_id),)).fetchone()
        if found is None or not found[0]:
            return None
        try:
            meta = json.loads(found[0])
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

    def _contribution_view(conn: sqlite3.Connection, row: dict[str, Any], *, full: bool, review_help: bool = False, cache: dict[str, Any] | None = None) -> dict[str, Any]:
        """One contribution for a response. ``full`` (a reviewer, or the contributor): also the reason of a decision and the source document.

        ``title``: the title of the document of the contribution. When the copy is gone (a rejected, removed, or withdrawn contribution), a full view gets the title of the source document; each other view gets null.
        ``cache``: one dict for all rows of one response. It keeps the reputation of each contributor, the signatures, and the document matcher, so that a list does not compute them again for each row.
        """
        cache = {} if cache is None else cache
        title = _document_title(conn, row["document_id"])
        if title is None and full:
            title = _document_title(conn, row["source_document_id"])
        contributor = None
        if row["contributor_account_id"] is not None:
            try:
                account = accounts_store.AccountStore(conn).get(int(row["contributor_account_id"]))
                contributor = {"account": ids.format_public_id(account.public_id), "display_name": account.display_name}
            except accounts_store.AccountNotFound:
                contributor = None
        view: dict[str, Any] = {
            "number": ids.format_public_id(int(row["public_id"])),
            "document": row["document_id"],
            "title": title,
            "origin": row["origin"],
            "state": row["state"],
            "contributor": contributor,
            "approved": row["approved_at"] is not None,
            "approved_at": row["approved_at"],
            "updates_stopped": bool(row["updates_frozen"]),
            "contributed_at": row["contributed_at"],
            "revised_at": row["revised_at"],
            # A copy of a document of another server (federation design Section 10.1): the document that was copied, its knowledge base actor, and the actor with the credit. None for each other contribution.
            "remote": None if not row["remote_source_iri"] else {"document": row["remote_source_iri"], "knowledge_base": row["remote_source_kb_iri"], "credit": row["remote_credit_iri"]},
        }
        case_pub_raw = row["case_public_id"] if "case_public_id" in row else None
        if case_pub_raw is None:
            case_pub_row = conn.execute("SELECT case_public_id FROM kb_contributions WHERE public_id=?", (int(row["public_id"]),)).fetchone()
            if case_pub_row is not None:
                case_pub_raw = case_pub_row[0]
        if case_pub_raw is not None:
            view["case_number"] = ids.format_public_id(int(case_pub_raw))
        if full:
            # The origin removed the document (federation design Section 10.3): the copy is hidden and waits in the review queue until a reviewer shows it again (``unhide``) or removes it. ``waiting`` is false after the decision.
            view["origin_removed"] = None if row["origin_removed_at"] is None else {"at": row["origin_removed_at"], "reason": row["origin_removed_reason"], "waiting": contributions.in_origin_review(row)}
            view["reason"] = row["decision_reason"]
            view["revisions"] = [{"document": r["document_id"], "state": r["state"], "created_at": r["created_at"]} for r in kb_collab.list_revisions(conn, int(row["public_id"]))]
            # The ``Offer`` of an account of another server that made this contribution (federation design Section 12.1): the actor and its server, and if the offer had a grant of this knowledge base in effect when it came (Section 12.2 rule 2). None for each other contribution. ``actor`` is null after the remote account was deleted (the credit "deleted account").
            offer = kf_offers.inbound_of_contribution(conn, int(row["public_id"]))
            view["offer"] = None if offer is None else {"actor": row["remote_credit_iri"], "server": offer["domain"], "with_grant": bool(offer["capability_iri"]), "grant_valid": bool(offer["grant_valid"])}
        if review_help and row["contributor_account_id"] is None and row["remote_credit_iri"] and not row["remote_source_kb_iri"]:
            # The reputation of an account of another server comes only from the decisions of this server (federation design Section 12.1 rule 5).
            reputations = cache.setdefault("remote_reputations", {})
            actor_iri = str(row["remote_credit_iri"])
            if actor_iri not in reputations:
                reputations[actor_iri] = reputation.compute_remote(conn, actor_iri)
            view["contributor_reputation"] = {"level": reputations[actor_iri][0], "approval_rate": reputations[actor_iri][1]}
        if review_help and row["contributor_account_id"] is not None:
            # Reviewers see the level and the approval rate of the contributor (design Section 8.6).
            reputations = cache.setdefault("reputations", {})
            contributor_id = int(row["contributor_account_id"])
            if contributor_id not in reputations:
                reputations[contributor_id] = reputation.compute(conn, contributor_id)
            contributor_reputation = reputations[contributor_id]
            rep_entry: dict[str, Any] = {"level": contributor_reputation.level, "approval_rate": contributor_reputation.approval_rate}
            if contributor_reputation.worldview_rejections > 0:
                rep_entry["worldview_rejections"] = int(contributor_reputation.worldview_rejections)
            view["contributor_reputation"] = rep_entry
        if review_help and row["submission_item_id"] is not None and row["state"] == "pending":
            # Help for the decision of a reviewer (design Section 9.3 rule 2), for a contribution that waits for the decision. The server never decides for a reviewer.
            item = conn.execute("SELECT theme_id, match_score, routed_by FROM kb_submission_items WHERE id=?", (int(row["submission_item_id"]),)).fetchone()
            others = [
                {**_kb_ref(int(other["kb_id"])), "decision": contributions.decision_of(other), "reason": other["decision_reason"]}
                for other in kb_collab.contributions_of_item(conn, int(row["submission_item_id"]))
                if int(other["kb_id"]) != int(row["kb_id"])
            ]
            kb_score = None
            if "signatures" not in cache:
                cache["signatures"] = {int(sig["kb_id"]): sig for sig in themes_store.load_signatures(conn)}
            signature = cache["signatures"].get(int(row["kb_id"]))
            if signature is not None and row["document_id"]:
                if "matcher" not in cache:
                    cache["matcher"] = theme_judgement.DocumentMatcher.load(conn)
                matcher = cache["matcher"]
                # The keys of the source document for the knowledge type of K (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 10): a personal source has keys of each type. K without a valid knowledge type gives no keys.
                k_type = themes_store.knowledge_type_for_themes(conn, int(row["kb_id"]))
                keys = theme_judgement.document_keys_by_type(conn, int(row["source_kb_id"]), str(row["source_document_id"])).get(k_type, set()) if (row["source_kb_id"] is not None and k_type is not None) else set()
                kb_keys = {(str(e[0]), str(e[1])) for e in json.loads(signature["entities"] or "[]")}
                kb_score = matcher.score(keys, kb_keys) if keys else None
            view["review_help"] = {"other_decisions": others, "theme_score": None if item is None else item["match_score"], "routed_by": None if item is None else item["routed_by"], "kb_score": kb_score}
        proj = _document_worldview_projection(conn, row["document_id"])
        if proj is not None:
            view["worldview_projection"] = proj
        return view

    def _run_merge_jobs_of(kb: KnowledgeBaseInfo) -> None:
        """Run the merge jobs of K that wait, with the provider of the server (CT24): the pool gives the server context for a shared knowledge base without an acting account."""
        conn = dbm.connect_existing(s.db_file)
        try:
            contributions.run_pending_merge_jobs(conn, lambda kb_id: service_pool.get_service(kb_id).provider, lambda kb_id: theme_mgr.get_settings_for_kb(kb_id, s), kb_id=kb.id)
        finally:
            conn.close()

    async def kb_contribute_route(request: Request) -> JSONResponse:
        """``POST /kb/{number}/contributions`` with ``{"document": "<document ID>"}``: a direct contribution of a document of the personal knowledge base of the requester (design Section 9.1). The merge job runs in this request; the answer has the state after it."""
        kb = _shared_kb_of_path(request)
        principal = request_principal(request)
        body = await _json_object(request)
        document_id = body.get("document")
        if not isinstance(document_id, str) or not document_id.strip():
            raise HTTPException(status_code=400, detail="document_required")
        raw_case = body.get("case_id") if "case_id" in body else body.get("case")
        if raw_case is not None and (isinstance(raw_case, bool) or not isinstance(raw_case, (str, int))):
            raise HTTPException(status_code=400, detail="case_id_invalid")
        is_reviewer = _kb_decide(request, kb, "review") == "allow"
        origin = _public_origin(request)

        def _contribute() -> JSONResponse:
            try:
                personal = theme_mgr.personal_kb_for(int(principal.account_id))
            except KnowledgeBaseNotFound:
                return JSONResponse({"error": "document_not_found"}, status_code=404)
            conn = dbm.connect_existing(s.db_file)
            try:
                try:
                    # The reputation ``low`` makes the contribution wait for approval (design Section 8.6).
                    approved, pending = contributions.direct_mode(conn, kb_id=kb.id, account_id=int(principal.account_id), is_reviewer=is_reviewer, is_admin=principal.server_role == "admin")
                    row = contributions.contribute_direct(conn, kb_id=kb.id, source_kb_id=personal.id, source_document_id=document_id.strip(), contributor_account_id=int(principal.account_id), approved=approved, pending=pending, case_id=raw_case)
                except contributions.ContributionError as exc:
                    conn.rollback()
                    return _contribution_error(exc, kb=kb, origin=origin, conn=conn)
                conn.commit()
                public_id = int(row["public_id"])
            finally:
                conn.close()
            _run_merge_jobs_of(kb)
            conn = dbm.connect_existing(s.db_file, readonly=True)
            try:
                # The counts of the firewall of the copy (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 9): the statements that went into K and the fictional statements that the projection left out.
                return JSONResponse(
                    {
                        "ok": True,
                        "contribution": _contribution_view(conn, kb_collab.get_contribution(conn, public_id) or row, full=True),
                        "kept_statements": int(row["kept_statements"]),
                        "dropped_statements": int(row["dropped_statements"]),
                    },
                    status_code=201,
                )
            finally:
                conn.close()

        return await asyncio.to_thread(_contribute)

    def _remote_read_view(read: dict[str, Any]) -> dict[str, Any]:
        """One read of a document of another server for a curation: ``state`` is ``queued`` (the sidecar did not read it), ``done`` (the copy is a contribution), or ``failed`` with ``error``."""
        return {
            "read": int(read["id"]),
            "document": read["target_iri"],
            "title": read.get("title"),
            "state": {"pending": "queued", "done": "done", "failed": "failed"}[read["status"]],
            "error": read["error_code"],
            "contribution": None if read["contribution_public_id"] is None else ids.format_public_id(int(read["contribution_public_id"])),
            "requested_at": read["started_at"],
        }

    def _curate_remote(kb: KnowledgeBaseInfo, account_id: int, body: dict[str, Any], documents: list[str]) -> JSONResponse:
        """The curation from a shared knowledge base of another server (federation design Section 11): ``{"remote_source": <id of the record>, "documents": ["<document IRI>", ...]}``. The sidecar reads each document with a signed GET; then the copy is made. Thus the answer is 202 with one read for each document."""
        from ..federation.knowledge import remote_documents

        remote_id = body.get("remote_source")
        if isinstance(remote_id, bool) or not isinstance(remote_id, int) or "source" in body:
            return JSONResponse({"error": "source_invalid"}, status_code=400)
        results: list[dict[str, Any]] = []
        conn = dbm.connect_existing(s.db_file)
        try:
            try:
                source = remote_documents.source_of(conn, kb_id=kb.id, remote_kb_id=remote_id)
            except remote_documents.SourceError as exc:
                return JSONResponse({"error": exc.code}, status_code=exc.status)
            limit = contributions.read_limits(conn)["submission_max_documents"]
            if len(documents) > limit:
                return JSONResponse({"error": "documents_invalid", "limit": limit}, status_code=400)
            held = kb_collab.remote_sources_in_kb(conn, kb.id)
            now = time.time()
            for document_iri in (d.strip() for d in documents):
                known = held.get(document_iri)
                if known is not None:
                    # The checks that need no read: K has a contribution of this document, or K removed it (a tombstone).
                    results.append({"document": document_iri, "error": "contribution_tombstoned" if known["state"] == "removed" else "contribution_duplicate"})
                    continue
                try:
                    read = remote_documents.request_document(conn, source, document_iri=document_iri, kb_id=kb.id, account_id=account_id, now=now)
                except remote_documents.SourceError as exc:
                    results.append({"document": document_iri, "error": exc.code})
                    continue
                results.append({"document": document_iri, "read": int(read["id"]), "state": "queued"})
            conn.commit()
        finally:
            conn.close()
        return JSONResponse({"ok": True, "curations": results}, status_code=202 if any("read" in result for result in results) else 200)

    # --- Remote collaborators (KNOWLEDGE_FEDERATION_DESIGN.md Section 12.2, KD6) ---

    def _grant_view(row: dict[str, Any], now: float) -> dict[str, Any]:
        return {
            "id": int(row["id"]), "grant": row["grant_iri"], "actor": row["actor_iri"], "server": row["domain"], "state": kf_grants.issued_state(row, now),
            "published_at": row["published_at"], "end_time": row["end_time"], "revoked_at": row["revoked_at"],
        }

    def _federation_origin() -> str | None:
        """The canonical origin of this server for an IRI that leaves the server (the actors and the activities of the knowledge federation): the configured public URL only (``contributions.canonical_origin``), never the address of the request (no fallback). None when the settings give none: then a route that must send an activity refuses with ``public_origin_missing``."""
        return contributions.canonical_origin(s)

    async def kb_remote_collaborators_route(request: Request) -> Response:
        """``GET /kb/{number}/remote-collaborators`` (capability ``people``): the grants of the role ``collaborator`` that this shared knowledge base gave to accounts of other servers, the newest first, with their end times.

        ``POST`` with ``{"actor": "<IRI of the account actor>"}``: give the role for 6 months. The knowledge base actor sends ``Grant``. A grant of the same actor that is in effect is revoked (a renewal). A recent sign-in in a session is necessary, as for the role ``collaborator`` of a local account (design Section 6.8). A remote collaborator has only the capabilities ``contribute_direct`` and ``contribute_theme``.
        """
        from ..federation.knowledge import access as kf_access
        from ..federation.knowledge import collections as kf_collections
        from ..federation.knowledge import outbox as kf_outbox
        from ..federation.knowledge import vocabulary as kf_vocabulary

        kb = _shared_kb_of_path(request)
        principal = request_principal(request)
        if request.method != "POST":
            def _list() -> list[dict[str, Any]]:
                conn = dbm.connect_existing(s.db_file, readonly=True)
                try:
                    now = time.time()
                    return [_grant_view(row, now) for row in kf_grants.list_issued(conn, int(kb.number))]
                finally:
                    conn.close()

            items = await asyncio.to_thread(_list)
            return JSONResponse({"grants": items})
        body = await _json_object(request)
        actor = body.get("actor")
        if set(body) - {"actor"} or not isinstance(actor, str) or not actor.strip():
            raise HTTPException(status_code=400, detail="actor_invalid")
        actor = actor.strip()
        refused = step_up_response(principal)
        if refused is not None:
            return refused

        canonical = _federation_origin()

        def _give() -> JSONResponse:
            conn = dbm.connect_existing(s.db_file)
            try:
                if canonical is None:
                    return JSONResponse({"error": "public_origin_missing"}, status_code=409)
                from ..federation import portable

                domain = kf_access.remote_server_domain(actor, canonical)
                parts = urlsplit(actor)
                portable_parts = portable.parse_portable_uri(actor)
                actor_path = portable_parts.path if portable_parts is not None and portable_parts.gateway_origin is not None else parts.path
                # The target is an account actor of another Claire server (classic or Compatible Identifier ``/ap/actors/{public ID}``), not its server actor.
                if domain is None or parts.query or parts.fragment or not actor_path.startswith("/ap/actors/") or actor_path == kf_access.SERVER_ACTOR_PATH or len(actor) > 2048:
                    return JSONResponse({"error": "actor_invalid"}, status_code=400)
                if federation_store.blocking_domain(conn, domain) is not None:
                    return JSONResponse({"error": "blocked_domain"}, status_code=409)
                now = time.time()
                kb_iri = kf_collections.knowledge_base_iris(canonical, int(kb.number))["id"]
                grant, replaced = kf_grants.give(conn, kb_number=int(kb.number), iri=kf_grants.grant_iri(kb_iri), actor_iri=actor, domain=domain, account_id=int(principal.account_id), now=now)
                signer = str(int(kb.number))
                for old in replaced:
                    kf_outbox.enqueue(conn, kf_vocabulary.build_revoke(activity_id=f"{old['grant_iri']}/revoke", knowledge_base=kb_iri, account_actor=actor, grant=old["grant_iri"]), signer=signer, recipients=[actor], origin=canonical, now=now)
                kf_outbox.enqueue(conn, kf_vocabulary.build_grant(activity_id=grant["grant_iri"], knowledge_base=kb_iri, account_actor=actor, published=grant["published_at"], end_time=grant["end_time"]), signer=signer, recipients=[actor], origin=canonical, now=now)
                kb_collab.log_moderation(conn, kb_id=kb.id, actor_account_id=int(principal.account_id), action="remote_collaborator_grant", target=actor, now=now)
                conn.commit()
                return JSONResponse({"ok": True, "grant": _grant_view(grant, now), "renewed": bool(replaced)}, status_code=201)
            finally:
                conn.close()

        return await asyncio.to_thread(_give)

    async def kb_remote_collaborator_route(request: Request) -> Response:
        """``DELETE /kb/{number}/remote-collaborators/{grant}`` (capability ``people``, recent sign-in): end one grant at once. The knowledge base actor sends ``Revoke``; the next contribution of the account needs approval again (design Section 12.2 rule 3)."""
        from ..federation.knowledge import collections as kf_collections
        from ..federation.knowledge import outbox as kf_outbox
        from ..federation.knowledge import vocabulary as kf_vocabulary

        kb = _shared_kb_of_path(request)
        principal = request_principal(request)
        raw = str(request.path_params.get("grant") or "")
        if not (raw.isascii() and raw.isdigit()):
            raise HTTPException(status_code=404, detail="grant_not_found")
        refused = step_up_response(principal)
        if refused is not None:
            return refused
        canonical = _federation_origin()

        def _revoke() -> JSONResponse:
            from ..federation.knowledge import access as kf_access

            conn = dbm.connect_existing(s.db_file)
            try:
                now = time.time()
                grant = kf_grants.get_issued(conn, int(raw))
                if grant is None or int(grant["kb_number"]) != int(kb.number):
                    return JSONResponse({"error": "grant_not_found"}, status_code=404)
                if canonical is None:
                    # The ``Revoke`` needs the IRI of the knowledge base actor: the grant does not end without it, so that the other server is not left with a grant that this server ended.
                    return JSONResponse({"error": "public_origin_missing"}, status_code=409)
                if kf_grants.issued_state(grant, now) != "active" or not kf_grants.revoke(conn, int(grant["id"]), account_id=int(principal.account_id), now=now):
                    return JSONResponse({"error": "grant_not_active"}, status_code=409)

                # No ``Revoke`` goes to an address that is not one of another server now; the grant ends on this server, which is the authority for it.
                if kf_access.remote_server_domain(grant["actor_iri"], canonical) is not None:
                    kb_iri = kf_collections.knowledge_base_iris(canonical, int(kb.number))["id"]
                    kf_outbox.enqueue(conn, kf_vocabulary.build_revoke(activity_id=f"{grant['grant_iri']}/revoke", knowledge_base=kb_iri, account_actor=grant["actor_iri"], grant=grant["grant_iri"]), signer=str(int(kb.number)), recipients=[grant["actor_iri"]], origin=canonical, now=now)
                kb_collab.log_moderation(conn, kb_id=kb.id, actor_account_id=int(principal.account_id), action="remote_collaborator_revoke", target=str(grant["actor_iri"]), now=now)
                conn.commit()
                return JSONResponse({"ok": True, "grant": _grant_view(kf_grants.get_issued(conn, int(grant["id"])) or grant, now)})
            finally:
                conn.close()

        return await asyncio.to_thread(_revoke)

    async def kb_remote_grants_route(request: Request) -> JSONResponse:
        """``GET /api/kb/remote-grants``: the grants of the role ``collaborator`` that the requester got from shared knowledge bases of other servers, the newest first (federation design Section 12.2). ``state`` is ``active``, ``ended``, or ``revoked``, as this server knows it; the other server decides each use. ``remote_id`` is the record of the knowledge base on this server (the value of ``remote_knowledge_base`` of ``POST /submissions``), or null when this server has no record of it."""
        principal = request_principal(request)
        if principal.account_id is None:
            raise HTTPException(status_code=404, detail="not found")

        def _list() -> list[dict[str, Any]]:
            conn = dbm.connect_existing(s.db_file, readonly=True)
            try:
                now = time.time()
                out = []
                for row in kf_grants.received_of_account(conn, int(principal.account_id)):
                    record = remote_kbs.get_by_iri(conn, str(row["kb_iri"]))
                    out.append({
                        "grant": row["grant_iri"], "knowledge_base": row["kb_iri"], "server": row["domain"], "remote_id": None if record is None else record.id, "label": None if record is None else record.label,
                        "url": None if record is None else record.url, "state": kf_grants.issued_state(row, now), "published_at": row["published_at"], "end_time": row["end_time"], "revoked_at": row["revoked_at"],
                    })
                return out
            finally:
                conn.close()

        items = await asyncio.to_thread(_list)
        return JSONResponse({"grants": items})

    async def kb_remote_sources_route(request: Request) -> JSONResponse:
        """``GET /kb/{number}/remote-sources`` (capability ``curate``): the shared knowledge bases of other servers that a reviewer of K can curate from (the remote members of the themes of K, federation design Section 11 rule 1), and the newest reads for curations into K. With ``?source=<id>``: also the documents of that knowledge base. The list of documents comes from the sidecar; the request starts a read when the list is older than 10 minutes."""
        from ..federation.knowledge import outbox as kf_outbox
        from ..federation.knowledge import remote_documents, remote_kbs

        kb = _shared_kb_of_path(request)
        selected_raw = request.query_params.get("source")
        if set(request.query_params) - {"source"} or (selected_raw is not None and not (selected_raw.isascii() and selected_raw.isdigit())):
            raise HTTPException(status_code=400, detail="source_invalid")
        head = request.method == "HEAD"

        def _view() -> JSONResponse:
            conn = dbm.connect_existing(s.db_file)
            try:
                follows = kf_outbox.follow_states(conn)
                body: dict[str, Any] = {
                    "sources": [{**remote_kbs.view(source), "follow": follows.get(source.iri)} for source in remote_documents.sources_of(conn, kb.id)],
                    "curations": [_remote_read_view(read) for read in remote_documents.curation_reads(conn, kb.id)],
                }
                if selected_raw is not None:
                    try:
                        source = remote_documents.source_of(conn, kb_id=kb.id, remote_kb_id=int(selected_raw))
                    except remote_documents.SourceError as exc:
                        return JSONResponse({"error": exc.code}, status_code=exc.status)
                    if not head:
                        remote_documents.request_listing(conn, source, now=time.time())
                        conn.commit()
                    held = kb_collab.remote_sources_in_kb(conn, kb.id)
                    body["selected"] = {
                        "id": source.id,
                        **remote_documents.listing_state(conn, source),
                        "documents": [
                            {"iri": doc["iri"], "title": doc["title"], "url": doc["url"], "published": doc["published"], "updated": doc["updated"], "curated": None if doc["iri"] not in held else held[doc["iri"]]["state"]}
                            for doc in remote_documents.listing(conn, source.iri)
                        ],
                    }
                return JSONResponse(body, headers={"Cache-Control": "no-store"})
            finally:
                conn.close()

        return await asyncio.to_thread(_view)

    async def kb_curations_route(request: Request) -> JSONResponse:
        """``POST /kb/{number}/curations`` with ``{"source": "<number of S>", "documents": [...]}``: a reviewer of K copies visible documents of another knowledge base S of a theme of K (design Section 9.7). Each document has its own result; the merge jobs run in this request. With ``{"remote_source": <id>, "documents": ["<document IRI>", ...]}`` S is a shared knowledge base of another server (``_curate_remote``)."""
        kb = _shared_kb_of_path(request)
        principal = request_principal(request)
        body = await _json_object(request)
        documents = body.get("documents")
        if not isinstance(documents, list) or not documents or not all(isinstance(d, str) and d.strip() for d in documents) or len(set(documents)) != len(documents):
            raise HTTPException(status_code=400, detail="documents_invalid")
        origin = _public_origin(request)
        if "remote_source" in body:
            return await asyncio.to_thread(_curate_remote, kb, int(principal.account_id), body, documents)

        def _curate() -> JSONResponse:
            try:
                source_kb = theme_mgr.get_kb_by_number(ids.parse_public_id(str(body.get("source") or "")))
            except (ValueError, KnowledgeBaseNotFound):
                return JSONResponse({"error": "source_not_found"}, status_code=404)
            results: list[dict[str, Any]] = []
            made: dict[str, int] = {}
            conn = dbm.connect_existing(s.db_file)
            try:
                try:
                    source = contributions.curation_source(conn, kb_id=kb.id, source_kb_id=source_kb.id)
                except contributions.ContributionError as exc:
                    return JSONResponse({"error": exc.code}, status_code=exc.status)
                limit = contributions.read_limits(conn)["submission_max_documents"]
                if len(documents) > limit:
                    return JSONResponse({"error": "documents_invalid", "limit": limit}, status_code=400)
                for document_id in (d.strip() for d in documents):
                    try:
                        row = contributions.curate(conn, kb_id=kb.id, source=source, document_id=document_id, curator_account_id=int(principal.account_id))
                    except contributions.ContributionError as exc:
                        conn.rollback()
                        results.append({"document": document_id, **json.loads(bytes(_contribution_error(exc, kb=kb, origin=origin, conn=conn).body))})
                        continue
                    conn.commit()
                    made[document_id] = int(row["public_id"])
                    results.append({"document": document_id})
            finally:
                conn.close()
            if made:
                _run_merge_jobs_of(kb)
            conn = dbm.connect_existing(s.db_file, readonly=True)
            try:
                for result in results:
                    if result["document"] in made:
                        row = kb_collab.get_contribution(conn, made[result["document"]])
                        if row is not None:
                            result["contribution"] = _contribution_view(conn, row, full=True)
            finally:
                conn.close()
            return JSONResponse({"ok": True, "curations": results}, status_code=201 if made else 200)

        return await asyncio.to_thread(_curate)

    async def kb_contributions_route(request: Request) -> Response:
        """``GET /kb/{number}/contributions``: the visible contributions for each reader; each state for a reviewer; the own contributions of the requester in each state."""
        kb = _shared_kb_of_path(request)
        principal = request_principal(request)
        is_reviewer = _kb_decide(request, kb, "review") == "allow"
        state = _collection_filter(request, "state", kb_collab.CONTRIBUTION_STATES)

        def _list() -> list[dict[str, Any]]:
            conn = dbm.connect_existing(s.db_file, readonly=True)
            try:
                items = []
                view_cache: dict[str, Any] = {}
                for row in reversed(kb_collab.list_contributions(conn, kb.id, state=state)):
                    own = principal.account_id is not None and row["contributor_account_id"] == principal.account_id
                    if row["state"] == "visible" or is_reviewer or own:
                        items.append(_contribution_view(conn, row, full=is_reviewer or own, review_help=is_reviewer, cache=view_cache))
                if is_reviewer and state == "pending":
                    # The review queue (design Section 8.6): the level ``good`` first, ``low`` last; in one level the oldest first.
                    items.sort(key=lambda item: (reputation.queue_rank((item.get("contributor_reputation") or {}).get("level")), item["contributed_at"]))
                return items
            finally:
                conn.close()

        items = await asyncio.to_thread(_list)
        return _collection_response(request, collection_url=f"{_public_origin(request)}{kb_base_path(kb.number)}contributions", items=items, extra={"contributions": items})

    async def kb_contribution_withdraw_route(request: Request) -> JSONResponse:
        """``DELETE /kb/{number}/contributions/{contribution}``: the contributor withdraws while the contribution is not approved (CT7). After the approval: 409 ``contribution_approved``."""
        kb = _shared_kb_of_path(request)
        principal = request_principal(request)
        number = _contribution_number(request)
        if principal.account_id is None:
            raise HTTPException(status_code=404, detail="contribution_not_found")

        def _withdraw() -> JSONResponse:
            conn = dbm.connect_existing(s.db_file)
            try:
                result = contributions.withdraw(conn, Path(s.data_dir), kb_id=kb.id, contribution=number, account_id=int(principal.account_id))
            except contributions.ContributionError as exc:
                return JSONResponse({"error": exc.code}, status_code=exc.status)
            finally:
                conn.close()
            # ``contribution_blocked``: the withdrawal of an automatic contribution sets the flag "never contribute" of the source document, so that the rule does not send it again (design Section 9.9 rules 2 and 6).
            return JSONResponse({"ok": True, "contribution_blocked": bool(result["contribution_blocked"])})

        return await asyncio.to_thread(_withdraw)

    async def kb_contribution_review_route(request: Request) -> JSONResponse:
        """``PATCH /kb/{number}/contributions/{contribution}`` (capability ``review``): ``{"action": "approve" | "reject" | "hide" | "unhide" | "stop_updates" | "restart_updates", "reason"?}``. A reject needs a reason code."""
        kb = _shared_kb_of_path(request)
        principal = request_principal(request)
        number = _contribution_number(request)
        body = await _json_object(request)
        action = body.get("action")
        if action not in _REVIEW_ACTIONS:
            raise HTTPException(status_code=400, detail="action_invalid")
        reason = body.get("reason", "")
        actor = int(principal.account_id)

        def _review() -> JSONResponse:
            conn = dbm.connect_existing(s.db_file)
            try:
                try:
                    if action == "approve":
                        contributions.approve(conn, kb_id=kb.id, contribution=number, account_id=actor, is_admin=principal.server_role == "admin")
                    elif action == "reject":
                        contributions.reject(conn, Path(s.data_dir), kb_id=kb.id, contribution=number, account_id=actor, reason=reason)
                    elif action in ("hide", "unhide"):
                        contributions.set_hidden(conn, kb_id=kb.id, contribution=number, account_id=actor, hidden=action == "hide")
                    else:
                        contributions.set_updates_frozen(conn, kb_id=kb.id, contribution=number, account_id=actor, frozen=action == "stop_updates")
                except contributions.ContributionError as exc:
                    conn.rollback()
                    return JSONResponse({"error": exc.code}, status_code=exc.status)
                conn.commit()
                if action in ("approve", "reject"):
                    decided = kb_collab.get_contribution(conn, number)
                    notification_events.kb_contribution_decided(s.db_file, kb_id=kb.id, contributor_account_id=None if decided is None else decided["contributor_account_id"], decision="approved" if action == "approve" else "rejected", actor_account_id=actor)
            finally:
                conn.close()
            if action == "approve":
                _run_merge_jobs_of(kb)  # the approval of a pending contribution starts its merge job
            conn = dbm.connect_existing(s.db_file, readonly=True)
            try:
                row = kb_collab.get_contribution(conn, number)
                return JSONResponse({"ok": True, "contribution": None if row is None else _contribution_view(conn, row, full=True)})
            finally:
                conn.close()

        return await asyncio.to_thread(_review)

    async def kb_contribution_remove_route(request: Request) -> JSONResponse:
        """``POST /kb/{number}/contributions/{contribution}/remove`` (capability ``remove``) with ``{"reason": "<code>"}``: purge the copy in K and leave a tombstone."""
        kb = _shared_kb_of_path(request)
        principal = request_principal(request)
        number = _contribution_number(request)
        body = await _json_object(request)

        def _remove() -> JSONResponse:
            conn = dbm.connect_existing(s.db_file)
            try:
                contributions.remove(conn, Path(s.data_dir), kb_id=kb.id, contribution=number, account_id=int(principal.account_id), reason=body.get("reason", ""))
                removed = kb_collab.get_contribution(conn, number)
                notification_events.kb_contribution_decided(s.db_file, kb_id=kb.id, contributor_account_id=None if removed is None else removed["contributor_account_id"], decision="removed", actor_account_id=principal.account_id)
            except contributions.ContributionError as exc:
                return JSONResponse({"error": exc.code}, status_code=exc.status)
            finally:
                conn.close()
            return JSONResponse({"ok": True})

        return await asyncio.to_thread(_remove)

    async def kb_contribution_retry_route(request: Request) -> JSONResponse:
        """``POST /kb/{number}/contributions/{contribution}/retry``: the contributor or a reviewer starts the merge job of a failed contribution again (design Section 9.1 step 3)."""
        kb = _shared_kb_of_path(request)
        principal = request_principal(request)
        number = _contribution_number(request)
        is_reviewer = _kb_decide(request, kb, "review") == "allow"
        if kb.state == "archived":
            # An archived knowledge base is read-only: no merge job (design Section 10.1).
            raise HTTPException(status_code=403, detail="kb_archived")
        can_contribute = _kb_decide(request, kb, "contribute_direct") == "allow"

        def _retry() -> JSONResponse:
            conn = dbm.connect_existing(s.db_file)
            try:
                row = kb_collab.get_contribution(conn, number)
                if row is None or int(row["kb_id"]) != kb.id or not (is_reviewer or (principal.account_id is not None and row["contributor_account_id"] == principal.account_id)):
                    return JSONResponse({"error": "contribution_not_found"}, status_code=404)
                if not is_reviewer and not can_contribute:
                    # A contributor that is banned, or that is no member now, does not start a merge job (design Section 6.2 rule 1).
                    return JSONResponse({"error": "kb_capability_required"}, status_code=403)
                try:
                    contributions.retry_merge(conn, contribution=number)
                except contributions.ContributionError as exc:
                    conn.rollback()
                    return JSONResponse({"error": exc.code}, status_code=exc.status)
                conn.commit()
            finally:
                conn.close()
            _run_merge_jobs_of(kb)
            conn = dbm.connect_existing(s.db_file, readonly=True)
            try:
                row = kb_collab.get_contribution(conn, number)
                return JSONResponse({"ok": True, "contribution": None if row is None else _contribution_view(conn, row, full=True)})
            finally:
                conn.close()

        return await asyncio.to_thread(_retry)

    # --- Contribution to a theme (SHARED_KNOWLEDGE_BASES_AND_THEMES_DESIGN.md Sections 9.2 and 9.3) ---

    def _kb_ref(kb_id: int) -> dict[str, Any]:
        try:
            kb = theme_mgr.get_kb(int(kb_id))
        except KnowledgeBaseNotFound:
            return {"knowledge_base": None, "label": None}
        return {"knowledge_base": ids.format_public_id(kb.number) if kb.number is not None else None, "label": kb.label}

    def _submission_view(conn: sqlite3.Connection, submission: dict[str, Any]) -> dict[str, Any]:
        """One submission for its account: the theme, the score, and the state of each target of each item (design Section 9.2 rule 8)."""
        items = []
        for item in kb_collab.submission_items(conn, int(submission["public_id"])):
            theme = themes_store.get_theme(conn, int(item["theme_id"])) if item["theme_id"] is not None else None
            made = {int(c["kb_id"]): c for c in kb_collab.contributions_of_item(conn, int(item["id"]))}
            reasons = {int(entry["kb_id"]): entry["reason"] for entry in item["skipped"]}
            targets = []
            for kb_id in item["target_kb_ids"]:
                target = _kb_ref(kb_id)
                if kb_id in made:
                    target.update({"state": made[kb_id]["state"], "contribution": ids.format_public_id(int(made[kb_id]["public_id"])), "approved": made[kb_id]["approved_at"] is not None})
                elif kb_id in reasons:
                    target.update({"state": "skipped", "reason": reasons[kb_id]})
                else:
                    target.update({"state": "withdrawn"})  # the contributor deleted the pending contribution
                targets.append(target)
            # The shared knowledge bases of other servers that got an ``Offer`` for this item, or that were skipped with a reason (federation design Section 12.1 rule 3): the state is the decision of the other server.
            targets.extend(kf_offers.outbound_view(conn, offer) for offer in kf_offers.outbound_of_item(conn, int(item["id"])))
            view: dict[str, Any] = {
                "document": item["source_document_id"],
                "title": _document_title(conn, item["source_document_id"]),
                "theme": None if theme is None else ids.format_public_id(int(theme["number"])),
                "theme_label": None if theme is None else theme["label"],
                "routed_by": item["routed_by"],
                "score": item["match_score"],
                "targets": targets,
            }
            if theme is None and not any(target.get("remote") for target in targets):
                # No theme: the account selects a theme, contributes directly to a shared knowledge base where it is a member, or makes a shared knowledge base (Section 9.2 rule 3). An item of a direct choice of a knowledge base of another server has no theme and is not such an item.
                view["code"] = "no_theme"
            items.append(view)
        return {"number": ids.format_public_id(int(submission["public_id"])), "created_at": submission["created_at"], "items": items}

    async def submissions_route(request: Request) -> Response:
        """``POST /submissions`` with ``{"documents": [...], "theme"?: "<number>"}``: contribute documents of the personal knowledge base of the requester to themes. ``GET /submissions``: the submissions of the requester.

        A theme with shared knowledge bases of other servers sends an ``Offer`` to each of them (federation design Section 12.1). ``{"documents": [...], "remote_knowledge_base": <id of the record>}`` (not with ``theme``) is the direct choice of one shared knowledge base of another server; it needs a grant of that knowledge base in its term (403 ``grant_required``).
        """
        principal = request_principal(request)
        if principal.account_id is None:
            raise HTTPException(status_code=404, detail="not found")
        account_id = int(principal.account_id)
        if request.method != "POST":
            def _list() -> list[dict[str, Any]]:
                conn = dbm.connect_existing(s.db_file, readonly=True)
                try:
                    return [_submission_view(conn, sub) for sub in kb_collab.list_submissions(conn, account_id)]
                finally:
                    conn.close()

            items = await asyncio.to_thread(_list)
            return _collection_response(request, collection_url=f"{_public_origin(request)}/submissions", items=items, extra={"submissions": items})
        body = await _json_object(request)
        documents = body.get("documents")
        if not isinstance(documents, list) or not all(isinstance(d, str) and d.strip() for d in documents):
            raise HTTPException(status_code=400, detail="documents_invalid")
        remote_kb_id = body.get("remote_knowledge_base")
        if "remote_knowledge_base" in body and (isinstance(remote_kb_id, bool) or not isinstance(remote_kb_id, int) or "theme" in body):
            raise HTTPException(status_code=400, detail="remote_knowledge_base_invalid")
        raw_case = body.get("case_id") if "case_id" in body else body.get("case")
        case_pub: int | None = None
        if raw_case is not None:
            if isinstance(raw_case, bool) or not isinstance(raw_case, (str, int)):
                raise HTTPException(status_code=400, detail="case_id_invalid")
            try:
                case_pub = ids.parse_public_id(raw_case)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail="case_id_invalid") from exc
        # The offers to other servers have IRIs of this server: only the configured public origin gives them. Without it a direct choice of a remote knowledge base is refused, and a theme has only the targets of this server.
        canonical = _federation_origin()
        if remote_kb_id is not None and canonical is None:
            return JSONResponse({"error": "public_origin_missing"}, status_code=409)

        def _submit() -> JSONResponse:
            try:
                personal = theme_mgr.personal_kb_for(account_id)
            except KnowledgeBaseNotFound:
                return JSONResponse({"error": "document_not_found"}, status_code=404)
            conn = dbm.connect_existing(s.db_file)
            try:
                theme_id = None
                if "theme" in body:
                    try:
                        theme = themes_store.get_theme_by_number(conn, ids.parse_public_id(str(body["theme"])))
                    except ValueError:
                        theme = None
                    if theme is None or theme["state"] != "active":
                        return JSONResponse({"error": "theme_not_found"}, status_code=404)
                    theme_id = int(theme["id"])
                try:
                    number = contributions.submit_to_themes(conn, account_id=account_id, is_admin=principal.server_role == "admin", personal_kb_id=personal.id, documents=[d.strip() for d in documents], theme_id=theme_id, origin=canonical, remote_kb_id=remote_kb_id)
                except contributions.ContributionError as exc:
                    conn.rollback()
                    return JSONResponse({"error": exc.code, **exc.extra}, status_code=exc.status)
                if case_pub is not None:
                    linked_any = False
                    for item in kb_collab.submission_items(conn, number):
                        for contrib in kb_collab.contributions_of_item(conn, int(item["id"])):
                            c_row = kb_cases.get_case_by_public_id(conn, case_pub, kb_id=int(contrib["kb_id"]))
                            if c_row is not None:
                                conn.execute("UPDATE kb_contributions SET case_public_id=? WHERE public_id=?", (case_pub, int(contrib["public_id"])))
                                linked_any = True
                    if not linked_any:
                        conn.rollback()
                        return JSONResponse({"error": "case_not_found"}, status_code=404)
                conn.commit()
                # A contribution of a reviewer needs no approval: its merge job runs now, with the provider of the server.
                contributions.run_pending_merge_jobs(conn, lambda kb_id: service_pool.get_service(kb_id).provider, lambda kb_id: theme_mgr.get_settings_for_kb(kb_id, s))
                return JSONResponse({"ok": True, "submission": _submission_view(conn, kb_collab.get_submission(conn, number) or {"public_id": number, "created_at": None})}, status_code=201)
            finally:
                conn.close()

        return await asyncio.to_thread(_submit)

    async def submission_route(request: Request) -> JSONResponse:
        """``GET /submissions/{number}``: one submission of the requester. A submission of another account gets 404."""
        principal = request_principal(request)
        try:
            number = ids.parse_public_id(str(request.path_params.get("number") or ""))
        except ValueError:
            raise HTTPException(status_code=404, detail="not found") from None

        def _load() -> dict[str, Any] | None:
            conn = dbm.connect_existing(s.db_file, readonly=True)
            try:
                submission = kb_collab.get_submission(conn, number)
                if submission is None or principal.account_id is None or submission["account_id"] != principal.account_id:
                    return None
                return _submission_view(conn, submission)
            finally:
                conn.close()

        view = await asyncio.to_thread(_load)
        if view is None:
            raise HTTPException(status_code=404, detail="not found")
        return JSONResponse(view)

    # --- Themes (SHARED_KNOWLEDGE_BASES_AND_THEMES_DESIGN.md Sections 8.2 to 8.4) ---

    def _theme_view(conn: sqlite3.Connection, theme: dict[str, Any], *, origin: str, admin: bool = False) -> dict[str, Any]:
        """One theme with its knowledge bases: the shared ones of this server first, then the shared ones of other servers, then the attached personal ones (design Section 8.4; KNOWLEDGE_FEDERATION_DESIGN.md Section 8.2 rule 3). ``admin``: also the excluded rows and the flags of the adjustments.

        An entry of a remote knowledge base has ``remote`` true, ``server`` (the domain of its server), ``url`` (its page on that server, the origin link), and ``remote_id`` (the number of the record on this server, for the admin routes). It has no ``number``: a number is an identifier of this server.
        """
        number = ids.format_public_id(int(theme["number"]))
        rows = themes_store.all_members(conn)
        knowledge_bases = []
        contributions_visible = 0
        for member in rows:
            if int(member["theme_id"]) != int(theme["id"]) or (member["excluded"] and not admin):
                continue
            try:
                kb = theme_mgr.get_kb(int(member["kb_id"]))
            except KnowledgeBaseNotFound:
                continue
            if kb.is_personal and not kb.is_public:
                continue
            owner_level = reputation.level(conn, int(kb.account_id)) if kb.is_personal and kb.account_id is not None else None
            if owner_level is not None and not reputation.attaches_to_themes(owner_level) and not admin:
                continue  # Section 8.6: the level ``low`` has no theme attachment
            # A personal knowledge base has no knowledge type (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md rule U1).
            entry: dict[str, Any] = {"number": ids.format_public_id(kb.number) if kb.number is not None else None, "label": kb.label, "is_personal": kb.is_personal, "knowledge_type": None if kb.is_personal else kb.knowledge_type, "url": f"{origin}{kb_base_path(kb.number)}" if (kb.is_shared and kb.number is not None) else None, "remote": False, "server": None}
            if kb.is_shared and not member["excluded"]:
                contributions_visible += len(kb_collab.list_contributions(conn, kb.id, state="visible"))
            if owner_level is not None:
                # Section 8.6: the level ``limited`` is listed after the others with a mark.
                entry["limited"] = owner_level != "good"
            if admin:
                entry.update({"pinned": bool(member["pinned"]), "excluded": bool(member["excluded"]), "source": member["source"], "score": member["score"]})
            knowledge_bases.append(entry)
        for member in themes_store.remote_members(conn, theme_id=int(theme["id"]), include_excluded=admin):
            remote = remote_kbs.get(conn, int(member["remote_kb_id"]))
            if remote is None or federation_store.blocking_domain(conn, remote.domain) is not None:
                continue  # the record went, or a domain block applies to its server
            entry = {"number": None, "label": remote.label, "is_personal": False, "knowledge_type": remote.knowledge_type, "url": remote.url, "remote": True, "server": remote.domain, "remote_id": remote.id}
            if admin:
                entry.update({"pinned": bool(member["pinned"]), "excluded": bool(member["excluded"]), "source": member["source"], "score": member["score"]})
            knowledge_bases.append(entry)
        knowledge_bases.sort(key=lambda e: (e["is_personal"], e["remote"], bool(e.get("limited")), e["label"]))
        try:
            top_entities = json.loads(theme["top_entities"] or "[]")
        except ValueError:
            top_entities = []
        view = {
            "number": number,
            "url": f"{origin}/themes/{number}/",
            "label": theme["label"],
            "description": theme["description"],
            "knowledge_type": theme["knowledge_type"],
            "state": theme["state"],
            "top_entities": top_entities,
            "shared_knowledge_bases": sum(1 for e in knowledge_bases if not e["is_personal"] and not e["remote"] and not e.get("excluded")),
            "remote_knowledge_bases": sum(1 for e in knowledge_bases if e["remote"] and not e.get("excluded")),
            "visible_contributions": contributions_visible,
            "last_activity_at": theme["last_activity_at"],
            "knowledge_bases": knowledge_bases,
        }
        canonical_kb_number: str | None = None
        raw_canon_id = theme.get("canonical_kb_id")
        if raw_canon_id is not None:
            canon_row = conn.execute("SELECT number FROM knowledge_bases WHERE id=?", (int(raw_canon_id),)).fetchone()
            if canon_row is not None and canon_row[0] is not None:
                canonical_kb_number = ids.format_public_id(int(canon_row[0]))
        if admin:
            view["label_locked"] = bool(theme["label_locked"])
            view["computed_at"] = theme["computed_at"]
            view["canonical_kb_number"] = canonical_kb_number
        return view

    def _theme_cards_html(views: list[dict[str, Any]], *, modern: bool = False) -> str:
        """The themes of a public page as cards: the label, the knowledge type, the counts, and the top entities."""
        cards = []
        for view in views:
            if modern:
                entities_html = f'<div class="home-entity-tags">{"".join(f"""<span class="claire-tag">{html.escape(str(name))}</span>""" for name in view["top_entities"][:5])}</div>' if view["top_entities"] else ""
                items = "".join(
                    f'<li>{f"""<a href="{html.escape(kb["url"])}"{""" target="_blank" rel="noopener noreferrer" """.rstrip() if kb["remote"] else ""}>{html.escape(kb["label"])}</a>""" if kb["url"] else html.escape(kb["label"])}'
                    f'<span class="themes-count">({html.escape(kb["server"] if kb["remote"] else _t("themes.kb_personal") if kb["is_personal"] else _t("themes.kb_shared"))})</span></li>'
                    for kb in view["knowledge_bases"]
                )
                type_cls = "fic" if view["knowledge_type"] == "fictional" else "acc"
                cards.append(
                    '<article class="account-card home-item-card" data-kind="theme">'
                    '<div class="account-header">'
                    f'<a class="account-name" href="/themes/{html.escape(view["number"])}/">{html.escape(view["label"])}</a>'
                    f'<span class="badge"><span class="claire-tag {type_cls}">{html.escape(_t("kb.knowledge_type." + view["knowledge_type"]))}</span> · {html.escape(_t("themes.counts_federated", knowledge_bases=view["shared_knowledge_bases"], remote=view["remote_knowledge_bases"], contributions=view["visible_contributions"]))}</span>'
                    "</div>"
                    + entities_html
                    + (f'<ul class="themes-list">{items}</ul>' if items else "")
                    + "</article>"
                )
                continue
            entities = ", ".join(html.escape(str(name)) for name in view["top_entities"][:5])
            items = "".join(
                f'<li>{f"""<a href="{html.escape(kb["url"])}">{html.escape(kb["label"])}</a>""" if kb["url"] else html.escape(kb["label"])}'
                f'<span class="themes-count">({html.escape(kb["server"] if kb["remote"] else _t("themes.kb_personal") if kb["is_personal"] else _t("themes.kb_shared"))})</span></li>'
                for kb in view["knowledge_bases"]
            )
            cards.append(
                '<article class="account-card">'
                '<div class="account-header">'
                f'<a class="account-name" href="/themes/{html.escape(view["number"])}/">{html.escape(view["label"])}</a>'
                f'<span class="badge">{html.escape(_t("kb.knowledge_type." + view["knowledge_type"]))} · {html.escape(_t("themes.counts_federated", knowledge_bases=view["shared_knowledge_bases"], remote=view["remote_knowledge_bases"], contributions=view["visible_contributions"]))}</span>'
                "</div>"
                + (f'<p class="subtitle" style="margin:.5rem 0 0;font-size:.88rem;">{entities}</p>' if entities else "")
                + (f'<ul class="themes-list">{items}</ul>' if items else "")
                + "</article>"
            )
        return "".join(cards)

    def _active_theme_views(*, origin: str, knowledge_type: str | None = None) -> list[dict[str, Any]]:
        """The active themes, the one with the most recent activity first (design Section 8.4)."""
        conn = dbm.connect_existing(s.db_file, readonly=True)
        try:
            themes = [t for t in themes_store.list_themes(conn, knowledge_type=knowledge_type) if t["state"] == "active"]
            themes.sort(key=lambda t: (-(t["last_activity_at"] or 0.0), -int(t["number"])))
            return [_theme_view(conn, t, origin=origin) for t in themes]
        finally:
            conn.close()

    async def theme_page_route(request: Request, number: int, *, force_workspace: bool = False) -> Response:
        """``/themes/{number}/``: one theme, as JSON or as the HTML page that shows this JSON (content negotiation of the namespace design Section 6.5).

        ``follows`` is true for a reviewer (capability ``review``) of a shared knowledge base of this server that is a member of the theme, and for the admin: then each shared knowledge base of another server has ``follow``, the state of the follow of this server (``pending``, ``accepted``, or null; KNOWLEDGE_FEDERATION_DESIGN.md Section 9.2 rule 2), and the answer has ``Cache-Control: private, no-store``. Each other reader gets ``follows`` false and no follow state: the design gives the follow state to no public page.
        """
        from ..federation.knowledge import outbox as kf_outbox

        origin = _public_origin(request)
        principal = request_principal(request)

        def _sees_follows(view: dict[str, Any]) -> bool:
            if principal.account_id is None:
                return False
            if principal.server_role == "admin":
                return True
            for entry in view["knowledge_bases"]:
                if entry["remote"] or entry["is_personal"] or entry["number"] is None:
                    continue
                try:
                    kb = theme_mgr.get_kb_by_reference(entry["number"])
                except KnowledgeBaseNotFound:
                    continue
                if _kb_decide(request, kb, "review") == "allow":
                    return True
            return False

        def _load() -> dict[str, Any] | None:
            conn = dbm.connect_existing(s.db_file, readonly=True)
            try:
                theme = themes_store.get_theme_by_number(conn, number)
                if theme is None or theme["state"] != "active":
                    return None
                view = _theme_view(conn, theme, origin=origin)
                view["follows"] = _sees_follows(view)
                if view["follows"]:
                    states = kf_outbox.follow_states(conn)
                    for entry in view["knowledge_bases"]:
                        if entry["remote"]:
                            record = remote_kbs.get(conn, int(entry["remote_id"]))
                            entry["follow"] = None if record is None else states.get(record.iri)
                return view
            finally:
                conn.close()

        view = await asyncio.to_thread(_load)
        if view is None:
            raise HTTPException(status_code=404, detail="theme not found")
        if not collections.wants_html(request):
            if force_workspace:
                return PlainTextResponse("Not Found", status_code=404)
            return JSONResponse(view, headers={"Cache-Control": "private, no-store"} if view["follows"] else None)
        if force_workspace:
            def _render_theme_workspace() -> str:
                caller = public_kb_routes._caller_context(request, account_routes.context)
                storage_key = str(caller.get("storage_key") or "anon")
                html_text = get_web_ui_renderer().render_workspace_html(
                    s,
                    include_private=bool(caller["is_authenticated"]),
                    kb=None,
                    host=request.headers.get("host"),
                    request=request,
                    bootstrap={
                        "api-base": f"/themes/{view['number']}/",
                        "root-base": "/",
                        "storage-key": storage_key,
                    },
                    account_id=caller["account_id"] or 1,
                )
                meta_payload = {
                    "number": view["number"],
                    "label": view["label"],
                    "description": view["description"],
                    "knowledge_type": view["knowledge_type"],
                    "shared_knowledge_bases": view["shared_knowledge_bases"],
                    "is_authenticated": bool(caller["is_authenticated"]),
                    "is_admin": bool(caller["is_admin"]),
                    "scope": caller["scope"],
                    "home_href": caller["home_href"],
                }
                meta_json = json.dumps(meta_payload, ensure_ascii=False).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
                meta_tag = f'<meta name="claire-theme-workspace" content="{html.escape(meta_json, quote=True)}"/>'
                title_escaped = html.escape(str(view["label"] or ""))
                html_text = re.sub(r"<title>.*?</title>", lambda _m: f"<title>{title_escaped}</title>", html_text, count=1, flags=re.S)
                if "</head>" in html_text:
                    html_text = html_text.replace("</head>", f"{meta_tag}\n</head>", 1)
                return html_text

            workspace_html = await asyncio.to_thread(_render_theme_workspace)
            return HTMLResponse(workspace_html, headers={"Vary": "Cookie, Authorization, Sec-Fetch-Dest, Accept", "Referrer-Policy": accounts_common.FORM_PAGE_REFERRER_POLICY})
        return await asyncio.to_thread(_public_page, request, view="theme_detail", title=view["label"], ref=view["number"])

    def _admin_themes_payload(conn: sqlite3.Connection, *, origin: str) -> dict[str, Any]:
        last = conn.execute("SELECT value FROM server_settings WHERE key=?", (theme_judgement.LAST_RUN_KEY,)).fetchone()
        return {
            "settings": {**theme_judgement.read_settings(conn), **contributions.read_limits(conn)},
            "last_run_at": float(last[0]) if last is not None else None,
            "themes": [_theme_view(conn, t, origin=origin, admin=True) for t in themes_store.list_themes(conn, include_merged=True)],
            # Design Section 9.3 rule 5: the agreement of the decisions of each shared knowledge base with the majority of the others.
            "decision_agreement": [{**_kb_ref(entry["kb_id"]), "decisions": entry["decisions"], "agreement": entry["agreement"]} for entry in contributions.decision_agreement(conn)],
        }

    def _admin_theme_of_path(conn: sqlite3.Connection, request: Request, name: str = "number") -> dict[str, Any]:
        try:
            theme = themes_store.get_theme_by_number(conn, ids.parse_public_id(str(request.path_params.get(name) or "")))
        except ValueError:
            theme = None
        if theme is None:
            raise HTTPException(status_code=404, detail="theme not found")
        return theme

    async def admin_themes_route(request: Request) -> JSONResponse:
        """``GET /api/admin/themes``: each theme with its members and adjustments, the thresholds, and the time of the last run. ``POST``: the admin makes a theme (the split of design Section 8.3: then it pins knowledge bases to it)."""
        origin = _public_origin(request)
        body = await _json_object(request) if request.method == "POST" else {}

        def _work() -> JSONResponse:
            conn = dbm.connect_existing(s.db_file)
            try:
                if request.method == "POST":
                    label, knowledge_type = body.get("label"), body.get("knowledge_type")
                    if not isinstance(label, str) or not label.strip():
                        return JSONResponse({"error": "label_required"}, status_code=400)
                    if knowledge_type not in themes_store.KNOWLEDGE_TYPES:
                        return JSONResponse({"error": "knowledge_type_required"}, status_code=400)
                    theme = themes_store.create_theme(conn, label=label.strip(), knowledge_type=knowledge_type)
                    themes_store.update_theme(conn, int(theme["id"]), label_locked=1)
                    conn.commit()
                    return JSONResponse({"ok": True, "theme": _theme_view(conn, themes_store.get_theme(conn, int(theme["id"])) or theme, origin=origin, admin=True)}, status_code=201)
                return JSONResponse(_admin_themes_payload(conn, origin=origin))
            finally:
                conn.close()

        return await asyncio.to_thread(_work)

    async def admin_themes_settings_route(request: Request) -> JSONResponse:
        """``PUT /api/admin/themes/settings``: the thresholds of the judgement (CT25): ``theme_match_threshold``, ``document_match_threshold``, each from 0 to 1; and the limit ``submission_max_documents``, an integer of 1 or more."""
        body = await _json_object(request)
        principal = request_principal(request)
        unknown = set(body) - set(theme_judgement.SETTINGS) - set(contributions.LIMITS)
        if unknown or not body:
            raise HTTPException(status_code=400, detail="settings_invalid")

        def _work() -> JSONResponse:
            conn = dbm.connect_existing(s.db_file)
            try:
                try:
                    for key, value in body.items():
                        if key in contributions.LIMITS:
                            contributions.write_limit(conn, key, value, updated_by=principal.account_id)
                        else:
                            theme_judgement.write_setting(conn, key, value, updated_by=principal.account_id)
                except ValueError:
                    conn.rollback()
                    return JSONResponse({"error": "settings_invalid"}, status_code=400)
                conn.commit()
                return JSONResponse({"ok": True, "settings": {**theme_judgement.read_settings(conn), **contributions.read_limits(conn)}})
            finally:
                conn.close()

        return await asyncio.to_thread(_work)

    # --- Automatic contribution and mutual collaboration (SHARED_KNOWLEDGE_BASES_AND_THEMES_DESIGN.md Sections 9.9, 9.10) ---

    def _run_all_merge_jobs() -> None:
        conn = dbm.connect_existing(s.db_file)
        try:
            contributions.run_pending_merge_jobs(conn, lambda kb_id: service_pool.get_service(kb_id).provider, lambda kb_id: theme_mgr.get_settings_for_kb(kb_id, s))
        finally:
            conn.close()

    def _auto_origin() -> str | None:
        """The canonical origin of this server for a run of an automatic rule: a run can have targets on other servers only with it (federation design Section 12.3). The same value for a request and for a run in the background."""
        return contributions.canonical_origin(s)

    def _auto_run_all() -> int:
        """A run of each active rule, and the merge jobs of the new contributions. For the events of design Section 9.9 rule 4."""
        conn = dbm.connect_existing(s.db_file)
        try:
            made = auto_contribution.run_all(conn, origin=_auto_origin())
        finally:
            conn.close()
        if made:
            _run_all_merge_jobs()
        return made

    def _account_id_of(request: Request) -> int:
        principal = request_principal(request)
        if principal.account_id is None:
            raise HTTPException(status_code=404, detail="not found")
        return int(principal.account_id)

    def _rule_view(conn: sqlite3.Connection, rule: dict[str, Any] | None) -> dict[str, Any] | None:
        if rule is None:
            return None
        themes = [themes_store.get_theme(conn, theme_id) for theme_id in rule["theme_ids"]]
        excluded_kbs: list[dict[str, Any]] = []
        for kid in rule.get("excluded_kb_ids") or ():
            try:
                kb = theme_mgr.get_kb(int(kid))
            except KnowledgeBaseNotFound:
                continue
            if kb.is_shared and kb.number is not None:
                excluded_kbs.append({"number": ids.format_public_id(kb.number), "label": kb.label})
        return {
            "state": rule["state"],
            "include_uploads": bool(rule["include_uploads"]),
            "seed_entities": list(rule.get("seed_entities") or ()),
            "excluded_kbs": excluded_kbs,
            "memberships": bool(rule["to_memberships"]),
            "mutual": bool(rule["to_mutual"]),
            "themes": [{"number": ids.format_public_id(int(t["number"])), "label": t["label"]} for t in themes if t is not None],
            "activated_at": rule["activated_at"],
        }

    def _rule_from_body(conn: sqlite3.Connection, body: dict[str, Any], *, account_id: int) -> dict[str, Any]:
        """Parse and validate ``PUT /api/auto-rule`` or ``POST /api/auto-rule/dry-run`` body."""
        allowed = {"state", "include_uploads", "seed_entities", "excluded_kbs", "memberships", "mutual", "themes"}
        if set(body) - allowed or body.get("state") not in ("active", "paused"):
            raise HTTPException(status_code=400, detail="rule_invalid")
        include_uploads = body.get("include_uploads", False)
        memberships = body.get("memberships", False)
        mutual = body.get("mutual", False)
        themes_raw = body.get("themes", [])
        excluded_raw = body.get("excluded_kbs", [])
        if not all(isinstance(flag, bool) for flag in (include_uploads, memberships, mutual)) or not isinstance(themes_raw, list) or not isinstance(excluded_raw, list):
            raise HTTPException(status_code=400, detail="rule_invalid")
        if "seed_entities" in body:
            try:
                pool = allowed_seed_kb_ids(conn, account_id=account_id, personal_only=True)
                resolved_seeds = list(resolve_seed_entities(conn, body["seed_entities"], allowed_kb_ids=pool))
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
        else:
            resolved_seeds = []
        excluded_kb_ids: list[int] = []
        for raw_kb in excluded_raw:
            if isinstance(raw_kb, bool) or not isinstance(raw_kb, (str, int)) or not str(raw_kb).strip():
                raise HTTPException(status_code=400, detail="rule_invalid")
            try:
                target = theme_mgr.get_kb_by_reference(str(raw_kb).strip())
            except KnowledgeBaseNotFound:
                raise HTTPException(status_code=404, detail="kb_not_found") from None
            if not target.is_shared:
                raise HTTPException(status_code=404, detail="kb_not_found")
            if target.id not in excluded_kb_ids:
                excluded_kb_ids.append(target.id)
        theme_ids = []
        for number in themes_raw:
            try:
                theme = themes_store.get_theme_by_number(conn, ids.parse_public_id(str(number)))
            except ValueError:
                theme = None
            if theme is None or theme["state"] != "active":
                raise HTTPException(status_code=404, detail="theme_not_found")
            theme_ids.append(int(theme["id"]))
        return {
            "state": body["state"],
            "to_memberships": memberships,
            "to_mutual": mutual,
            "include_uploads": include_uploads,
            "theme_ids": sorted(set(theme_ids)),
            "seed_entities": resolved_seeds,
            "excluded_kb_ids": excluded_kb_ids,
        }

    async def seed_entities_search_route(request: Request) -> JSONResponse:
        """``GET /api/seed-entities/search?scope=personal|shared&kb=<kb_number>&q=<query>&limit=25``: search canonical entities in DB."""
        account_id = _account_id_of(request)
        scope = request.query_params.get("scope", "personal")
        if scope not in ("personal", "shared"):
            raise HTTPException(status_code=400, detail="scope_invalid")
        query = request.query_params.get("q", "")
        if len(query) > 200:
            raise HTTPException(status_code=400, detail="invalid_request")
        raw_limit = request.query_params.get("limit", "25")
        try:
            limit = int(raw_limit)
        except ValueError:
            raise HTTPException(status_code=400, detail="limit_invalid") from None
        kb_param = request.query_params.get("kb")
        target_kb_id: int | None = None
        if kb_param and kb_param.strip():
            try:
                target_kb = theme_mgr.get_kb_by_reference(kb_param.strip())
                if target_kb.is_shared:
                    target_kb_id = target_kb.id
            except KnowledgeBaseNotFound:
                target_kb_id = None

        def _search() -> dict[str, Any]:
            conn = dbm.connect_existing(s.db_file, readonly=True)
            try:
                entities = auto_contribution.search_seed_entities(conn, account_id=account_id, scope=scope, query=query, kb_id=target_kb_id, limit=limit)
                return {"entities": entities}
            finally:
                conn.close()

        return JSONResponse(await asyncio.to_thread(_search), headers={"Cache-Control": "no-store"})

    async def auto_rule_route(request: Request) -> Response:
        """``GET /api/auto-rule``: the automatic rule, server switch, and bilateral matches. ``PUT``: save rule without step-up and run."""
        account_id = _account_id_of(request)
        if request.method != "PUT":
            def _load() -> dict[str, Any]:
                conn = dbm.connect_existing(s.db_file, readonly=True)
                try:
                    rule = kb_collab.get_auto_rule(conn, account_id)
                    return {
                        "server_switch": auto_contribution.switch_on(conn),
                        "rule": _rule_view(conn, rule),
                        "matches": auto_contribution.bilateral_matches(conn, account_id, rule),
                    }
                finally:
                    conn.close()

            return JSONResponse(await asyncio.to_thread(_load))
        body = await _json_object(request)

        def _save() -> Response:
            conn = dbm.connect_existing(s.db_file)
            try:
                rule = _rule_from_body(conn, body, account_id=account_id)
                kb_collab.save_auto_rule(conn, account_id=account_id, **rule)
                conn.commit()
                made = auto_contribution.run_account(conn, account_id, origin=_auto_origin())
                saved_rule = kb_collab.get_auto_rule(conn, account_id)
                view = _rule_view(conn, saved_rule)
                matches = auto_contribution.bilateral_matches(conn, account_id, saved_rule)
                switch = auto_contribution.switch_on(conn)
            finally:
                conn.close()
            if made:
                _run_all_merge_jobs()
            return JSONResponse({"ok": True, "server_switch": switch, "rule": view, "matches": matches, "contributions": made})

        return await asyncio.to_thread(_save)

    def _plan_target_view(target: dict[str, Any]) -> dict[str, Any]:
        """One target of ``auto_contribution.plan`` for a response. A target on another server (federation design Section 12.3) has ``remote`` true, its server, the page on that server, the actor, and the ID of the record; ``knowledge_base`` is null."""
        if "remote_id" in target:
            return {"knowledge_base": None, "label": target["label"], "remote": True, "remote_id": target["remote_id"], "server": target["server"], "url": target["url"], "actor": target["kb_iri"], "mode": target["mode"], "documents": target["documents"]}
        return {**_kb_ref(target["kb_id"]), "remote": False, "mode": target["mode"], "documents": target["documents"]}

    async def auto_rule_dry_run_route(request: Request) -> JSONResponse:
        """``POST /api/auto-rule/dry-run`` with the body of a rule: the documents and live bilateral matches that the rule would send now. Writes nothing."""
        account_id = _account_id_of(request)
        body = await _json_object(request)

        def _plan() -> dict[str, Any]:
            conn = dbm.connect_existing(s.db_file, readonly=True)
            try:
                rule = _rule_from_body(conn, body, account_id=account_id)
                origin = _auto_origin()
                targets = [_plan_target_view(t) for t in auto_contribution.plan(conn, account_id, rule, origin=origin)]
                matches = auto_contribution.bilateral_matches(conn, account_id, rule)
                return {"server_switch": auto_contribution.switch_on(conn), "remote_state": auto_contribution.remote_state(conn, account_id, origin), "targets": targets, "matches": matches}
            finally:
                conn.close()

        return JSONResponse(await asyncio.to_thread(_plan))

    async def account_contributions_route(request: Request) -> Response:
        """``GET /api/contributions``: each contribution with the credit of the requester, the newest first. ``?origin=`` selects one origin (one of ``kb_collab.CONTRIBUTION_ORIGINS``); another value gets 400 ``origin_invalid``.

        Without ``origin`` and with ``origin=auto``, the list also has the automatic contributions to shared knowledge bases of other servers (federation design Section 12.3), with ``remote_target``; their state is the decision of the other server.
        """
        account_id = _account_id_of(request)
        return await contributions_routes.handle_account_contributions(
            request,
            db_file=s.db_file,
            cache=contributions_cache,
            account_id=account_id,
            kb_ref_fn=_kb_ref,
        )

    async def contribution_blocks_route(request: Request) -> JSONResponse:
        """``GET /api/contribution-blocks``: the documents of the requester with the flag "never contribute"."""
        account_id = _account_id_of(request)

        def _list() -> list[str]:
            conn = dbm.connect_existing(s.db_file, readonly=True)
            try:
                return sorted(kb_collab.contribution_blocks(conn, account_id))
            finally:
                conn.close()

        return JSONResponse({"documents": await asyncio.to_thread(_list)})

    async def contribution_block_route(request: Request) -> JSONResponse:
        """``PUT`` / ``DELETE /api/contribution-blocks/{document}``: set or remove the flag "never contribute" of a document of the personal knowledge base of the requester."""
        account_id = _account_id_of(request)
        document_id = str(request.path_params.get("document") or "")

        def _set() -> JSONResponse:
            try:
                personal = theme_mgr.personal_kb_for(account_id)
            except KnowledgeBaseNotFound:
                return JSONResponse({"error": "document_not_found"}, status_code=404)
            conn = dbm.connect_existing(s.db_file)
            try:
                if conn.execute("SELECT 1 FROM documents WHERE id=? AND kb_id=?", (document_id, personal.id)).fetchone() is None:
                    return JSONResponse({"error": "document_not_found"}, status_code=404)
                kb_collab.set_contribution_block(conn, account_id=account_id, document_id=document_id, blocked=request.method == "PUT")
                conn.commit()
                return JSONResponse({"ok": True, "document": document_id, "blocked": request.method == "PUT"})
            finally:
                conn.close()

        return await asyncio.to_thread(_set)

    def _mutual_view(conn: sqlite3.Connection, account_id: int) -> list[dict[str, Any]]:
        out = []
        store = accounts_store.AccountStore(conn)
        for row in kb_collab.mutual_rows(conn, account_id):
            try:
                other = store.get(int(row["account_id"]))
            except accounts_store.AccountNotFound:
                continue
            out.append({"account": ids.format_public_id(other.public_id), "display_name": other.display_name, "state": row["state"], "requested_by_me": row["requested_by_me"], "created_at": row["created_at"], "decided_at": row["decided_at"]})
        return out

    def _other_account(conn: sqlite3.Connection, reference: Any, account_id: int) -> int | None:
        """The active account that a public number names, when it is not the requester."""
        try:
            other = accounts_store.AccountStore(conn).find_by_public_id(ids.parse_public_id(str(reference or "")))
        except ValueError:
            return None
        return int(other.id) if other is not None and other.status == "active" and int(other.id) != account_id else None

    async def mutual_collaborations_route(request: Request) -> Response:
        """``GET /api/mutual-collaborations``: the mutual collaborations and requests of the requester. ``POST`` with ``{"account": "<number>"}``: request one (a recent sign-in)."""
        account_id = _account_id_of(request)
        if request.method != "POST":
            def _list() -> list[dict[str, Any]]:
                conn = dbm.connect_existing(s.db_file, readonly=True)
                try:
                    return _mutual_view(conn, account_id)
                finally:
                    conn.close()

            return JSONResponse({"mutual_collaborations": await asyncio.to_thread(_list)})
        body = await _json_object(request)
        refused = step_up_response(request_principal(request))
        if refused is not None:
            return refused

        def _request() -> JSONResponse:
            conn = dbm.connect_existing(s.db_file)
            try:
                other = _other_account(conn, body.get("account"), account_id)
                if other is None:
                    return JSONResponse({"error": "account_not_found"}, status_code=404)
                try:
                    kb_collab.request_mutual(conn, requester=account_id, other=other)
                except ValueError:
                    return JSONResponse({"error": "mutual_exists"}, status_code=409)
                conn.commit()
                notification_events.mutual_requested(s.db_file, requester_account_id=account_id, other_account_id=int(other))
                return JSONResponse({"ok": True, "mutual_collaborations": _mutual_view(conn, account_id)}, status_code=201)
            finally:
                conn.close()

        return await asyncio.to_thread(_request)

    async def mutual_collaboration_route(request: Request) -> Response:
        """``PUT /api/mutual-collaborations/{account}``: accept the request of that account (a recent sign-in). ``DELETE``: end the mutual collaboration, or remove the request. The end does not change roles that it gave (design Section 9.10 rule 3)."""
        account_id = _account_id_of(request)
        accept = request.method == "PUT"
        if accept:
            refused = step_up_response(request_principal(request))
            if refused is not None:
                return refused

        def _change() -> tuple[JSONResponse, bool]:
            conn = dbm.connect_existing(s.db_file)
            try:
                other = _other_account(conn, request.path_params.get("account"), account_id)
                changed = other is not None and (kb_collab.accept_mutual(conn, account_id=account_id, other=other) if accept else kb_collab.end_mutual(conn, account_id, other))
                if not changed:
                    return JSONResponse({"error": "mutual_not_found"}, status_code=404), False
                conn.commit()
                made = 0
                if accept:
                    notification_events.mutual_accepted(s.db_file, accepter_account_id=account_id, requester_account_id=int(other))
                    # Section 9.9 rule 4: when a mutual collaboration starts, the rules of the two accounts run.
                    made = auto_contribution.run_account(conn, account_id, origin=_auto_origin()) + auto_contribution.run_account(conn, int(other), origin=_auto_origin())
                return JSONResponse({"ok": True, "mutual_collaborations": _mutual_view(conn, account_id)}), bool(made)
            finally:
                conn.close()

        def _work() -> JSONResponse:
            response, made = _change()
            if made:
                _run_all_merge_jobs()
            return response

        return await asyncio.to_thread(_work)

    async def admin_auto_contribution_route(request: Request) -> JSONResponse:
        """``GET /api/admin/auto-contribution``: the server switch and its settings. ``PUT`` with ``{"state": "on" | "off"}`` and the settings ``auto_match_threshold``, ``auto_run_documents``. While the switch is off, no run starts and each rule keeps its settings."""
        principal = request_principal(request)
        body = await _json_object(request) if request.method == "PUT" else {}
        if request.method == "PUT" and (not body or set(body) - {"state", *auto_contribution.SETTINGS} or ("state" in body and body["state"] not in ("on", "off"))):
            raise HTTPException(status_code=400, detail="settings_invalid")

        def _work() -> tuple[JSONResponse, bool]:
            conn = dbm.connect_existing(s.db_file)
            try:
                turned_on = False
                try:
                    for key, value in body.items():
                        if key == "state":
                            turned_on = value == "on" and not auto_contribution.switch_on(conn)
                            auto_contribution.set_switch(conn, value == "on", updated_by=principal.account_id)
                        else:
                            auto_contribution.write_setting(conn, key, value, updated_by=principal.account_id)
                except ValueError:
                    conn.rollback()
                    return JSONResponse({"error": "settings_invalid"}, status_code=400), False
                conn.commit()
                return JSONResponse({"ok": True, "state": "on" if auto_contribution.switch_on(conn) else "off", "settings": auto_contribution.read_settings(conn)}), turned_on
            finally:
                conn.close()

        def _run() -> JSONResponse:
            response, turned_on = _work()
            if turned_on:
                _auto_run_all()
            return response

        return await asyncio.to_thread(_run)

    # --- Reputation (SHARED_KNOWLEDGE_BASES_AND_THEMES_DESIGN.md Section 8.6) ---

    async def reputation_route(request: Request) -> JSONResponse:
        """``GET /api/reputation``: the account sees its level, its approval rate, and its limits. No other account sees it.

        ``limits``: ``pending`` is the number of pending contributions in one shared knowledge base; ``auto_documents`` is the number of documents of one run and target of the automatic contribution (null: no limit; 0: paused).
        """
        principal = request_principal(request)
        if principal.account_id is None:
            raise HTTPException(status_code=404, detail="not found")
        account_id = int(principal.account_id)

        def _load() -> dict[str, Any]:
            conn = dbm.connect_existing(s.db_file)
            try:
                current = reputation.refresh(conn, account_id)
                conn.commit()
                settings = reputation.read_settings(conn)
                limits = {"pending": reputation.pending_limit(settings, current.level), "auto_documents": reputation.auto_contribution_limit(settings, current.level)}
                return {**current.to_dict(), "limits": limits}
            finally:
                conn.close()

        return JSONResponse(await asyncio.to_thread(_load))

    async def admin_reputations_route(request: Request) -> JSONResponse:
        """``GET /api/admin/reputations``: the admin sees the level of each active account, and the settings."""

        def _load() -> dict[str, Any]:
            conn = dbm.connect_existing(s.db_file)
            try:
                rows = []
                for account in conn.execute("SELECT id, public_id, display_name FROM accounts WHERE status='active' ORDER BY id").fetchall():
                    current = reputation.refresh(conn, int(account["id"]))
                    rows.append({"account": ids.format_public_id(int(account["public_id"])), "display_name": account["display_name"], **current.to_dict()})
                conn.commit()
                return {"settings": reputation.read_settings(conn), "accounts": rows}
            finally:
                conn.close()

        return JSONResponse(await asyncio.to_thread(_load))

    async def admin_reputation_settings_route(request: Request) -> JSONResponse:
        """``PUT /api/admin/reputations/settings``: the numbers of the reputation (the keys of ``reputation.SETTINGS``)."""
        body = await _json_object(request)
        principal = request_principal(request)
        if not body or set(body) - set(reputation.SETTINGS):
            raise HTTPException(status_code=400, detail="settings_invalid")

        def _work() -> JSONResponse:
            conn = dbm.connect_existing(s.db_file)
            try:
                try:
                    for key, value in body.items():
                        reputation.write_setting(conn, key, value, updated_by=principal.account_id)
                except ValueError:
                    conn.rollback()
                    return JSONResponse({"error": "settings_invalid"}, status_code=400)
                conn.commit()
                return JSONResponse({"ok": True, "settings": reputation.read_settings(conn)})
            finally:
                conn.close()

        return await asyncio.to_thread(_work)

    def _shadow_record_view(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": int(row["id"]),
            "parent": {"document_id": row["parent_document_id"], "title": row["parent_title"], "url": row["parent_url"]},
            "child": {"document_id": row["child_document_id"], "title": row["child_title"], "url": row["child_url"]},
            "same_subject": bool(row["same_subject"]),
            "relevance": row["relevance"],
            "quality": row["quality"],
            "interpretation": row["interpretation"] or "",
            "reason": row["reason"] or "",
            "created_at": row["created_at"],
            "verdict": row["verdict"],
            "verdict_note": row["verdict_note"] or "",
            "verdict_at": row["verdict_at"],
        }

    async def admin_expansion_shadow_route(request: Request) -> JSONResponse:
        """``GET /api/admin/expansion/shadow``: the shadow records of the same-subject source merge in the knowledge bases of the admin account, and the report (docs/implementation/EXPANSION.md §3.1). Query: ``pending=1`` (only records without a verdict), ``limit`` (default 50, 0 = all)."""
        principal = request_principal(request)
        pending = request.query_params.get("pending") == "1"
        try:
            limit = int(request.query_params.get("limit", "50"))
        except ValueError:
            raise HTTPException(status_code=400, detail="limit_invalid") from None
        if limit < 0:
            raise HTTPException(status_code=400, detail="limit_invalid")

        def _load() -> dict[str, Any]:
            conn = dbm.connect_existing(s.db_file)
            try:
                rows = dbm.list_same_subject_shadow(conn, kb_id=None, account_id=principal.account_id, limit=limit, pending=pending)
                report = dbm.same_subject_shadow_report(conn, kb_id=None, account_id=principal.account_id)
            finally:
                conn.close()
            return {"mode": s.same_subject_merge, "report": report, "records": [_shadow_record_view(r) for r in rows]}

        return JSONResponse(await asyncio.to_thread(_load))

    async def admin_expansion_shadow_verdict_route(request: Request) -> JSONResponse:
        """``PUT /api/admin/expansion/shadow/{record_id}/verdict``: the server administrator gives the human verdict of one record. Body: ``{"verdict": "same" | "different" | null, "note": "..."}``. Answer: ``{"ok", "record", "report"}``; 404 ``shadow_record_not_found``; 400 ``verdict_invalid``."""
        principal = request_principal(request)
        try:
            record_id = int(request.path_params["record_id"])
        except (KeyError, ValueError):
            raise HTTPException(status_code=404, detail="shadow_record_not_found") from None
        body = await _json_object(request)
        if set(body) - {"verdict", "note"} or "verdict" not in body:
            raise HTTPException(status_code=400, detail="verdict_invalid")
        verdict = body["verdict"]
        note = body.get("note") or ""
        if verdict is not None and verdict not in dbm.SAME_SUBJECT_VERDICTS:
            raise HTTPException(status_code=400, detail="verdict_invalid")
        if not isinstance(note, str) or len(note) > 500:
            raise HTTPException(status_code=400, detail="verdict_invalid")

        def _work() -> JSONResponse:
            conn = dbm.connect_existing(s.db_file)
            try:
                if not dbm.set_same_subject_verdict(conn, record_id, verdict, verdict_by=principal.account_id, note=note, account_id=principal.account_id):
                    return JSONResponse({"error": "shadow_record_not_found"}, status_code=404)
                row = next(r for r in dbm.list_same_subject_shadow(conn, kb_id=None, account_id=principal.account_id) if int(r["id"]) == record_id)
                report = dbm.same_subject_shadow_report(conn, kb_id=None, account_id=principal.account_id)
            finally:
                conn.close()
            return JSONResponse({"ok": True, "record": _shadow_record_view(row), "report": report})

        return await asyncio.to_thread(_work)

    def _pair_review_account(request: Request) -> int:
        principal = request_principal(request)
        if principal.account_id is None:
            raise HTTPException(status_code=404, detail="not found")
        return int(principal.account_id)

    def _readable_kb_ids(request: Request) -> list[int]:
        return [kb.id for kb in theme_mgr.list_kbs(include_private=True) if _kb_decide(request, kb, "read") == "allow"]

    def _pair_item_id(request: Request) -> int:
        try:
            return int(request.path_params["item_id"])
        except (KeyError, ValueError):
            raise HTTPException(status_code=404, detail="pair_item_not_found") from None

    async def pair_review_items_route(request: Request) -> JSONResponse:
        account_id = _pair_review_account(request)
        try:
            limit = int(request.query_params.get("limit", "5"))
        except ValueError:
            raise HTTPException(status_code=400, detail="limit_invalid") from None
        if limit < 1 or limit > 20:
            raise HTTPException(status_code=400, detail="limit_invalid")
        kb_ids = _readable_kb_ids(request)
        live = getattr(request.app.state, "settings", s)

        def _work() -> dict[str, Any]:
            from ..extract import decisions_prelabel
            from ..extract.same_entity_rule import SAME_ENTITY_FALSE, SAME_ENTITY_RULE_VERSION, SAME_ENTITY_TRUE
            from ..store import pair_review

            conn = dbm.connect_existing(s.db_file)
            try:
                items = pair_review.pending_items_for(conn, account_id=account_id, readable_kb_ids=kb_ids, limit=limit)
                missing = pair_review.items_without_prelabel(items)
                if missing:
                    results = decisions_prelabel.prelabel(missing, api_key=str(getattr(live, "gemini_api_key", "") or ""))
                    pair_review.store_prelabels(conn, results)
                    conn.commit()
                    items = [dict(pair_review.get_item(conn, int(it["id"])) or it, _counts=it["_counts"]) for it in items]
                views = [pair_review.item_view(it, account_id=account_id, counts=it["_counts"]) for it in items]
            finally:
                conn.close()
            return {
                "rule": {"version": SAME_ENTITY_RULE_VERSION, "same": SAME_ENTITY_TRUE, "different": SAME_ENTITY_FALSE},
                "verdicts": list(pair_review.VERDICTS),
                "items": views,
            }

        return JSONResponse(await asyncio.to_thread(_work))

    async def pair_review_verdict_route(request: Request) -> JSONResponse:
        account_id = _pair_review_account(request)
        item_id = _pair_item_id(request)
        verdict, note = None, ""
        if request.method == "PUT":
            body = await _json_object(request)
            if set(body) - {"verdict", "note"} or "verdict" not in body:
                raise HTTPException(status_code=400, detail="verdict_invalid")
            verdict, note = body["verdict"], body.get("note") or ""
            from ..store import pair_review as _pr

            if verdict not in _pr.VERDICTS or not isinstance(note, str) or len(note) > _pr.NOTE_MAX:
                raise HTTPException(status_code=400, detail="verdict_invalid")
        kb_ids = set(_readable_kb_ids(request))

        def _work() -> JSONResponse:
            from ..store import pair_review

            conn = dbm.connect_existing(s.db_file)
            try:
                item = pair_review.get_item(conn, item_id)
                if item is None or int(item["kb_id"]) not in kb_ids:
                    return JSONResponse({"error": "pair_item_not_found"}, status_code=404)
                if verdict is None:
                    if not pair_review.delete_verdict(conn, item_id=item_id, account_id=account_id):
                        return JSONResponse({"error": "verdict_not_found"}, status_code=404)
                else:
                    pair_review.set_verdict(conn, item_id=item_id, account_id=account_id, verdict=verdict, note=note)
                conn.commit()
                own = pair_review.own_verdict(conn, item_id, account_id)
                view = pair_review.item_view(item, account_id=account_id, counts=pair_review.item_counts(conn, item_id), own=own)
            finally:
                conn.close()
            return JSONResponse({"ok": True, "item": view})

        return await asyncio.to_thread(_work)

    async def pair_review_stats_route(request: Request) -> JSONResponse:
        account_id = _pair_review_account(request)
        kb_ids = _readable_kb_ids(request)

        def _work() -> dict[str, Any]:
            from ..store import pair_review

            conn = dbm.connect_existing(s.db_file)
            try:
                return pair_review.account_stats(conn, account_id=account_id, readable_kb_ids=kb_ids)
            finally:
                conn.close()

        return JSONResponse(await asyncio.to_thread(_work))

    async def admin_pair_review_report_route(request: Request) -> JSONResponse:
        def _work() -> dict[str, Any]:
            from ..store import pair_review

            conn = dbm.connect_existing(s.db_file)
            try:
                return pair_review.report(conn)
            finally:
                conn.close()

        return JSONResponse(await asyncio.to_thread(_work))

    async def admin_themes_judge_route(request: Request) -> JSONResponse:
        """``POST /api/admin/themes/judge``: the admin starts a run of the judgement (design Section 8.2 rule 10)."""

        def _work() -> JSONResponse:
            conn = dbm.connect_existing(s.db_file)
            try:
                report = theme_judgement.run_judgement(conn)
                conn.commit()
            finally:
                conn.close()
            _auto_run_all()  # design Section 9.9 rule 4: after each judgement run
            return JSONResponse({"ok": True, "report": dataclasses.asdict(report)})

        return await asyncio.to_thread(_work)

    async def admin_theme_route(request: Request) -> JSONResponse:
        """``PATCH /api/admin/themes/{number}``: ``{"label": "..."}`` renames the theme and locks the label; ``{"label_locked": false}`` gives the label back to the judgement (design Section 8.3); ``{"canonical_kb_number": "<number>" | null}`` pins or clears the canonical shared KB. ``DELETE /api/admin/themes/{number}`` deletes the theme without deleting any knowledge base."""
        principal = request_principal(request)
        if request.method == "DELETE":
            def _delete_work() -> JSONResponse:
                conn = dbm.connect_existing(s.db_file)
                try:
                    theme = _admin_theme_of_path(conn, request)
                    deleted = themes_store.delete_theme(conn, int(theme["id"]))
                    conn.commit()
                finally:
                    conn.close()
                deleted_info = {
                    "number": ids.format_public_id(int(deleted["number"])),
                    "label": deleted["label"],
                    "knowledge_type": deleted["knowledge_type"],
                    "state": deleted["state"],
                }
                if principal.account_id is not None:
                    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(s.data_dir))
                    try:
                        auth_db.record_admin_audit(auth_conn, actor_account_id=int(principal.account_id), action="theme_delete", detail={"theme_number": deleted_info["number"], "label": deleted_info["label"], "knowledge_type": deleted_info["knowledge_type"], "state": deleted_info["state"]})
                    finally:
                        auth_conn.close()
                return JSONResponse({"ok": True, "deleted": deleted_info})

            return await asyncio.to_thread(_delete_work)

        body = await _json_object(request)
        origin = _public_origin(request)

        def _work() -> JSONResponse:
            conn = dbm.connect_existing(s.db_file)
            try:
                theme = _admin_theme_of_path(conn, request)
                changes: dict[str, Any] = {}
                if "label" in body:
                    if not isinstance(body["label"], str) or not body["label"].strip():
                        return JSONResponse({"error": "label_invalid"}, status_code=400)
                    changes.update({"label": body["label"].strip(), "label_locked": 1})
                if "label_locked" in body:
                    if not isinstance(body["label_locked"], bool):
                        return JSONResponse({"error": "label_locked_invalid"}, status_code=400)
                    changes["label_locked"] = 1 if body["label_locked"] else 0
                canonical_kb_changed = "canonical_kb_number" in body
                canonical_kb_out: str | None = None
                if canonical_kb_changed:
                    if theme["state"] == "merged":
                        return JSONResponse({"error": "theme_merged"}, status_code=409)
                    raw_canon = body["canonical_kb_number"]
                    if raw_canon is None:
                        changes["canonical_kb_id"] = None
                        canonical_kb_out = None
                    else:
                        if not isinstance(raw_canon, str):
                            return JSONResponse({"error": "invalid_canonical_kb"}, status_code=400)
                        cleaned_canon = raw_canon.strip()
                        if not cleaned_canon or not (cleaned_canon.isascii() and cleaned_canon.isdigit()) or cleaned_canon[0] == "0":
                            return JSONResponse({"error": "invalid_canonical_kb"}, status_code=400)
                        try:
                            parsed_num = ids.parse_public_id(cleaned_canon)
                        except ValueError:
                            return JSONResponse({"error": "invalid_canonical_kb"}, status_code=400)
                        if parsed_num < ids.MIN_CURRENT_NUMBER:
                            return JSONResponse({"error": "invalid_canonical_kb"}, status_code=400)
                        try:
                            target_kb = theme_mgr.get_kb_by_reference(cleaned_canon)
                        except KnowledgeBaseNotFound:
                            return JSONResponse({"error": "kb_not_found"}, status_code=404)
                        if not target_kb.is_shared:
                            return JSONResponse({"error": "invalid_canonical_kb"}, status_code=400)
                        kb_wv = themes_store.knowledge_type_for_themes(conn, target_kb.id)
                        if kb_wv != theme["knowledge_type"]:
                            return JSONResponse({"error": "canonical_kb_worldview_mismatch"}, status_code=422)
                        changes["canonical_kb_id"] = int(target_kb.id)
                        canonical_kb_out = ids.format_public_id(target_kb.number) if target_kb.number is not None else cleaned_canon
                if not changes:
                    return JSONResponse({"error": "label_required"}, status_code=400)
                themes_store.update_theme(conn, int(theme["id"]), **changes)
                conn.commit()
                theme_view = _theme_view(conn, themes_store.get_theme(conn, int(theme["id"])) or theme, origin=origin, admin=True)
            finally:
                conn.close()
            if canonical_kb_changed and principal.account_id is not None:
                auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(s.data_dir))
                try:
                    auth_db.record_admin_audit(auth_conn, actor_account_id=int(principal.account_id), action="theme_canonical_kb", detail={"theme_number": ids.format_public_id(int(theme["number"])), "canonical_kb_number": canonical_kb_out})
                finally:
                    auth_conn.close()
            payload: dict[str, Any] = {"ok": True, "theme": theme_view}
            if canonical_kb_changed:
                payload["canonical_kb_number"] = theme_view.get("canonical_kb_number")
            return JSONResponse(payload)

        return await asyncio.to_thread(_work)

    async def admin_theme_member_route(request: Request) -> JSONResponse:
        """``PUT /api/admin/themes/{number}/knowledge-bases/{kb}`` with ``{"membership": "pinned" | "excluded" | "computed"}`` (design Section 8.3): pin a knowledge base to the theme, exclude it from the theme, or give the decision back to the judgement."""
        body = await _json_object(request)
        membership = body.get("membership")
        if membership not in ("pinned", "excluded", "computed"):
            raise HTTPException(status_code=400, detail="membership_invalid")
        origin = _public_origin(request)
        try:
            kb = theme_mgr.get_kb_by_reference(request.path_params.get("kb"))
        except KnowledgeBaseNotFound:
            raise HTTPException(status_code=404, detail="theme not found") from None

        def _work() -> JSONResponse:
            conn = dbm.connect_existing(s.db_file)
            try:
                theme = _admin_theme_of_path(conn, request)
                if theme["state"] == "merged":
                    return JSONResponse({"error": "theme_merged"}, status_code=409)
                if membership == "pinned" and not themes_store.fits_theme(conn, kb.id, theme["knowledge_type"]):
                    # A theme has one knowledge type (CT18). A personal knowledge base has no knowledge type and fits a theme of each type (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 10).
                    return JSONResponse({"error": "knowledge_type_mismatch"}, status_code=409)
                themes_store.set_admin_member(conn, theme_id=int(theme["id"]), kb_id=kb.id, pinned=membership == "pinned", excluded=membership == "excluded")
                if membership == "pinned":
                    themes_store.update_theme(conn, int(theme["id"]), state="active")
                conn.commit()
                return JSONResponse({"ok": True, "theme": _theme_view(conn, themes_store.get_theme(conn, int(theme["id"])) or theme, origin=origin, admin=True)})
            finally:
                conn.close()

        return await asyncio.to_thread(_work)

    async def admin_theme_remote_member_route(request: Request) -> JSONResponse:
        """``PUT /api/admin/themes/{number}/remote-knowledge-bases/{remote_id}`` with ``{"membership": "pinned" | "excluded" | "computed"}``: the adjustments of ``admin_theme_member_route`` for a shared knowledge base of another server (KNOWLEDGE_FEDERATION_DESIGN.md Section 8.2). ``remote_id`` is the number of the record in the store of remote knowledge bases (``remote_id`` of the theme view). The adjustment changes only this server (Section 6.4 rule 3)."""
        body = await _json_object(request)
        membership = body.get("membership")
        if membership not in ("pinned", "excluded", "computed"):
            raise HTTPException(status_code=400, detail="membership_invalid")
        origin = _public_origin(request)
        raw_id = str(request.path_params.get("remote_id") or "")
        if not (raw_id.isascii() and raw_id.isdigit() and raw_id[0] != "0" and len(raw_id) <= 18):
            raise HTTPException(status_code=404, detail="theme not found")

        def _work() -> JSONResponse:
            conn = dbm.connect_existing(s.db_file)
            try:
                theme = _admin_theme_of_path(conn, request)
                remote = remote_kbs.get(conn, int(raw_id))
                if remote is None or federation_store.blocking_domain(conn, remote.domain) is not None:
                    raise HTTPException(status_code=404, detail="theme not found")
                if theme["state"] == "merged":
                    return JSONResponse({"error": "theme_merged"}, status_code=409)
                if membership == "pinned" and remote.knowledge_type != theme["knowledge_type"]:
                    # A theme has one knowledge type (CT18).
                    return JSONResponse({"error": "knowledge_type_mismatch"}, status_code=409)
                themes_store.set_admin_remote_member(conn, theme_id=int(theme["id"]), remote_kb_id=remote.id, pinned=membership == "pinned", excluded=membership == "excluded")
                if membership == "pinned":
                    themes_store.update_theme(conn, int(theme["id"]), state="active")
                conn.commit()
                return JSONResponse({"ok": True, "theme": _theme_view(conn, themes_store.get_theme(conn, int(theme["id"])) or theme, origin=origin, admin=True)})
            finally:
                conn.close()

        return await asyncio.to_thread(_work)

    async def admin_theme_merge_route(request: Request) -> JSONResponse:
        """``POST /api/admin/themes/{number}/merge`` with ``{"into": "<number>"}`` (design Section 8.3): the theme gets the state ``merged``, its members are pinned to the other theme, and its page gives 308 to the other theme."""
        body = await _json_object(request)
        origin = _public_origin(request)

        def _work() -> JSONResponse:
            conn = dbm.connect_existing(s.db_file)
            try:
                source = _admin_theme_of_path(conn, request)
                try:
                    target = themes_store.get_theme_by_number(conn, ids.parse_public_id(str(body.get("into") or "")))
                except ValueError:
                    target = None
                if target is None:
                    return JSONResponse({"error": "into_invalid"}, status_code=400)
                try:
                    themes_store.merge_themes(conn, source_id=int(source["id"]), target_id=int(target["id"]))
                except ValueError as exc:
                    conn.rollback()
                    return JSONResponse({"error": str(exc)}, status_code=409)
                conn.commit()
                return JSONResponse({"ok": True, "theme": _theme_view(conn, themes_store.get_theme(conn, int(target["id"])) or target, origin=origin, admin=True)})
            finally:
                conn.close()

        return await asyncio.to_thread(_work)

    def _resolve_onestop_target_kb(request: Request, body: dict[str, Any]) -> KnowledgeBaseInfo | None:
        """Resolve and authorize an optional one-stop ingest target shared KB upfront (fail closed before personal ingest)."""
        raw_target = body.get("target_kb_number") if body.get("target_kb_number") is not None else body.get("target_kb")
        if raw_target is None:
            return None
        target_str = str(raw_target).strip()
        if not target_str:
            return None
        try:
            target_kb = theme_mgr.get_kb_by_reference(target_str)
        except KnowledgeBaseNotFound:
            raise HTTPException(status_code=404, detail="kb_not_found")
        if not target_kb.is_shared:
            raise HTTPException(status_code=400, detail="invalid_target_kb")
        if target_kb.state == "archived":
            raise HTTPException(status_code=403, detail="kb_archived")
        _require_kb(request, target_kb, "contribute_direct")
        return target_kb

    def _apply_onestop_contribution(
        *,
        personal_kb: KnowledgeBaseInfo,
        target_kb: KnowledgeBaseInfo,
        report: Any,
        extraction_mode: str,
        account_id: int,
        is_reviewer: bool,
        is_admin: bool,
    ) -> dict[str, Any]:
        """Contribute an ingested personal document to ``target_kb`` (or mark pending for staged client extraction). Never fails the personal ingest."""
        target_num = ids.format_public_id(int(target_kb.number)) if target_kb.number is not None else None
        out: dict[str, Any] = {
            "contribution_number": None,
            "contribution_state": None,
            "contribution_kb_number": target_num,
            "contribution_error": None,
            # The counts of the firewall of the copy (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 9): the statements that went into the target and the fictional statements that stayed out. None when no contribution was made.
            "contribution_kept_statements": None,
            "contribution_dropped_statements": None,
        }
        doc_id = str(getattr(report, "document_id", None) or "").strip()
        if not doc_id or getattr(report, "error", None):
            return out
        if extraction_mode == "client":
            conn = dbm.connect_existing(s.db_file)
            try:
                row = dbm.get_document_row(conn, doc_id, kb_id=personal_kb.id)
                if row is not None and target_num is not None:
                    raw_meta = row["meta"] if "meta" in row.keys() else "{}"
                    try:
                        meta = json.loads(raw_meta) if isinstance(raw_meta, str) and raw_meta.strip() else {}
                    except Exception:  # noqa: BLE001
                        meta = {}
                    if not isinstance(meta, dict):
                        meta = {}
                    meta["pending_target_kb_number"] = target_num
                    conn.execute("UPDATE documents SET meta=? WHERE id=? AND kb_id=?", (json.dumps(meta, ensure_ascii=False), doc_id, personal_kb.id))
                    conn.commit()
                    out["contribution_state"] = "staged"
            finally:
                conn.close()
            return out
        conn = dbm.connect_existing(s.db_file)
        public_id: int | None = None
        created_row: dict[str, Any] | None = None
        try:
            try:
                approved, pending = contributions.direct_mode(conn, kb_id=target_kb.id, account_id=account_id, is_reviewer=is_reviewer, is_admin=is_admin)
                contributions.check_onestop_target_worldview(conn, source_kb_id=personal_kb.id, source_document_id=doc_id, target_kb_id=target_kb.id)
                created_row = contributions.contribute_direct(conn, kb_id=target_kb.id, source_kb_id=personal_kb.id, source_document_id=doc_id, contributor_account_id=account_id, approved=approved, pending=pending)
            except contributions.ContributionError as exc:
                conn.rollback()
                out["contribution_error"] = str(exc.code)
                return out
            conn.commit()
            public_id = int(created_row["public_id"])
            out["contribution_kept_statements"] = int(created_row["kept_statements"])
            out["contribution_dropped_statements"] = int(created_row["dropped_statements"])
        finally:
            conn.close()
        _run_merge_jobs_of(target_kb)
        rconn = dbm.connect_existing(s.db_file, readonly=True)
        try:
            latest = kb_collab.get_contribution(rconn, public_id) if public_id is not None else None
            effective = latest or created_row
            if effective is not None:
                out["contribution_number"] = ids.format_public_id(int(effective["public_id"]))
                out["contribution_state"] = str(effective["state"])
        finally:
            rconn.close()
        return out

    def _client_ingest_rate_response(principal: Principal) -> JSONResponse | None:
        if principal.account_id is None:
            return None
        from .extraction_rate_limit import check_extraction_rate

        limited = check_extraction_rate("stage", principal, db_file=s.db_file)
        if limited is None:
            return None
        return JSONResponse(limited.to_dict(), status_code=429, headers={"Retry-After": str(limited.retry_after_seconds)})

    async def do_ingest(request: Request) -> JSONResponse:
        body = await _read_large_json_object(request, max_bytes=INGEST_REQUEST_MAX_BYTES)
        theme, theme_settings, theme_svc = _get_personal_kb_ctx(request)
        principal = request_principal(request)
        target_kb = _resolve_onestop_target_kb(request, body)
        target_is_reviewer = (_kb_decide(request, target_kb, "review") == "allow") if target_kb is not None else False
        scope = request_auth_scope(request)
        payload = str(body.get("payload") or "").strip()
        if not payload:
            raise HTTPException(status_code=400, detail="payload required")
        expand_max = body.get("expand_max")
        format_arg = str(body.get("format") or "").strip() or None
        # CT28: the focus is sealed. The parser still separates the payload from the text after a separator; the text is ignored.
        from ..telegram.bot import parse_message_focus

        payload, _sealed_focus = parse_message_focus(payload)

        extraction_mode = await _request_extraction_mode(request, body)
        if extraction_mode == "client":
            rate_resp = _client_ingest_rate_response(principal)
            if rate_resp is not None:
                return rate_resp
        renditions = _request_renditions(body)
        async_renditions = bool(body.get("async_renditions", False))
        full_content = bool(body["full_content"]) if "full_content" in body else (bool(body["no_truncate"]) if "no_truncate" in body else True)
        effort = _validate_request_effort(theme_svc, theme_settings, str(body.get("effort") or "").strip() or None)

        ingest_kwargs: dict[str, Any] = {
            "source": "api",
            "expand_max": expand_max,
            "extraction_mode": extraction_mode,
            "full_content": full_content,
        }
        if effort is not None:
            ingest_kwargs["effort"] = effort
        if format_arg is not None:
            ingest_kwargs["format"] = format_arg
        if renditions:
            ingest_kwargs["requested_renditions"] = renditions

        def _ingest_with_renditions() -> tuple[Any, list[dict[str, Any]], dict[str, Any]]:
            from ..ingest.renditions import enqueue_ingest_renditions, run_ingest_renditions

            rep = theme_svc.ingest(payload, **ingest_kwargs)
            if async_renditions:
                rd_list = enqueue_ingest_renditions(
                    kb_settings=theme_settings,
                    db_file=theme_settings.db_file,
                    kb_id=theme.id,
                    report=rep,
                    templates=renditions,
                    extraction_mode=extraction_mode,
                    effort=effort,
                    source="web",
                )
            else:
                rd_list = run_ingest_renditions(kb_svc=theme_svc, db_file=theme_settings.db_file, kb_id=theme.id, report=rep, templates=renditions, extraction_mode=extraction_mode, effort=effort)
            contrib_meta: dict[str, Any] = {}
            if target_kb is not None and principal.account_id is not None:
                contrib_meta = _apply_onestop_contribution(
                    personal_kb=theme,
                    target_kb=target_kb,
                    report=rep,
                    extraction_mode=extraction_mode,
                    account_id=int(principal.account_id),
                    is_reviewer=target_is_reviewer,
                    is_admin=principal.server_role == "admin",
                )
            return rep, rd_list, contrib_meta

        try:
            report, rendition_items, contrib_meta = await _run_expensive(_ingest_with_renditions)
        except (HTTPException, policy.ProviderPolicyError):
            raise
        except Exception as exc:  # noqa: BLE001
            # 원본은 raw_inbox에 남아 replay-failed로 복구할 수 있다.
            _log_operation_failure(request, "ingest", exc)
            return JSONResponse(
                {"error": "ingest failed", "ok": False},
                status_code=500,
            )
        rep_dict = report_to_dict(report)
        rep_dict["kb_id"] = theme.id
        rep_dict["theme_label"] = theme.label
        rep_dict["renditions"] = rendition_items
        if contrib_meta:
            rep_dict.update(contrib_meta)
        return JSONResponse(rep_dict)

    async def federation_timeline_ingest_route(request: Request) -> JSONResponse:
        """``POST /api/federation/timeline/{item_id}/ingest`` (FEDERATION_REMOTE_READING_DESIGN.md Section 4.4, unit FP4-5).

        Start the existing URL ingest for one item of the timeline of the caller, into a theme of the caller. The item stays in the timeline and gets the link to the new document (P2). Collection is not ingestion: only this action of the owner brings a received post into a theme.
        """
        from ..store import client_db
        from ..store import federation_client as federation_client_store
        from ..store import feeds as feeds_store

        principal = request_principal(request)
        if principal.scope != "owner" or principal.account_id is None:
            raise HTTPException(status_code=404, detail="Not Found")
        account_id = principal.account_id
        raw_id = request.path_params["item_id"]
        if not (raw_id.isascii() and raw_id.isdigit() and raw_id[0] != "0" and len(raw_id) <= 18):
            return JSONResponse({"error": "item_not_found"}, status_code=404)
        body = await _json_object(request)
        # Ingest writes only to the personal knowledge base of the caller (design Section 5.2 rule 3). A ``theme`` or ``kb_id`` field is ignored.
        theme, _, theme_svc = _get_personal_kb_ctx(request)
        # The owner must be able to write to the theme: the theme is of the account of the caller.
        if getattr(theme, "account_id", None) is not None and theme.account_id != account_id:
            raise HTTPException(status_code=404, detail="theme not found")
        client_path = client_db.client_db_path(s.db_file)

        def _load() -> Any:
            client = client_db.connect_client_existing(client_path, readonly=True)
            try:
                return federation_client_store.get_timeline_item(client, account_id, int(raw_id))
            finally:
                client.close()

        item = await asyncio.to_thread(_load)
        if item is None:
            return JSONResponse({"error": "item_not_found"}, status_code=404)
        extraction_mode = await _request_extraction_mode(request, body)
        ingest_kwargs: dict[str, Any] = {"source": "federation", "extraction_mode": extraction_mode}
        try:
            report = await _run_expensive(theme_svc.ingest, item.url or item.object_iri, **ingest_kwargs)
        except (HTTPException, policy.ProviderPolicyError):
            raise
        except Exception as exc:  # noqa: BLE001
            _log_operation_failure(request, "federation_timeline_ingest", exc)
            return JSONResponse({"error": "ingest failed", "ok": False}, status_code=500)
        rep_dict = report_to_dict(report)
        rep_dict["kb_id"] = theme.id
        rep_dict["theme_label"] = theme.label
        document_id = getattr(report, "document_id", None)
        if document_id and not getattr(report, "error", None):

            def _link() -> None:
                client = client_db.connect_client_existing(client_path)
                try:
                    federation_client_store.link_timeline_item(client, account_id, item.id, kb_id=theme.id, doc_id=str(document_id))
                    # Merge by URL (unit FP4-F3): a feed item with the address of this post gets the link too.
                    feeds_store.link_by_url(client, account_id, [item.url, item.object_iri], kb_id=theme.id, doc_id=str(document_id), timeline=False)
                    client.commit()
                finally:
                    client.close()

            await asyncio.to_thread(_link)
            rep_dict["linked"] = {"kb_id": theme.id, "document_id": str(document_id)}
        else:
            rep_dict["linked"] = None
        return JSONResponse(rep_dict)

    async def feed_item_ingest_route(request: Request) -> JSONResponse:
        """``POST /api/feeds/items/{item_id}/ingest`` (FEDERATION_REMOTE_READING_DESIGN.md Sections 1.3 rule 7 and 4.4, unit FP4-F3).

        Start the existing URL ingest for one feed item of the caller, into a theme of the caller. The rules are those of ``federation_timeline_ingest_route``. The route works in single mode and in network mode. The item stays in the feed and gets the link to the new document; a timeline item with the same address gets the link too (merge by URL).
        """
        from ..store import client_db
        from ..store import feeds as feeds_store

        principal = request_principal(request)
        if principal.scope != "owner" or principal.account_id is None:
            raise HTTPException(status_code=404, detail="Not Found")
        account_id = principal.account_id
        raw_id = request.path_params["item_id"]
        if not (raw_id.isascii() and raw_id.isdigit() and raw_id[0] != "0" and len(raw_id) <= 18):
            return JSONResponse({"error": "item_not_found"}, status_code=404)
        body = await _json_object(request)
        # Ingest writes only to the personal knowledge base of the caller (design Section 5.2 rule 3). A ``theme`` or ``kb_id`` field is ignored.
        theme, _, theme_svc = _get_personal_kb_ctx(request)
        if getattr(theme, "account_id", None) is not None and theme.account_id != account_id:
            raise HTTPException(status_code=404, detail="theme not found")
        client_path = client_db.client_db_path(s.db_file)

        def _load() -> Any:
            client = client_db.connect_client_existing(client_path, readonly=True)
            try:
                return feeds_store.get_item(client, account_id, int(raw_id))
            finally:
                client.close()

        item = await asyncio.to_thread(_load)
        if item is None:
            return JSONResponse({"error": "item_not_found"}, status_code=404)
        # The URL ingest needs an address. An item without a link stays in the feed only.
        if not item["url"]:
            return JSONResponse({"error": "item_without_url"}, status_code=409)
        extraction_mode = await _request_extraction_mode(request, body)
        ingest_kwargs: dict[str, Any] = {"source": "feed", "extraction_mode": extraction_mode}
        try:
            report = await _run_expensive(theme_svc.ingest, item["url"], **ingest_kwargs)
        except (HTTPException, policy.ProviderPolicyError):
            raise
        except Exception as exc:  # noqa: BLE001
            _log_operation_failure(request, "feed_item_ingest", exc)
            return JSONResponse({"error": "ingest failed", "ok": False}, status_code=500)
        rep_dict = report_to_dict(report)
        rep_dict["kb_id"] = theme.id
        rep_dict["theme_label"] = theme.label
        document_id = getattr(report, "document_id", None)
        if document_id and not getattr(report, "error", None):

            def _link() -> None:
                client = client_db.connect_client_existing(client_path)
                try:
                    feeds_store.link_item(client, account_id, item["id"], kb_id=theme.id, doc_id=str(document_id))
                    feeds_store.link_by_url(client, account_id, [item["url"]], kb_id=theme.id, doc_id=str(document_id), timeline=True)
                    client.commit()
                finally:
                    client.close()

            await asyncio.to_thread(_link)
            rep_dict["linked"] = {"kb_id": theme.id, "document_id": str(document_id)}
        else:
            rep_dict["linked"] = None
        return JSONResponse(rep_dict)

    async def do_reingest(request: Request) -> JSONResponse:
        body = await _read_large_json_object(request, max_bytes=INGEST_REQUEST_MAX_BYTES)
        # Re-ingest and regenerate extract with the server API (AED4-rev); an agent plugin re-opens a document with ``extract_stage(document_id=..., force=True)``.
        await _refuse_server_api_for_agent_plugin(request)
        theme, theme_settings, theme_svc = _get_theme_ctx(request, body)
        scope = request_auth_scope(request)
        target = str(body.get("target") or body.get("payload") or body.get("id") or body.get("doc_id") or "").strip()
        if not target:
            raise HTTPException(status_code=400, detail="target or payload required")
        expand_max = body.get("expand_max")
        format_arg = str(body.get("format") or "").strip() or None

        full_content = bool(body["full_content"]) if "full_content" in body else (bool(body["no_truncate"]) if "no_truncate" in body else True)
        effort = _validate_request_effort(theme_svc, theme_settings, str(body.get("effort") or "").strip() or None)
        untombstone = bool(body.get("untombstone", False))

        if untombstone:
            def _lift():
                conn = dbm.connect_existing(theme_settings.db_file)
                try:
                    return dbm.remove_tombstones(conn, target=target, kb_id=theme.id)
                finally:
                    conn.close()
            await asyncio.to_thread(_lift)

        def _run() -> Any:
            conn = dbm.connect_existing(theme_settings.db_file)
            try:
                matched = dbm.resolve_document_targets(conn, target=target, kb_id=theme.id)
            finally:
                conn.close()

            if matched:
                t_doc = matched[0]
                res = theme_svc.regenerate_components(
                    doc_id=t_doc["id"],
                    refetch=not full_content,
                    refetch_full=full_content,
                    all_components=True,
                    force=True,
                    effort=effort,
                    format=format_arg,
                )
                t_info = res.get("targets", [{}])[0] if res.get("targets") else {}
                return {
                    "document_id": t_doc["id"],
                    "title": t_info.get("title") or t_doc.get("title") or target,
                    "updated": True,
                    "duplicate": False,
                    "summary": t_info.get("new_summary") or "",
                    "entities_created": t_info.get("entities_created", 0),
                    "entities_linked": t_info.get("entities_linked", 0),
                    "relations_added": t_info.get("relations_added", 0),
                    "full_content": full_content,
                    "effort": effort,
                    "kb_id": theme.id,
                    "theme_label": theme.label,
                }
            else:
                ingest_kwargs: dict[str, Any] = {
                    "source": "api-reingest",
                    "expand_max": expand_max,
                    "extraction_mode": "provider",
                    "full_content": full_content,
                }
                if effort is not None:
                    ingest_kwargs["effort"] = effort
                if format_arg is not None:
                    ingest_kwargs["format"] = format_arg
                rep = theme_svc.ingest(target, **ingest_kwargs)
                rep_dict = report_to_dict(rep)
                rep_dict["kb_id"] = theme.id
                rep_dict["theme_label"] = theme.label
                return rep_dict

        try:
            result = await _run_expensive(_run)
            return JSONResponse(result)
        except (HTTPException, policy.ProviderPolicyError):
            raise
        except Exception as exc:  # noqa: BLE001
            _log_operation_failure(request, "reingest", exc)
            return JSONResponse(_failure_result(exc, "reingest"), status_code=500)

    async def do_regenerate(request: Request) -> JSONResponse:
        body = await _json_object(request)
        # Re-ingest and regenerate extract with the server API (AED4-rev); an agent plugin re-opens a document with ``extract_stage(document_id=..., force=True)``.
        await _refuse_server_api_for_agent_plugin(request)
        theme, theme_settings, theme_svc = _get_theme_ctx(request, body)
        scope = request_auth_scope(request)
        target = str(body.get("target") or body.get("payload") or body.get("id") or body.get("doc_id") or "").strip()
        doc_id = str(body.get("doc_id") or "").strip() or None
        token = str(body.get("token") or "").strip() or None
        if not target and not doc_id and not token:
            raise HTTPException(status_code=400, detail="target, doc_id, or token required")

        component = str(body.get("component") or "").strip().lower()
        all_comp = False
        summary = False
        detail = False
        graph = False
        if component in ("all", ""):
            all_comp = True
        elif component in ("detail", "format"):
            detail = True
        elif component == "summary":
            summary = True
        elif component == "graph":
            graph = True

        if body.get("all") or body.get("all_components"):
            all_comp = True
            summary = detail = graph = False
        elif body.get("detail"):
            detail = True
            all_comp = summary = graph = False
        elif body.get("summary"):
            summary = True
            all_comp = detail = graph = False
        elif body.get("graph"):
            graph = True
            all_comp = summary = detail = False

        dry_run = bool(body.get("dry_run", False))
        force = not dry_run
        refetch = bool(body.get("refetch", False))
        refetch_full = bool(body["refetch_full"]) if "refetch_full" in body else refetch
        effort = _validate_request_effort(theme_svc, theme_settings, str(body.get("effort") or "").strip() or None)
        format_arg = str(body.get("format") or "").strip() or None
        renditions = _regenerate_renditions(body, body_regenerated=bool(detail or graph or all_comp or refetch or refetch_full), full_extraction=bool(graph or all_comp or refetch or refetch_full), refetch=bool(refetch or refetch_full))

        def _run() -> Any:
            res = theme_svc.regenerate_components(
                target=target or None,
                doc_id=doc_id,
                token=token,
                summary=summary,
                detail=detail,
                graph=graph,
                all_components=all_comp,
                refetch=refetch,
                refetch_full=refetch_full,
                force=force,
                effort=effort,
                format=format_arg,
                renditions=renditions,
            )
            if isinstance(res, dict) and theme.id != 0:
                res["kb_id"] = theme.id
                res["theme_label"] = theme.label
            return res

        try:
            result = await _run_expensive(_run)
            return JSONResponse(result)
        except (HTTPException, policy.ProviderPolicyError):
            raise
        except Exception as exc:  # noqa: BLE001
            _log_operation_failure(request, "regenerate", exc)
            return JSONResponse(_failure_result(exc, "regenerate"), status_code=500)

    async def do_search(request: Request) -> JSONResponse:
        body = await _json_object(request)
        theme, theme_settings, theme_svc = _get_theme_ctx(request, body)
        query = str(body.get("query") or "").strip()
        if not query:
            raise HTTPException(status_code=400, detail="query required")
        if len(query) > _MAX_SEARCH_QUERY_LENGTH:
            raise HTTPException(status_code=400, detail="query is too long")
        try:
            limit = int(body.get("limit", 8))
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail="limit must be an integer") from exc
        scope = request_auth_scope(request)
        principal = request_principal(request)
        is_cross_account = (
            principal.account_id is not None
            and getattr(theme, "account_id", None) is not None
            and principal.account_id != theme.account_id
        ) or (theme.is_shared and _kb_decide(request, theme, "review") != "allow")
        include_hidden = (scope != "anonymous") and not is_cross_account
        requested_mode = str(body.get("mode") or "").strip().lower()
        if scope == "anonymous" or is_cross_account:
            mode = "fts"
            limit = max(1, min(_MAX_ANONYMOUS_SEARCH_RESULTS, limit))
            summarize = False
            runner = _run_anonymous_search
        elif scope in {"owner", "write", "readonly"}:
            if requested_mode == "fts":
                mode = "fts"
                limit = max(1, min(_MAX_SEARCH_RESULTS, limit))
                summarize = False
                runner = _run_anonymous_search
            elif requested_mode in {"", "hybrid", "semantic"}:
                mode = "hybrid"
                limit = max(1, min(_MAX_SEARCH_RESULTS, limit))
                summarize = scope == "owner" and bool(body.get("summarize", True))
                runner = _run_expensive
            else:
                raise HTTPException(
                    status_code=400,
                    detail=f"unsupported search mode: {requested_mode}",
                )
        else:
            raise HTTPException(status_code=401, detail="authentication required")

        raw_as_of = body.get("as_of")
        try:
            norm_as_of = normalize_utc_instant(raw_as_of, field="as_of") if raw_as_of is not None else None
        except TemporalValidationError as exc:
            return JSONResponse({"error": "invalid_temporal_interval", "message": str(exc)}, status_code=422)
        include_inferred = bool(body.get("include_inferred", True))
        search_kwargs: dict[str, Any] = {
            "limit": limit,
            "summarize": summarize,
            "mode": mode,
        }
        if norm_as_of is None and include_inferred:
            result = await runner(
                theme_svc.search,
                query,
                include_hidden=include_hidden,
                **search_kwargs,
            )
        else:
            from ..extract.provider import _accepts_kwarg
            from ..retrieval.query import search as _retrieval_search
            from ..store.vectors import make_vector_store

            if _accepts_kwarg(theme_svc.search, "as_of"):
                result = await runner(
                    theme_svc.search,
                    query,
                    include_hidden=include_hidden,
                    as_of=norm_as_of,
                    include_inferred=include_inferred,
                    **search_kwargs,
                )
            else:
                def _temporal_legacy_search() -> Any:
                    conn = dbm.connect_existing(theme_settings.db_file, readonly=True)
                    try:
                        if mode == "fts":
                            return _retrieval_search(conn, None, None, query, limit=limit, summarize=False, mode="fts", include_hidden=include_hidden, kb_id=theme.id, as_of=norm_as_of, include_inferred=include_inferred)
                        vstore = make_vector_store(conn, "brute", kb_id=theme.id)
                        extra_kwargs: dict[str, Any] = {}
                        if _accepts_kwarg(_retrieval_search, "embed_provider"):
                            extra_kwargs["embed_provider"] = getattr(theme_svc, "embed_provider", None)
                        return _retrieval_search(conn, vstore, getattr(theme_svc, "provider", None), query, limit=limit, summarize=summarize, mode="hybrid", include_hidden=include_hidden, kb_id=theme.id, as_of=norm_as_of, include_inferred=include_inferred, **extra_kwargs)
                    finally:
                        conn.close()

                result = await runner(_temporal_legacy_search)
        return JSONResponse(
            {
                "query": result.query,
                "mode": mode,
                "answer": result.answer,
                "kb_id": theme.id,
                "theme_label": theme.label,
                "hits": [
                    {
                        "id": hit.entity.id,
                        "type": hit.entity.type,
                        "name": display_label(hit.entity.name, hit.entity.aliases, principal.entity_language),
                        "via": hit.via,
                        "score": hit.score,
                    }
                    for hit in result.hits
                ],
            }
        )

    async def graph_data(request: Request) -> Response:
        try:
            ns = request_namespace(request)
        except Exception:
            ns = None
        is_theme_ws = ns is not None and ns.account_id is None and ns.pinned_kb_id is None and ns.prefix.startswith("/themes/")
        if is_theme_ws:
            return PlainTextResponse("Not Found", status_code=404)
        from ..store.queries import graph_json

        theme, theme_settings = _get_theme_settings(request)
        include_hidden = _sees_hidden(request, theme)
        raw_inf = (request.query_params.get("include_inferred") or "").strip().lower()
        include_inferred = raw_inf not in ("false", "0", "no")
        raw_as_of = request.query_params.get("as_of")
        try:
            as_of = normalize_utc_instant(raw_as_of, field="as_of") if raw_as_of is not None else None
        except TemporalValidationError as exc:
            return JSONResponse({"error": "invalid_temporal_interval", "message": str(exc)}, status_code=422)

        can_edit_worldview = _can_edit_worldview(request, theme)
        lang_kwargs = _entity_language_kwargs(request)
        entity_language = lang_kwargs.get("entity_language")
        locale = get_locale()
        # Read the DB change token before checking cache or querying DB; two-tier revalidation keeps cached bytes across non-graph writes.
        db_token = dbm.db_change_token(theme_settings.db_file)
        body_key = (
            "graph_data",
            str(theme_settings.db_file),
            theme.id,
            theme.label,
            include_hidden,
            entity_language,
            include_inferred,
            as_of,
            can_edit_worldview,
            locale,
        )
        body = graph_body_cache.peek(db_token, body_key)
        if body is not None:
            return Response(body, media_type="application/json")

        def _load() -> tuple[bytes, str | None]:
            conn = dbm.connect_existing(theme_settings.db_file, readonly=True)
            try:
                conn.execute("BEGIN")
                sec_token = dbm.graph_content_token_from_conn(conn, theme.id, include_layers=False)
                g = graph_json(conn, include_hidden=include_hidden, kb_id=theme.id, include_inferred=include_inferred, as_of=as_of, **lang_kwargs)
                g["kb_id"] = theme.id
                g["theme_label"] = theme.label
                g["can_edit_worldview"] = can_edit_worldview
                return bytes(JSONResponse(g).body), sec_token
            finally:
                try:
                    conn.rollback()
                except Exception:  # noqa: BLE001
                    pass
                conn.close()

        def _resolve_or_render() -> bytes:
            cached = graph_body_cache.get_or_revalidate(
                db_token,
                body_key,
                lambda: dbm.graph_content_token(theme_settings.db_file, theme.id, include_layers=False),
            )
            if cached is not None:
                return cached
            rendered, sec_token = _load()
            graph_body_cache.put(db_token, body_key, rendered, secondary_token=sec_token)
            return rendered

        body = await asyncio.to_thread(_resolve_or_render)
        return Response(body, media_type="application/json")

    def _public_page(request: Request, *, view: str, title: str, ref: str | None = None) -> Response:
        """The HTML form of a path that also has a JSON form. ``Vary`` keeps the two forms apart in a cache."""
        response = public_kb_routes.render_public_kb_page(request, view=view, title=title, ref=ref, ctx=account_routes.context)
        response.headers["Vary"] = "Cookie, Authorization, Sec-Fetch-Dest, Accept"
        return response

    async def _shared_kb_root(request: Request) -> Response | None:
        """``GET /kb/{number}/``: return ``{"knowledge_base": ...}`` for JSON requests, or ``None`` so ``workspace_ui`` renders the workspace home."""
        kb, _ = _get_theme_settings(request)
        wants_html = collections.wants_html(request)
        if not wants_html and "application/json" in request.headers.get("accept", "").lower():
            principal = request_principal(request)

            def _item() -> dict[str, Any]:
                role = None
                if principal.account_id is not None:
                    conn = dbm.connect_existing(s.db_file, readonly=True)
                    try:
                        role = kb_collab.account_memberships(conn, principal.account_id, state="active").get(kb.id)
                    finally:
                        conn.close()
                return _kb_collection_item(request, kb, role=role, origin=_public_origin(request), membership_state=_membership_states(principal.account_id).get(kb.id))

            return JSONResponse({"knowledge_base": await asyncio.to_thread(_item)}, headers={"Vary": "Cookie, Authorization, Sec-Fetch-Dest, Accept"})
        return None

    async def workspace_ui(request: Request) -> Response:
        setup_redirect = await account_routes.setup_redirect(request)
        if setup_redirect is not None:
            return setup_redirect
        try:
            ns = request_namespace(request)
        except Exception:
            ns = None

        if ns is not None and ns.mode == "single" and not ns.prefix:
            # KNOWLEDGE_FEDERATION_DESIGN.md Section 15 rules 2 and 3: single mode has no root page. The namespace middleware sends ``/`` to ``/@{username}/``; a request comes here only while the admin has no USERNAME (the first setup is not complete). The admin credential got ``/setup`` above; each other request gets this page. There is no other target.
            title = html.escape(_t("console.account_status.setup_required"))
            action_href = "/login"
            action_label = html.escape(_t("auth.login.title"))
            extra_links = f'<p><a href="{action_href}">{action_label}</a></p>'
            page = f'<!doctype html><html lang="{html.escape(get_locale())}"><head><meta charset="utf-8"><meta name="robots" content="noindex"><title>{title}</title></head><body data-setup-state="setup_required"><main><h1>{title}</h1>{extra_links}</main></body></html>'
            return HTMLResponse(page, status_code=503, headers={"Cache-Control": "no-store", "Retry-After": "3600"})

        if ns is not None and ns.account_id is None and ns.pinned_kb_id is None and ns.prefix.startswith("/themes/"):
            # ``/themes/{number}/``: the theme detail page; fixed workspace paths (``/documents*``, ``/entities*``) render the theme workspace.
            return await theme_page_route(request, int(ns.prefix[len("/themes/"):]), force_workspace=(request.url.path != "/"))

        if ns is not None and ns.account_id is None and ns.pinned_kb_id is not None and request.url.path == "/":
            kb_root = await _shared_kb_root(request)
            if kb_root is not None:
                return kb_root

        if ns is not None and ns.mode == "network" and not ns.via_prefix:
            params = request.query_params
            if params.get("pwa") == "1":
                qs = str(request.url.query) or "pwa=1"

                account_id = None
                try:
                    principal = request_principal(request)
                    account_id = principal.account_id
                except Exception:
                    pass
                if account_id is None:
                    try:
                        cookie_present, cookie_token = read_session_cookie(request.scope, secure_cookie=runtime_cfg.secure_cookie)
                        if cookie_present and cookie_token:
                            conn_s = dbm.connect_existing(s.db_file)
                            try:
                                binding = accounts_store.validate_session_binding(conn_s, cookie_token)
                                if binding is not None:
                                    account_id = binding.account_id
                            finally:
                                conn_s.close()
                    except Exception:
                        pass

                account = None
                if account_id is not None:
                    try:
                        acc = namespace_directory.account(account_id)
                        if acc.status in accounts_store.CREDENTIAL_ACCEPTING_STATUSES and acc.status == "active" and acc.username:
                            account = acc
                    except Exception:
                        pass

                if account is not None and account.username:
                    return RedirectResponse(f"/@{account.username}/?{qs}", status_code=302, headers={"Cache-Control": "no-store"})

                admin = None
                try:
                    adm = namespace_directory.admin()
                    if adm.status in accounts_store.CREDENTIAL_ACCEPTING_STATUSES and adm.status == "active" and adm.username:
                        personal_kb = (theme_mgr or get_kb_manager(s)).personal_kb_for(adm.id)
                        if getattr(personal_kb, "is_public", False):
                            admin = adm
                except Exception:
                    pass
                if admin is not None and admin.username:
                    return RedirectResponse(f"/@{admin.username}/?{qs}", status_code=302, headers={"Cache-Control": "no-store"})

                return RedirectResponse("/login", status_code=302, headers={"Cache-Control": "no-store"})

            return await public_directory_route(request, root_page=True)

        scope = request_auth_scope(request)
        principal = request_principal(request)
        if ns is not None and ns.pinned_kb_id is not None:
            if principal.account_id is not None:
                account_id = principal.account_id
                include_private = scope in {"owner", "write", "readonly"}
            else:
                account_id = 1
                include_private = False
        else:
            account_id = ns.account_id if (ns is not None and ns.account_id is not None) else 1
            if ns is not None and ns.mode == "network" and principal.account_id != account_id:
                visible_scope = "anonymous"
            else:
                visible_scope = scope
            include_private = visible_scope in {"owner", "write", "readonly"}
        theme = None

        try:
            theme, _ = _get_theme_settings(request)
        except HTTPException as exc:
            if exc.status_code == 404 and ns is not None and ns.account_id is not None and ns.pinned_kb_id is None and principal.account_id != ns.account_id:
                return await asyncio.to_thread(_render_private_profile_page, request, ns.account_id, ns.mode)
            raise
        except Exception:
            pass
        html_text = get_web_ui_renderer().render_workspace_html(
            s,
            include_private=include_private,
            kb=theme,
            host=request.headers.get("host"),
            request=request,
            account_id=account_id,
        )
        # The profile page of a federation actor points to the actor ID (Fedify sidecar design Section 5.1 rule 2). The path has no content negotiation.
        headers: dict[str, str] = {"Referrer-Policy": accounts_common.FORM_PAGE_REFERRER_POLICY}
        if ns is not None and ns.account_id is None and ns.pinned_kb_id is not None:
            headers["Vary"] = "Cookie, Authorization, Sec-Fetch-Dest, Accept"
        if ns is not None and ns.username is not None and ns.pinned_kb_id is None:
            actor_url, is_profile_public, field_urls = await asyncio.to_thread(_profile_actor_info, account_id)
            head_tags: list[str] = []
            if actor_url is not None:
                head_tags.append(f'<link rel="alternate" type="application/activity+json" href="{html.escape(actor_url, quote=True)}">')
                headers["Link"] = f'<{actor_url}>; rel="alternate"; type="application/activity+json"'
            for rel_url in field_urls:
                head_tags.append(f'<link rel="me" href="{html.escape(rel_url, quote=True)}">')
            if head_tags:
                html_text = html_text.replace("</head>", "\n".join(head_tags) + "\n</head>", 1)
            if ns.mode == "network" and not is_profile_public:
                html_text = html_text.replace('<meta name="robots" content="index, follow"/>', '<meta name="robots" content="noindex, nofollow"/>', 1)
                headers["X-Robots-Tag"] = "noindex, nofollow"
        return HTMLResponse(html_text, headers=headers)

    def _render_private_profile_page(request: Request, account_id: int, mode: str = "network") -> Response:
        """Render the HTTP 200 User Home page when an account's personal knowledge base is private to non-owners."""
        from ..i18n import browser_catalog_json

        conn = dbm.connect_existing(s.db_file, readonly=True)
        client_conn = _open_optional_client_readonly()
        try:
            try:
                account = accounts_store.AccountStore(conn).get(account_id)
            except accounts_store.AccountNotFound:
                return PlainTextResponse("Not Found", status_code=404)
            if account.status != "active" or not account.username:
                return PlainTextResponse("Not Found", status_code=404)
            runtime = WebRuntimeConfig.from_settings(s)
            personal_kb = _personal_kb_for_home(account_id)
            profile_data = user_home_mod.build_user_home_profile(
                conn,
                client_conn,
                account=account,
                personal_kb=personal_kb,
                origin=runtime.public_origin,
                handle_host=runtime.handle_host,
            )
            timeline_data = user_home_mod.build_user_home_timeline(
                conn,
                client_conn,
                account=account,
                origin=runtime.public_origin,
                limit=user_home_mod.TIMELINE_DEFAULT_LIMIT,
                kind="note",
                handle_host=runtime.handle_host,
                thread_prefix=request_namespace(request).prefix,
                frame_url_fn_factory=_opinion_frame_url_fn,
                # The first render of the page counts and shows the replies as for a reader that is not signed in (the severity ``limit``, FEDERATED_SERVER_MANAGEMENT_DESIGN.md Section 8.3).
                reader_account_id=None,
            )
        finally:
            if client_conn is not None:
                client_conn.close()
            conn.close()

        actor_url = f"{runtime.public_origin}/ap/actors/{account.public_id}"
        handle = f"@{account.username}@{runtime.handle_host}"
        display_name = account.display_name or account.username
        noindex = mode == "network" and not account.profile_public
        robots_meta = "noindex, nofollow" if noindex else "index, follow"
        _, _, nav_auth = _directory_viewer_nav(request, request_principal(request))
        locale = get_locale()
        catalog_json = browser_catalog_json(locale, scope="private_profile")
        i18n_html = f'<script id="claire-i18n-catalog" type="application/json">{catalog_json}</script><script src="/static/js/i18n.js"></script>'

        kb_sum = profile_data.get("kb_summary")
        if kb_sum is not None:
            kb_label = str(kb_sum["label"] or _t("home.kb_summary.title"))
            # The date of the last ingest is an instant in <time>: the browser shows the date of the reader (TIME_AND_LOG_UNIFICATION_DESIGN.md Section 3.6).
            from .accounts_routes.console_ui import time_html
            from ..i18n import interpolate

            last_ingest_html = time_html(float(kb_sum["last_ingest_at"]), "date") if kb_sum.get("last_ingest_at") is not None else html.escape(_t("home.kb_summary.none"))
            kb_stats_html = " · ".join(
                [
                    html.escape(_t("home.kb_summary.documents", count=kb_sum["documents"])),
                    html.escape(_t("home.kb_summary.entities", count=kb_sum["entities"])),
                    html.escape(_t("home.kb_summary.relations", count=kb_sum["relations"])),
                    interpolate(html.escape(_t("home.kb_summary.last_ingest")), {"time": last_ingest_html}),
                ]
            )
        else:
            kb_label = _t("home.kb_summary.title")
            kb_stats_html = ""

        from . import usercontent
        from ..translation.detect import normalize_bcp47

        ssr_items = timeline_data.get("items") or []
        if ssr_items:
            ssr_timeline_html = "".join(
                f'<article class="uh-post"><div class="uh-post-meta"><span class="uh-post-author">{html.escape(display_name)}</span><span>{html.escape(handle)}</span></div>'
                f'<div class="uh-post-body cb-prose" lang="{html.escape(normalize_bcp47(item.get("language")) or "", quote=True)}">{usercontent.mark_bare_url_links(item["content_html"])}</div></article>'
                for item in ssr_items
            )
        else:
            ssr_timeline_html = f'<div class="uh-tl-empty">{html.escape(_t("home.timeline.empty"))}</div>'

        actor_info = profile_data.get("actor") or {}
        avatar_meta = actor_info.get("avatar") if isinstance(actor_info, dict) else None
        header_meta = actor_info.get("header") if isinstance(actor_info, dict) else None
        avatar_initial_html = html.escape(display_name[:2])
        if isinstance(header_meta, dict) and header_meta.get("url"):
            card_banner_class = " has-banner"
            header_block = f'<div class="uh-profile-banner"><img src="{html.escape(str(header_meta["url"]), quote=True)}" alt="" loading="lazy" decoding="async" data-uh-banner-img></div>'
        else:
            card_banner_class = ""
            header_block = ""
        if isinstance(avatar_meta, dict) and avatar_meta.get("url"):
            avatar_block = (
                f'<div class="uh-avatar has-img" aria-hidden="true">'
                f'<img src="{html.escape(str(avatar_meta["url"]), quote=True)}" alt="" loading="lazy" decoding="async" data-uh-avatar-img>'
                f'<span class="uh-avatar-fallback" hidden>{avatar_initial_html}</span>'
                f'</div>'
            )
        else:
            avatar_block = f'<div class="uh-avatar" aria-hidden="true">{avatar_initial_html}</div>'

        actor_fields = actor_info.get("fields") if isinstance(actor_info, dict) else None
        raw_links_label = _t("home.profile.links_label")
        links_label = "Profile links and metadata" if raw_links_label == "home.profile.links_label" else raw_links_label
        field_rows_html = "".join(
            f'<div class="uh-pf-row"><dt class="uh-pf-name">{html.escape(str(entry["name"]))}</dt>'
            f'<dd class="uh-pf-val">{user_home_mod.format_field_value_html(str(entry.get("value") or ""))}</dd></div>'
            for entry in (actor_fields or [])[:4]
            if isinstance(entry, dict) and str(entry.get("name") or "").strip()
        )
        fields_block = f'<dl class="uh-profile-fields" aria-label="{html.escape(links_label, quote=True)}">{field_rows_html}</dl>' if field_rows_html else ""
        rel_me_links = "\n    ".join(
            f'<link rel="me" href="{html.escape(u, quote=True)}">'
            for u in user_home_mod.extract_field_urls(actor_fields if isinstance(actor_fields, list) else account.profile_fields)
        )

        summary_block = f'<p class="uh-bio">{html.escape(account.summary)}</p>' if account.summary else ""
        cmdpalette_html = re.sub(
            r"\$\{t:([^}]+)\}",
            lambda m: html.escape(_t(m.group(1)), quote=True),
            get_web_ui_renderer().render_cmdpalette_html(),
        )
        bootstrap_json = (
            json.dumps({**profile_data, "viewer": _home_viewer(request), "timeline": timeline_data}, ensure_ascii=False)
            .replace("<", "\\u003c")
            .replace(">", "\\u003e")
            .replace("&", "\\u0026")
        )
        template_path = Path(__file__).resolve().parent / "templates" / "private_profile.html"
        rendered = string.Template(template_path.read_text(encoding="utf-8")).safe_substitute(
            html_lang=html.escape(locale, quote=True),
            robots_meta=robots_meta,
            api_base=html.escape(f"/@{account.username}", quote=True),
            actor_url=html.escape(actor_url, quote=True),
            rel_me_links=rel_me_links,
            title=html.escape(display_name),
            site_name=html.escape(runtime.site_name),
            i18n_bootstrap_html=i18n_html,
            cmdpalette_html=cmdpalette_html,
            nav_label=html.escape(_t("directory.nav_label"), quote=True),
            directory_title=html.escape(_t("directory.title")),
            about_label=html.escape(_t("nav.about")),
            nav_auth=nav_auth,
            profile_aria=html.escape(_t("home.profile.aria"), quote=True),
            card_banner_class=card_banner_class,
            header_block=header_block,
            avatar_block=avatar_block,
            avatar_initial=avatar_initial_html,
            display_name=html.escape(display_name),
            handle=html.escape(handle),
            follow_label=html.escape(_t("home.profile.follow")),
            summary_block=summary_block,
            fields_block=fields_block,
            tabs_aria=html.escape(_t("home.tabs.aria"), quote=True),
            tab_timeline=html.escape(_t("home.tab.timeline")),
            tab_kb=html.escape(_t("home.tab.kb")),
            timeline_title=html.escape(_t("home.timeline.title")),
            ssr_timeline_html=ssr_timeline_html,
            kb_summary_title=html.escape(_t("home.kb_summary.title"), quote=True),
            kb_label=html.escape(kb_label),
            kb_private_badge=html.escape(_t("home.kb_summary.private")),
            kb_stats=kb_stats_html,
            notice=html.escape(_t("profile.private.notice")),
            back_directory=html.escape(_t("profile.private.back_directory")),
            follow_dlg_title=html.escape(_t("home.follow_dlg.title")),
            close_label=html.escape(_t("common.action.close")),
            follow_handle_label=html.escape(_t("home.follow_dlg.handle")),
            copy_handle_label=html.escape(_t("home.profile.copy_handle")),
            follow_actor_label=html.escape(_t("home.follow_dlg.actor_id")),
            copy_iri_label=html.escape(_t("home.follow_dlg.copy_iri")),
            follow_server_label=html.escape(_t("home.follow_dlg.server_label")),
            follow_preview_label=html.escape(_t("home.follow_dlg.url_preview")),
            follow_auto_accept=html.escape(_t("home.follow_dlg.auto_accept")),
            follow_open_label=html.escape(_t("home.follow_dlg.open")),
            bootstrap_json=bootstrap_json,
        )
        rendered = get_web_ui_renderer().inject_favicon_head_tags(rendered)
        headers = {
            "Link": f'<{actor_url}>; rel="alternate"; type="application/activity+json"',
            "Cache-Control": "no-store",
            "Vary": "Cookie, Authorization, Accept-Language",
            "Referrer-Policy": accounts_common.FORM_PAGE_REFERRER_POLICY,
        }
        if noindex:
            headers["X-Robots-Tag"] = "noindex, nofollow"
        if request.method == "HEAD":
            return Response(status_code=200, headers=headers, media_type="text/html; charset=utf-8")
        return HTMLResponse(rendered, status_code=200, headers=headers)

    def _profile_actor_info(account_id: int) -> tuple[str | None, bool, list[str]]:
        """Return ``(actor_url, profile_public, rel_me_urls)`` for the profile head and robots metadata (FK4, GD8)."""
        conn = dbm.connect_existing(s.db_file, readonly=True)
        try:
            store = accounts_store.AccountStore(conn)
            try:
                account = store.get(account_id)
            except accounts_store.AccountNotFound:
                return None, False, []
        finally:
            conn.close()
        is_actor = account.status == "active" and bool(account.username)
        actor_url = portable.account_portable_actor_iri(account, WebRuntimeConfig.from_settings(s).public_origin) if is_actor else None
        rel_me_urls = user_home_mod.extract_field_urls(account.profile_fields) if is_actor else []
        return actor_url, bool(account.profile_public), rel_me_urls

    def _open_optional_client_readonly() -> sqlite3.Connection | None:
        cpath = client_db.client_db_path(s.db_file)
        if not cpath.exists():
            return None
        try:
            return client_db.connect_client_existing(cpath, readonly=True)
        except Exception:
            return None

    def _open_optional_client() -> sqlite3.Connection | None:
        cpath = client_db.client_db_path(s.db_file)
        if not cpath.exists():
            return None
        try:
            return client_db.connect_client_existing(cpath)
        except Exception:
            return None

    def _personal_kb_for_home(account_id: int) -> KnowledgeBaseInfo | None:
        try:
            return get_kb_manager(s).personal_kb_for(account_id)
        except KnowledgeBaseNotFound:
            return None
        except Exception:
            return None

    def _home_viewer(request: Request) -> dict[str, Any]:
        """The viewer of a User Home (USER_HOME_ACTIVITYPUB_DESIGN.md Section 5.4): ``account`` tells if the request has an account of this server that can use the routes of the federation client. The page asks for the states of the posts only then."""
        # In the namespace of another account the principal of a signed-in viewer is anonymous: the session cookie tells the account, as for the links of the page.
        viewer_id, _username, _nav = _directory_viewer_nav(request, request_principal(request))
        return {"account": viewer_id is not None}

    def _load_user_home_profile(account_id: int) -> dict[str, Any] | None:
        conn = dbm.connect_existing(s.db_file, readonly=True)
        client_conn = _open_optional_client_readonly()
        try:
            try:
                account = accounts_store.AccountStore(conn).get(account_id)
            except accounts_store.AccountNotFound:
                return None
            if account.status != "active":
                return None
            runtime = WebRuntimeConfig.from_settings(s)
            personal_kb = _personal_kb_for_home(account_id)
            return user_home_mod.build_user_home_profile(
                conn,
                client_conn,
                account=account,
                personal_kb=personal_kb,
                origin=runtime.public_origin,
                handle_host=runtime.handle_host,
            )
        finally:
            if client_conn is not None:
                client_conn.close()
            conn.close()

    def _load_user_home_timeline(
        account_id: int,
        *,
        limit: int,
        max_id: int | None,
        kind: str | None,
        exclude_replies: bool = False,
        tag: str | None = None,
        thread_prefix: str,
        reader_account_id: int | None,
    ) -> dict[str, Any] | None:
        conn = dbm.connect_existing(s.db_file, readonly=True)
        client_conn = _open_optional_client_readonly()
        try:
            try:
                account = accounts_store.AccountStore(conn).get(account_id)
            except accounts_store.AccountNotFound:
                return None
            if account.status != "active":
                return None
            runtime = WebRuntimeConfig.from_settings(s)
            return user_home_mod.build_user_home_timeline(
                conn,
                client_conn,
                account=account,
                origin=runtime.public_origin,
                limit=limit,
                max_id=max_id,
                kind=kind,
                exclude_replies=exclude_replies,
                tag=tag,
                handle_host=runtime.handle_host,
                thread_prefix=thread_prefix,
                frame_url_fn_factory=_opinion_frame_url_fn,
                reader_account_id=reader_account_id,
            )
        finally:
            if client_conn is not None:
                client_conn.close()
            conn.close()

    def _parse_home_post_id(raw: str) -> int | None:
        if not (raw.isascii() and raw.isdigit() and raw[0] != "0" and len(raw) <= 19):
            return None
        return int(raw)

    async def home_profile_route(request: Request) -> Response:
        ns = request_namespace(request)
        if ns is None or ns.account_id is None or ns.pinned_kb_id is not None:
            return PlainTextResponse("Not Found", status_code=404)
        payload = await asyncio.to_thread(_load_user_home_profile, ns.account_id)
        if payload is None:
            return PlainTextResponse("Not Found", status_code=404)
        payload["viewer"] = _home_viewer(request)
        return JSONResponse(payload, headers={"Cache-Control": "no-store"})

    async def home_timeline_route(request: Request) -> Response:
        ns = request_namespace(request)
        if ns is None or ns.account_id is None or ns.pinned_kb_id is not None:
            return PlainTextResponse("Not Found", status_code=404)
        raw_limit = request.query_params.get("limit", str(user_home_mod.TIMELINE_DEFAULT_LIMIT))
        if not (raw_limit.isascii() and raw_limit.isdigit()):
            return JSONResponse({"error": "invalid_limit"}, status_code=400, headers={"Cache-Control": "no-store"})
        limit = max(1, min(user_home_mod.TIMELINE_MAX_LIMIT, int(raw_limit)))
        raw_max_id = request.query_params.get("max_id")
        max_id: int | None = None
        if raw_max_id is not None and raw_max_id != "":
            if not (raw_max_id.isascii() and raw_max_id.isdigit() and raw_max_id[0] != "0" and len(raw_max_id) <= 19):
                return JSONResponse({"error": "invalid_max_id"}, status_code=400, headers={"Cache-Control": "no-store"})
            max_id = int(raw_max_id)
        kind = request.query_params.get("kind")
        if kind is not None and kind not in user_home_mod.TIMELINE_KINDS:
            return JSONResponse({"error": "invalid_kind"}, status_code=400, headers={"Cache-Control": "no-store"})
        raw_exclude_replies = request.query_params.get("exclude_replies")
        if raw_exclude_replies not in (None, "0", "1"):
            return JSONResponse({"error": "invalid_request"}, status_code=400, headers={"Cache-Control": "no-store"})
        exclude_replies = raw_exclude_replies == "1"
        raw_tag = request.query_params.get("tag")
        tag: str | None = None
        if raw_tag is not None and raw_tag != "":
            cleaned_tag = raw_tag.strip().lstrip("#\uff03")
            if not cleaned_tag or len(cleaned_tag) > 100 or any(ord(c) <= 32 for c in cleaned_tag):
                return JSONResponse({"error": "invalid_tag"}, status_code=400, headers={"Cache-Control": "no-store"})
            tag = cleaned_tag
        # The reader gives the opinions that the severity ``limit`` hides (FEDERATED_SERVER_MANAGEMENT_DESIGN.md Section 8.3).
        viewer = await resolve_optional_session_principal(runtime_cfg, request.scope)
        payload = await asyncio.to_thread(
            _load_user_home_timeline,
            ns.account_id,
            limit=limit,
            max_id=max_id,
            kind=kind,
            exclude_replies=exclude_replies,
            tag=tag,
            thread_prefix=ns.prefix,
            reader_account_id=None if viewer is None else viewer.account_id,
        )
        if payload is None:
            return PlainTextResponse("Not Found", status_code=404)
        return JSONResponse(payload, headers={"Cache-Control": "no-store"})

    async def home_connections_page_route(request: Request) -> Response:
        ns = request_namespace(request)
        if ns is None or ns.account_id is None or ns.pinned_kb_id is not None or not ns.via_prefix:
            return PlainTextResponse("Not Found", status_code=404)
        actor_url, _is_public, _field_urls = await asyncio.to_thread(_profile_actor_info, ns.account_id)
        if actor_url is None:
            return PlainTextResponse("Not Found", status_code=404)
        return await workspace_ui(request)

    def _parse_connections_query(request: Request, *, max_len: int) -> tuple[int, int | None] | Response:
        raw_limit = request.query_params.get("limit", "40")
        if not (raw_limit.isascii() and raw_limit.isdigit()):
            return JSONResponse({"error": "invalid_limit"}, status_code=400, headers={"Cache-Control": "no-store"})
        limit = int(raw_limit)
        if not (1 <= limit <= 80):
            return JSONResponse({"error": "invalid_limit"}, status_code=400, headers={"Cache-Control": "no-store"})
        raw_max_id = request.query_params.get("max_id")
        max_id: int | None = None
        if raw_max_id is not None and raw_max_id != "":
            if not (raw_max_id.isascii() and raw_max_id.isdigit() and raw_max_id[0] != "0" and len(raw_max_id) <= max_len):
                return JSONResponse({"error": "invalid_max_id"}, status_code=400, headers={"Cache-Control": "no-store"})
            max_id = int(raw_max_id)
        return limit, max_id

    async def _home_connections_json(request: Request, *, which: str) -> Response:
        ns = request_namespace(request)
        if ns is None or ns.account_id is None or ns.pinned_kb_id is not None:
            return PlainTextResponse("Not Found", status_code=404)
        parsed = _parse_connections_query(request, max_len=19 if which == "followers" else 18)
        if isinstance(parsed, Response):
            return parsed
        limit, max_id = parsed
        account_id = ns.account_id

        def _load() -> tuple[str, dict[str, Any], list[str], str] | None:
            from ..federation import actor_hydrate

            conn = dbm.connect_existing(s.db_file, readonly=True)
            client_conn = _open_optional_client_readonly()
            try:
                try:
                    account = accounts_store.AccountStore(conn).get(account_id)
                except accounts_store.AccountNotFound:
                    return None
                if account.status != "active" or not account.username:
                    return None
                if bool(getattr(account, "hide_collections", False)):
                    return "hidden", {"error": "collections_hidden", "hidden": True}, [], "server"
                runtime = WebRuntimeConfig.from_settings(s)
                roles = runtime.host_roles
                media_base = (None if roles is None else roles.origin("media")) or ""
                secret_service = getattr(s, "secret_service", None)
                norm_origin = runtime.public_origin.rstrip("/")
                to_hydrate: list[str] = []
                if which == "followers":
                    total = federation_store.count_followers(conn, account.id)
                    rows = federation_store.list_followers(conn, account.id, limit=limit + 1, max_id=max_id)
                    has_more = len(rows) > limit
                    page_rows = rows[:limit]
                    items = home_connections_mod.follower_items(
                        conn,
                        client_conn,
                        account_id=account.id,
                        rows=page_rows,
                        origin=runtime.public_origin,
                        handle_host=runtime.handle_host,
                        visitor=True,
                        media_base=media_base,
                        secret_service=secret_service,
                        db_file=s.db_file,
                    )
                    next_max_id = str(page_rows[-1].public_id) if has_more and page_rows else None
                    remote_iris = [row.actor_iri for row in page_rows if portable.local_actor_public_id(conn, norm_origin, row.actor_iri) is None]
                    to_hydrate = actor_hydrate.unhydrated_iris(client_conn, remote_iris)
                else:
                    if client_conn is None:
                        total = 0
                        items = []
                        next_max_id = None
                    else:
                        total = federation_client_store.count_accepted_following(client_conn, account.id)
                        rows = federation_client_store.list_following(
                            client_conn,
                            account.id,
                            limit=limit + 1,
                            max_id=max_id,
                            state="accepted",
                            resolved_only=True,
                        )
                        has_more = len(rows) > limit
                        page_rows = rows[:limit]
                        items = home_connections_mod.following_items(
                            conn,
                            client_conn,
                            account_id=account.id,
                            rows=page_rows,
                            origin=runtime.public_origin,
                            handle_host=runtime.handle_host,
                            visitor=True,
                            media_base=media_base,
                            secret_service=secret_service,
                            db_file=s.db_file,
                        )
                        next_max_id = str(page_rows[-1].id) if has_more and page_rows else None
                        remote_iris = [f.actor_iri for f in page_rows if f.actor_iri and portable.local_actor_public_id(conn, norm_origin, f.actor_iri) is None]
                        to_hydrate = actor_hydrate.unhydrated_iris(client_conn, remote_iris)
                return "ok", {"total": total, "items": items, "next_max_id": next_max_id}, to_hydrate, str(account.public_id)
            finally:
                if client_conn is not None:
                    client_conn.close()
                conn.close()

        loaded = await asyncio.to_thread(_load)
        if loaded is None:
            return PlainTextResponse("Not Found", status_code=404)
        status_kind, payload, to_hydrate, actor_pid = loaded
        if status_kind == "hidden":
            return JSONResponse(payload, status_code=403, headers={"Cache-Control": "no-store"})
        from ..federation import actor_hydrate

        payload["hydrating"] = actor_hydrate.schedule_hydration(db_file=s.db_file, data_dir=s.data_dir, iris=to_hydrate, actor_public_id=actor_pid) if to_hydrate else False
        return JSONResponse(payload, headers={"Cache-Control": "no-store"})

    async def home_followers_route(request: Request) -> Response:
        return await _home_connections_json(request, which="followers")

    async def home_following_route(request: Request) -> Response:
        return await _home_connections_json(request, which="following")

    async def home_thread_route(request: Request) -> Response:
        ns = request_namespace(request)
        if ns is None or ns.account_id is None or ns.pinned_kb_id is not None:
            return PlainTextResponse("Not Found", status_code=404)
        post_id = _parse_home_post_id(str(request.path_params.get("post_id", "")))
        if post_id is None:
            return PlainTextResponse("Not Found", status_code=404)
        viewer = await resolve_optional_session_principal(runtime_cfg, request.scope)
        account_id = ns.account_id
        thread_prefix = ns.prefix

        def _load() -> dict[str, Any] | None:
            conn = dbm.connect_existing(s.db_file, readonly=True)
            client_conn = _open_optional_client()
            try:
                try:
                    account = accounts_store.AccountStore(conn).get(account_id)
                except accounts_store.AccountNotFound:
                    return None
                if account.status != "active" or not account.username:
                    return None
                actor_ids = {int(row[0]) for row in conn.execute("SELECT id FROM accounts WHERE status='active' AND username IS NOT NULL")}
                moderator = viewer is not None and viewer.scope == "owner" and (viewer.account_id == account.id or viewer.server_role == "admin")
                object_iri = f"{runtime_cfg.public_origin}/ap/objects/{post_id}"
                frame_url_fn = _opinion_frame_url_fn(object_iri)
                frame_base = None if frame_url_fn is not None else f"{thread_prefix}/posts/{post_id}/thread"
                thread = user_home_mod.build_user_home_thread(
                    conn,
                    client_conn,
                    account=account,
                    post_id=post_id,
                    origin=runtime_cfg.public_origin,
                    handle_host=runtime_cfg.handle_host,
                    actor_ids=actor_ids,
                    moderator=moderator,
                    frame_base=frame_base,
                    frame_url_fn=frame_url_fn,
                    thread_prefix=thread_prefix,
                    reader_account_id=None if viewer is None else viewer.account_id,
                )
                if thread is None:
                    return None
                if client_conn is not None and client_conn.in_transaction:
                    client_conn.commit()
                if client_conn is not None and viewer is not None and viewer.scope == "owner" and viewer.account_id is not None and viewer.account_id in actor_ids:
                    from .accounts_routes import opinion_actions

                    iris = [
                        object_iri,
                        *(r["iri"] for r in thread["replies"]),
                        *(a["iri"] for a in thread["ancestors"] if a.get("state") == "available"),
                    ]
                    states = opinion_actions.item_states(client_conn, viewer.account_id, iris)
                    actions: dict[str, Any] = {
                        "item_url": opinion_actions.OPINION_ITEM_PATH,
                        "notes_url": "/api/federation/notes",
                        "post": viewer.account_id != account.id,
                        "author_handle": None if viewer.account_id == account.id else note_handle(f"@{account.username}@{runtime_cfg.handle_host}"),
                        "liked": bool(states.get(object_iri, {}).get("favourited")),
                        "states": {iri: value for iri, value in states.items() if iri != object_iri},
                    }
                    # The author edits an own note in the thread view: the plain text of the note is for the author only.
                    if viewer.account_id == account.id and thread["post"].get("kind") == "Note":
                        own = notes_store.get_note(client_conn, post_id)
                        if own is not None and own.deleted_at is None:
                            actions["note"] = {"id": str(own.public_id), "content": own.content_text, "summary": own.summary, "language": own.language}
                    thread["actions"] = actions
                return thread
            finally:
                if client_conn is not None:
                    client_conn.close()
                conn.close()

        payload = await asyncio.to_thread(_load)
        if payload is None:
            return PlainTextResponse("Not Found", status_code=404)
        return JSONResponse(payload, headers={"Cache-Control": "private, no-store", "Vary": "Cookie", "X-Robots-Tag": "noindex, nofollow", "Referrer-Policy": "strict-origin-when-cross-origin"})

    async def home_thread_frame_route(request: Request) -> Response:
        from . import usercontent

        ns = request_namespace(request)
        if ns is None or ns.account_id is None or ns.pinned_kb_id is not None:
            return PlainTextResponse("Not Found", status_code=404)
        post_id = _parse_home_post_id(str(request.path_params.get("post_id", "")))
        key = str(request.path_params.get("key", ""))
        if post_id is None or not re.fullmatch(r"[0-9a-f]{16}", key):
            return PlainTextResponse("Not Found", status_code=404)
        account_id = ns.account_id
        # An opinion that the severity ``limit`` hides from the reader has no frame (FEDERATED_SERVER_MANAGEMENT_DESIGN.md Section 8.3).
        viewer = await resolve_optional_session_principal(runtime_cfg, request.scope)
        reader_account_id = None if viewer is None else viewer.account_id

        def _load() -> Any:
            conn = dbm.connect_existing(s.db_file, readonly=True)
            client_conn = _open_optional_client_readonly()
            try:
                try:
                    account = accounts_store.AccountStore(conn).get(account_id)
                except accounts_store.AccountNotFound:
                    return None
                if account.status != "active" or not account.username:
                    return None
                return user_home_mod.load_user_home_thread_frame(
                    conn,
                    client_conn,
                    account=account,
                    post_id=post_id,
                    key=key,
                    origin=runtime_cfg.public_origin,
                    reader_account_id=reader_account_id,
                )
            finally:
                if client_conn is not None:
                    client_conn.close()
                conn.close()

        opinion = await asyncio.to_thread(_load)
        if opinion is None:
            return PlainTextResponse("Not Found", status_code=404)
        return usercontent.remote_item_response(content_html=opinion.content_html, attachments=opinion.attachments, language=opinion.language, frame_ancestors="'self'", extra_headers={"x-frame-options": "SAMEORIGIN", "x-robots-tag": "noindex, nofollow"})

    def _resolve_syndication_ui_context(request: Request) -> tuple[str, bool, KnowledgeBaseInfo | None]:
        try:
            ns = request_namespace(request)
        except Exception:
            ns = None
        principal = request_principal(request)
        if ns is not None and ns.mode == "network" and principal.account_id is None:
            raise HTTPException(status_code=404, detail="not found")
        scope = request_auth_scope(request)
        include_private = scope in {"owner", "write", "readonly"}
        theme = None
        try:
            theme, _ = _get_theme_settings(request)
            if scope in {"public", "anonymous"} and theme is not None and not theme.is_public:
                theme = None
        except HTTPException:
            # A given ``kb`` that is not there or not readable is 404 (no other knowledge base is shown in its place).
            if request.query_params.get("kb") is not None:
                raise
            theme = None
        except Exception:
            theme = None
        return scope, include_private, theme

    async def syndication_ui_route(request: Request) -> HTMLResponse:
        scope, include_private, theme = _resolve_syndication_ui_context(request)
        return HTMLResponse(
            get_web_ui_renderer().render_syndication_html(
                s,
                include_private=include_private,
                theme=theme,
                host=request.headers.get("host"),
                auth_scope=scope,
                request=request,
            ),
            headers={"Referrer-Policy": accounts_common.FORM_PAGE_REFERRER_POLICY},
        )

    async def syndication_dispatch_route(request: Request) -> JSONResponse:
        scope = request_auth_scope(request)
        if scope in {"anonymous", "public"}:
            raise HTTPException(status_code=403, detail="권한이 없습니다.")

        body = await _json_object(request)
        document_id = str(body.get("document_id") or body.get("doc_id") or "").strip()
        if not document_id:
            raise HTTPException(status_code=400, detail="document_id is required")

        target_theme_ref = (
            body.get("target_kb_id")
            if body.get("target_kb_id") is not None
            else body.get("target_theme")
        )
        if target_theme_ref is None:
            raise HTTPException(status_code=400, detail="target_kb_id is required")

        try:
            target_theme = theme_mgr.get_kb(target_theme_ref)
        except Exception:
            raise HTTPException(status_code=404, detail="target theme not found")

        # The copy is an ingest: its target is the personal knowledge base of the caller (capability ``write`` of the route, CT4). A shared knowledge base gets 403 ``kb_ingest_by_contribution``; documents go there by contribution.
        _require_kb(request, target_theme, _request_capability(request))

        principal = request_principal(request)
        is_network = False
        try:
            ns = request_namespace(request)
            if ns is not None and ns.mode == "network":
                is_network = True
        except Exception:
            pass
        if getattr(s, "server_mode", None) == "network":
            is_network = True

        source_theme_ref = (
            body.get("source_kb_id")
            if body.get("source_kb_id") is not None
            else body.get("source_theme")
        )
        if source_theme_ref is not None:
            try:
                src_theme = theme_mgr.get_kb(source_theme_ref)
            except Exception:
                raise HTTPException(status_code=404, detail="source theme not found")
        else:
            # No default: the source is required (design Section 5.2, CT23).
            raise HTTPException(status_code=400, detail="source_kb_id is required")

        # The target is the personal knowledge base of the caller (capability ``write`` of the route); the source only needs ``read``.
        if _kb_decide(request, src_theme, "read") != "allow":
            raise HTTPException(status_code=404, detail="source theme not found")

        conn = dbm.connect_existing(s.db_file)
        try:
            src_doc = dbm.get_document(conn, document_id, kb_id=src_theme.id)
        finally:
            conn.close()

        if src_doc is None:
            raise HTTPException(status_code=404, detail=f"document {document_id} not found")



        from ..ontology.base import Document, new_id

        target_doc_id = new_id("doc")
        target_doc = Document(
            id=target_doc_id,
            url=src_doc.url,
            canonical_url=src_doc.canonical_url,
            title=src_doc.title,
            author=src_doc.author,
            published_at=src_doc.published_at,
            raw_text=src_doc.raw_text,
            source_type=src_doc.source_type,
            content_hash=src_doc.content_hash,
            lang=src_doc.lang,
            partial=src_doc.partial,
            meta=dict(src_doc.meta or {}),
        )
        target_doc.meta["syndication"] = {
            "source_kb_id": src_theme.id,
            "source_document_id": src_doc.id,
        }
        # CT28: the copy takes no focus, also not the stored focus of the source.
        target_doc.meta.pop("focus", None)

        target_svc = service_pool.get_service(target_theme.id)
        payload = src_doc.url or src_doc.raw_text or src_doc.title or "cross_theme_dispatch"
        # The copy has no dialog: it takes the default extraction mode of the account. A copy that an agent plugin requests waits in the queue for the agent plugin (AED4-rev).
        copy_mode = "client" if await asyncio.to_thread(_is_agent_plugin_request, request) else None
        try:
            report = await _run_expensive(
                target_svc.ingest,
                payload,
                prefetched=target_doc,
                source=f"syndication:{src_theme.id}",
                extraction_mode=copy_mode,
            )
        except (HTTPException, policy.ProviderPolicyError):
            raise
        except Exception as exc:  # noqa: BLE001
            _log_operation_failure(request, "syndication_dispatch", exc)
            return JSONResponse(
                _failure_result(exc, "dispatch"),
                status_code=500,
            )

        status = "error" if getattr(report, "error", None) else "done"
        remote_ref = getattr(report, "document_id", None) or target_doc_id
        error_msg = getattr(report, "error", None)

        dispatched_by_account_id = (
            principal.account_id
            if (principal and principal.account_id is not None)
            else (dbm.ADMIN_ACCOUNT_ID if not is_network else None)
        )

        def _record_dispatch() -> str:
            c = dbm.connect_existing(s.db_file)
            try:
                return dbm.create_syndication_dispatch(
                    c,
                    kb_id=src_theme.id,
                    target_kb_id=target_theme.id,
                    document_id=src_doc.id,
                    mode="cross_theme",
                    status=status,
                    remote_ref=remote_ref,
                    payload=payload,
                    error=error_msg,
                    dispatched_by_account_id=dispatched_by_account_id,
                )
            finally:
                c.close()

        dispatch_id = await asyncio.to_thread(_record_dispatch)
        return JSONResponse(
            {
                "ok": status == "done",
                "dispatch_id": dispatch_id,
                "status": status,
                "source_kb_id": src_theme.id,
                "target_kb_id": target_theme.id,
                "document_id": src_doc.id,
                "target_document_id": remote_ref,
                "dispatched_by_account_id": dispatched_by_account_id,
                "error": error_msg,
            }
        )

    async def syndication_dispatches_route(request: Request) -> JSONResponse:
        scope = request_auth_scope(request)
        if scope in {"anonymous", "public"}:
            raise HTTPException(status_code=403, detail="권한이 없습니다.")

        kb_id_param = request.query_params.get("kb_id")
        target_kb_id_param = request.query_params.get("target_kb_id")
        document_id = (
            request.query_params.get("document_id")
            or request.query_params.get("doc_id")
        )
        status = request.query_params.get("status")
        mode = request.query_params.get("mode")
        try:
            limit = min(int(request.query_params.get("limit", "50")), 200)
        except (ValueError, TypeError):
            limit = 50
        try:
            offset = max(int(request.query_params.get("offset", "0")), 0)
        except (ValueError, TypeError):
            offset = 0

        kb_id = (
            int(kb_id_param)
            if kb_id_param is not None and kb_id_param != ""
            else None
        )
        target_kb_id = (
            int(target_kb_id_param)
            if target_kb_id_param is not None and target_kb_id_param != ""
            else None
        )
        account_id_param = request.query_params.get("account_id") or request.query_params.get("dispatched_by_account_id")
        dispatched_by_account_id = (
            int(account_id_param)
            if account_id_param is not None and account_id_param != ""
            else None
        )

        def _query() -> list[dict[str, Any]]:
            c = dbm.connect_existing(s.db_file)
            try:
                return dbm.list_syndication_dispatches(
                    c,
                    kb_id=kb_id,
                    target_kb_id=target_kb_id,
                    document_id=document_id,
                    status=status,
                    mode=mode,
                    dispatched_by_account_id=dispatched_by_account_id,
                    limit=limit,
                    offset=offset,
                )
            finally:
                c.close()

        dispatches = await asyncio.to_thread(_query)
        return JSONResponse(
            {
                "ok": True,
                "dispatches": dispatches,
                "count": len(dispatches),
            }
        )

    async def syndication_link_preview_route(request: Request) -> JSONResponse:
        """``POST /api/syndication/link-preview``: SSRF-safe plain-text reader preview for an external ``http(s)`` link."""
        from . import oauth
        from .principal import request_principal
        from .security import client_ip

        principal = request_principal(request)
        limiter_key = f"acct:{principal.account_id}" if principal.account_id is not None else client_ip(request.scope, runtime_cfg.trusted_proxies)
        if not oauth._check_public_rate_limit("link_preview", limiter_key, 30):
            return JSONResponse({"ok": False, "error": "rate_limited"}, status_code=429, headers={"Retry-After": "60", "Cache-Control": "no-store"})

        body = await _json_object(request)
        raw_url = body.get("url")
        if not isinstance(raw_url, str):
            return JSONResponse({"ok": False, "error": "invalid_url"}, status_code=400)
        url = raw_url.strip()
        if not url or len(url) > 2048:
            return JSONResponse({"ok": False, "error": "invalid_url"}, status_code=400)
        parsed = urlsplit(url)
        if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
            return JSONResponse({"ok": False, "error": "invalid_url"}, status_code=400)

        def _fetch_preview() -> JSONResponse:
            from ..ingest.fetchers.base import FetchError
            from ..ingest.fetchers.http import MediaResponseDetected, SafeHttpClient, check_url_safety
            from ..ingest.fetchers.web import _extract_html

            try:
                check_url_safety(url, allow_private=False, allowlist=())
            except FetchError as exc:
                msg = str(exc)
                if "SSRF policy violation" in msg:
                    return JSONResponse({"ok": False, "error": "url_blocked", "detail": msg}, status_code=403)
                if "Invalid URL" in msg:
                    return JSONResponse({"ok": False, "error": "invalid_url", "detail": msg}, status_code=400)
                return JSONResponse({"ok": False, "error": "preview_fetch_failed", "detail": msg}, status_code=502)

            # deadline: the total time of the preview fetch with its redirects and its body (SSRF-3).
            client = SafeHttpClient(timeout=10.0, max_size=2 * 1024 * 1024, allow_private_networks=False, private_network_allowlist=(), deadline=20.0)
            try:
                resp = client.get(url)
            except MediaResponseDetected:
                return JSONResponse({"ok": False, "error": "preview_unsupported_content"}, status_code=415)
            except FetchError as exc:
                msg = str(exc)
                if "SSRF policy violation" in msg:
                    return JSONResponse({"ok": False, "error": "url_blocked", "detail": msg}, status_code=403)
                return JSONResponse({"ok": False, "error": "preview_fetch_failed", "detail": msg}, status_code=502)
            except Exception as exc:  # noqa: BLE001
                return JSONResponse({"ok": False, "error": "preview_fetch_failed", "detail": scrub_exception(exc)}, status_code=502)

            if resp.status_code >= 400:
                return JSONResponse({"ok": False, "error": "preview_fetch_failed", "status_code": resp.status_code}, status_code=502)

            ctype = (resp.headers.get("content-type") or "").lower().split(";", 1)[0].strip()
            raw_body = resp.text[:500_000]
            if ctype in ("text/plain", "text/markdown"):
                title = ""
                extracted_text = raw_body
            elif not ctype or ctype in ("text/html", "application/xhtml+xml") or "html" in ctype:
                ext_title, extracted_text, _links, _anchors, parse_err, _images = _extract_html(raw_body, base_url=str(resp.url))
                if parse_err and not extracted_text:
                    return JSONResponse({"ok": False, "error": "preview_parse_failed", "detail": parse_err}, status_code=422)
                title = str(ext_title or "").strip()
            else:
                return JSONResponse({"ok": False, "error": "preview_unsupported_content"}, status_code=415)

            normalized = extracted_text.replace("\r\n", "\n")
            raw_paragraphs = [p.strip() for p in re.split(r"\n\s*\n+", normalized) if p.strip()]
            if len(raw_paragraphs) <= 1 and normalized.strip():
                raw_paragraphs = [line.strip() for line in normalized.splitlines() if line.strip()]
            max_chars = 16000
            max_paragraphs = 80
            paragraphs: list[str] = []
            total_chars = 0
            truncated = False
            for para in raw_paragraphs:
                if len(paragraphs) >= max_paragraphs or total_chars >= max_chars:
                    truncated = True
                    break
                remaining = max_chars - total_chars
                if len(para) > remaining:
                    paragraphs.append(para[:remaining].rstrip())
                    total_chars = max_chars
                    truncated = True
                    break
                paragraphs.append(para)
                total_chars += len(para)
            return JSONResponse(
                {
                    "ok": True,
                    "url": url,
                    "final_url": str(resp.url),
                    "title": title,
                    "text": "\n\n".join(paragraphs),
                    "paragraphs": paragraphs,
                    "truncated": truncated,
                },
                headers={"Cache-Control": "private, no-store"},
            )

        from ..ingest.fetchers.http import run_outbound

        # The outbound thread pool, not the default executor: slow servers cannot fill the default executor.
        return await run_outbound(_fetch_preview)

    def _doc_entities_preview(conn: sqlite3.Connection, kb_id: int, document_id: str, *, limit: int = 8) -> list[str]:
        """Return up to ``limit`` entity names for a document, falling back to extraction JSON for unmerged pending copies."""
        names: list[str] = []
        seen: set[str] = set()
        rows = conn.execute("SELECT name, sources FROM entities WHERE kb_id=? ORDER BY id", (int(kb_id),)).fetchall()
        for row in rows:
            raw_sources = row["sources"]
            if not raw_sources:
                continue
            try:
                src_list = json.loads(raw_sources) if isinstance(raw_sources, str) else list(raw_sources)
            except Exception:  # noqa: BLE001
                continue
            if document_id in src_list:
                name = str(row["name"] or "").strip()
                if name and name not in seen:
                    seen.add(name)
                    names.append(name)
                    if len(names) >= limit:
                        return names
        if names:
            return names
        ext_row = conn.execute("SELECT raw_response FROM extractions WHERE document_id=? AND kb_id=? ORDER BY id DESC LIMIT 1", (document_id, int(kb_id))).fetchone()
        if ext_row is not None and ext_row["raw_response"]:
            try:
                parsed_ext = json.loads(ext_row["raw_response"])
            except Exception:  # noqa: BLE001
                parsed_ext = None
            if isinstance(parsed_ext, dict):
                for ent in parsed_ext.get("entities") or []:
                    if isinstance(ent, dict):
                        name = str(ent.get("name") or "").strip()
                        if name and name not in seen:
                            seen.add(name)
                            names.append(name)
                            if len(names) >= limit:
                                break
        return names

    def _first_observation_excerpt(raw_obs: Any, *, max_chars: int = 240) -> str:
        if not raw_obs:
            return ""
        try:
            obs_list = json.loads(raw_obs) if isinstance(raw_obs, str) else list(raw_obs)
        except Exception:  # noqa: BLE001
            return ""
        for item in obs_list if isinstance(obs_list, list) else []:
            text = str(item or "").strip()
            if text:
                return text if len(text) <= max_chars else text[: max_chars - 1].rstrip() + "…"
        return ""

    async def syndication_mediation_route(request: Request) -> JSONResponse:
        """``GET /api/syndication/mediation``: unified Stage 3 moderation hub items scoped strictly to the caller."""
        principal = request_principal(request)
        if principal.account_id is None:
            raise HTTPException(status_code=404, detail="Not Found")
        account_id = int(principal.account_id)

        try:
            personal_kb: KnowledgeBaseInfo | None = theme_mgr.personal_kb_for(account_id)
        except KnowledgeBaseNotFound:
            personal_kb = None

        shared_kbs = [kb for kb in theme_mgr.list_shared_kbs() if kb.state == "active"]
        reviewable_kbs: list[KnowledgeBaseInfo] = []
        curatable_kbs: list[KnowledgeBaseInfo] = []
        routable_kbs_info: list[KnowledgeBaseInfo] = []
        for kb in shared_kbs:
            if _kb_decide(request, kb, "review") == "allow":
                reviewable_kbs.append(kb)
            if _kb_decide(request, kb, "curate") == "allow":
                curatable_kbs.append(kb)
            if _kb_decide(request, kb, "contribute_direct") == "allow":
                routable_kbs_info.append(kb)

        bridge_source_kbs: dict[int, KnowledgeBaseInfo] = {}
        if personal_kb is not None:
            bridge_source_kbs[personal_kb.id] = personal_kb
        for kb in curatable_kbs:
            bridge_source_kbs[kb.id] = kb

        def _query() -> dict[str, Any]:
            from ..store.knowledge_base import kb_label as resolve_kb_label
            from ..store.queries import statement_counts_by_document

            conn = dbm.connect_existing(s.db_file, readonly=True)
            try:
                contrib_items: list[dict[str, Any]] = []
                # The statement counts of the source document of each contribution (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 16), keyed by (source kb_id, source document id).
                source_keys: list[tuple[int, str]] = []
                for kb in reviewable_kbs:
                    kb_num = ids.format_public_id(int(kb.number)) if kb.number is not None else str(kb.id)
                    kb_wv = layer_bridges.layer_kb_worldview(conn, kb.id)
                    pending_rows = kb_collab.list_contributions(conn, kb.id, state="pending")[:200]
                    for row in pending_rows:
                        doc_id = str(row["document_id"])
                        title = _document_title(conn, doc_id) or _document_title(conn, row.get("source_document_id")) or ""
                        summary = dbm.latest_extraction_summary(conn, doc_id, kb_id=kb.id) or ""
                        entities = _doc_entities_preview(conn, kb.id, doc_id, limit=8)
                        contributor: dict[str, Any] | None = None
                        if row.get("contributor_account_id") is not None:
                            try:
                                acc = accounts_store.AccountStore(conn).get(int(row["contributor_account_id"]))
                                contributor = {"account": ids.format_public_id(acc.public_id), "username": acc.username, "display_name": acc.display_name}
                            except accounts_store.AccountNotFound:
                                contributor = None
                        elif row.get("remote_credit_iri"):
                            contributor = {"display_name": str(row["remote_credit_iri"]), "remote": True}
                        source_key = (int(row["source_kb_id"]), str(row["source_document_id"])) if row.get("source_kb_id") is not None and row.get("source_document_id") else None
                        if source_key is not None:
                            source_keys.append(source_key)
                        contrib_items.append(
                            {
                                "kb_number": kb_num,
                                "kb_label": kb.label,
                                "kb_knowledge_type": kb_wv,
                                "contribution_number": ids.format_public_id(int(row["public_id"])),
                                "document_id": doc_id,
                                "title": title,
                                "summary": summary,
                                "entities": entities,
                                "contributor": contributor,
                                "source_key": source_key,
                                "created_at": row["contributed_at"],
                            }
                        )
                source_counts = statement_counts_by_document(conn, source_keys)
                for item in contrib_items:
                    # None: the contribution has no source document of this server (a remote contribution).
                    key = item.pop("source_key")
                    item["source_statement_counts"] = source_counts[key] if key is not None else None
                contrib_items.sort(key=lambda item: float(item.get("created_at") or 0.0), reverse=True)

                bridge_items: list[dict[str, Any]] = []
                if bridge_source_kbs and conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='cross_layer_bridge_suggestions'").fetchone() is not None:
                    src_ids = sorted(bridge_source_kbs.keys())
                    marks = ",".join("?" for _ in src_ids)
                    s_rows = conn.execute(
                        f"SELECT s.id, s.source_kb_id, s.source_entity_id, s.source_document_id, s.target_theme_id, s.target_kb_id, s.target_entity_id, s.target_norm_name, s.target_entity_type, s.proposed_bridge_kind, s.score, s.created_at, "
                        f"se.name AS source_entity_name, se.type AS source_entity_type, se.observations AS source_observations, se.worldview AS source_entity_worldview, "
                        f"sd.title AS source_document_title, "
                        f"t.number AS target_theme_num, t.label AS target_theme_label, t.knowledge_type AS target_theme_wv, "
                        f"tkb.number AS target_kb_num, tkb.label AS target_kb_label, tkb.is_personal AS target_kb_is_personal, "
                        f"te.name AS target_entity_name, te.observations AS target_observations "
                        f"FROM cross_layer_bridge_suggestions s "
                        f"LEFT JOIN entities se ON se.id = s.source_entity_id AND se.kb_id = s.source_kb_id "
                        f"LEFT JOIN documents sd ON sd.id = s.source_document_id AND sd.kb_id = s.source_kb_id "
                        f"LEFT JOIN themes t ON t.id = s.target_theme_id "
                        f"LEFT JOIN knowledge_bases tkb ON tkb.id = s.target_kb_id "
                        f"LEFT JOIN entities te ON te.id = s.target_entity_id AND te.kb_id = s.target_kb_id "
                        f"WHERE s.status = 'pending' AND s.source_kb_id IN ({marks}) "
                        f"ORDER BY s.score DESC, s.created_at DESC LIMIT 200",
                        tuple(src_ids),
                    ).fetchall()
                    for r in s_rows:
                        src_kb_info = bridge_source_kbs[int(r["source_kb_id"])]
                        src_kb_num = "personal" if src_kb_info.is_personal else (ids.format_public_id(int(src_kb_info.number)) if src_kb_info.number is not None else str(src_kb_info.id))
                        # The knowledge type of the source knowledge base (None for a personal one, rule U1) and the effective worldview of the source entity (rule U9, KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 12).
                        src_kb_wv = layer_bridges.layer_kb_worldview(conn, src_kb_info.id)
                        src_entity_wv = worldview.effective_unit_worldview(src_kb_wv, r["source_entity_worldview"])
                        has_theme = r["target_theme_id"] is not None
                        target_kind = "theme" if has_theme else "kb"
                        target_theme_num = ids.format_public_id(int(r["target_theme_num"])) if has_theme and r["target_theme_num"] is not None else None
                        target_kb_num = ids.format_public_id(int(r["target_kb_num"])) if r["target_kb_num"] is not None else None
                        target_wv: str | None
                        if has_theme:
                            target_label = str(r["target_theme_label"] or "")
                            target_wv = str(r["target_theme_wv"]) if r["target_theme_wv"] in worldview.WORLDVIEWS else None
                        else:
                            target_label = resolve_kb_label(str(r["target_kb_label"] or ""), is_personal=bool(r["target_kb_is_personal"]))
                            target_wv = layer_bridges.direct_target_worldview(conn, int(r["target_kb_id"]), str(r["target_entity_id"]) if r["target_entity_id"] else None)
                        src_excerpt = _first_observation_excerpt(r["source_observations"])
                        if not src_excerpt and r["source_document_id"]:
                            src_excerpt = (dbm.latest_extraction_summary(conn, str(r["source_document_id"]), kb_id=src_kb_info.id) or "")[:240]
                        tgt_excerpt = _first_observation_excerpt(r["target_observations"])
                        bridge_items.append(
                            {
                                "suggestion_id": int(r["id"]),
                                "source_kb_number": src_kb_num,
                                "source_kb_label": src_kb_info.label,
                                "source_kb_worldview": src_kb_wv,
                                "source_worldview": src_entity_wv,
                                "source_entity_id": str(r["source_entity_id"]),
                                "source_entity_name": str(r["source_entity_name"] or r["source_entity_id"]),
                                "source_entity_type": str(r["source_entity_type"] or ""),
                                "source_document_id": str(r["source_document_id"]) if r["source_document_id"] else None,
                                "source_document_title": str(r["source_document_title"] or ""),
                                "source_excerpt": src_excerpt,
                                "target_kind": target_kind,
                                "target_theme_number": target_theme_num,
                                "target_kb_number": target_kb_num,
                                "target_label": target_label,
                                "target_worldview": target_wv,
                                "target_entity_id": str(r["target_entity_id"]),
                                "target_entity_name": str(r["target_entity_name"] or r["target_norm_name"] or r["target_entity_id"]),
                                "target_entity_type": str(r["target_entity_type"] or ""),
                                "target_excerpt": tgt_excerpt,
                                "proposed_bridge_kind": str(r["proposed_bridge_kind"]),
                                "score": float(r["score"]),
                                "created_at": r["created_at"],
                            }
                        )

                routable_kbs = [
                    {
                        "number": ids.format_public_id(int(kb.number)),
                        "label": kb.label,
                        "knowledge_type": layer_bridges.layer_kb_worldview(conn, kb.id),
                    }
                    for kb in routable_kbs_info
                    if kb.number is not None
                ]
                curatable_kbs_payload: list[dict[str, Any]] = []
                if personal_kb is not None:
                    curatable_kbs_payload.append(
                        {
                            "number": "personal",
                            "label": resolve_kb_label(personal_kb.label, is_personal=True),
                            "knowledge_type": None,
                        }
                    )
                for kb in curatable_kbs:
                    if kb.number is not None:
                        curatable_kbs_payload.append(
                            {
                                "number": ids.format_public_id(int(kb.number)),
                                "label": kb.label,
                                "knowledge_type": layer_bridges.layer_kb_worldview(conn, kb.id),
                            }
                        )
                unjudged_docs: list[dict[str, Any]] = []
                if personal_kb is not None:
                    p_rows = conn.execute(
                        "SELECT id, title FROM documents WHERE kb_id=? AND COALESCE(hidden, 0)=0 ORDER BY fetched_at DESC, rowid DESC",
                        (personal_kb.id,),
                    ).fetchall()
                    p_keys = [(personal_kb.id, str(r["id"])) for r in p_rows]
                    p_counts = statement_counts_by_document(conn, p_keys) if p_keys else {}
                    for r in p_rows:
                        doc_id = str(r["id"])
                        doc_counts = p_counts.get((personal_kb.id, doc_id)) or {"real": 0, "fictional": 0, "unjudged": 0}
                        if int(doc_counts.get("unjudged", 0)) > 0:
                            unjudged_docs.append(
                                {
                                    "id": doc_id,
                                    "title": str(r["title"] or ""),
                                    "statement_counts": doc_counts,
                                }
                            )
                personal_worldview_summary = {
                    "unjudged_documents": len(unjudged_docs),
                    "documents": unjudged_docs[:50],
                }
                unjudged_count = int(personal_worldview_summary["unjudged_documents"])
                counts = {
                    "total": len(contrib_items) + len(bridge_items) + unjudged_count,
                    "contributions": len(contrib_items),
                    "bridges": len(bridge_items),
                    "unjudged_documents": unjudged_count,
                }
                return {
                    "contributions": contrib_items,
                    "bridges": bridge_items,
                    "counts": counts,
                    "routable_kbs": routable_kbs,
                    "curatable_kbs": curatable_kbs_payload,
                    "personal_worldview_summary": personal_worldview_summary,
                }
            finally:
                conn.close()

        payload = await asyncio.to_thread(_query)
        return JSONResponse(payload, headers={"Cache-Control": "private, no-store"})

    async def image_route(request: Request) -> Response:
        rel = request.query_params.get("p", "")
        if not _IMAGE_PATH_RE.fullmatch(rel):
            return PlainTextResponse("Not Found", status_code=404)
        path = s.data_dir / rel
        if not path.is_file():
            return PlainTextResponse("Not Found", status_code=404)
        return FileResponse(path)

    async def presentation_image_route(request: Request) -> Response:
        filename = request.path_params.get("filename", "").strip().lstrip("/")
        if filename.startswith("images/"):
            filename = filename[len("images/"):]
        rel = f"images/{filename}"
        if not _IMAGE_PATH_RE.fullmatch(rel):
            return PlainTextResponse("Not Found", status_code=404)
        path = s.data_dir / rel
        if not path.is_file():
            return PlainTextResponse("Not Found", status_code=404)
        return FileResponse(path)

    async def documents_list_route(request: Request) -> Response:
        try:
            ns = request_namespace(request)
        except Exception:
            ns = None
        is_theme_ws = ns is not None and ns.account_id is None and ns.pinned_kb_id is None and ns.prefix.startswith("/themes/")
        if collections.wants_html(request):
            resp = await workspace_ui(request)
            resp.headers["Vary"] = "Cookie, Authorization, Sec-Fetch-Dest, Accept"
            return resp
        if is_theme_ws:
            return PlainTextResponse("Not Found", status_code=404)
        from ..store.queries import DOCUMENTS_DEFAULT_LIMIT, DOCUMENTS_MAX_IDS, DOCUMENTS_MAX_LIMIT, documents_list, documents_page

        theme, theme_settings = _get_theme_settings(request)
        include_hidden = _sees_hidden(request, theme)
        hides_sources = _hides_sources(request, theme)
        render_format = "adoc"

        # Keyset paging and list filters (unit LP-5). A request with no parameter gets the first 300 documents, as before, plus next_before and total.
        params = request.query_params

        def _flag(name: str) -> bool | None:
            raw = params.get(name)
            if raw is None or raw == "":
                return None
            if raw not in ("0", "1"):
                raise ValueError(f"{name} must be 0 or 1")
            return raw == "1"

        try:
            # Fixed error texts: the text of a Python exception does not go to the client.
            limit_error = f"limit must be an integer 1..{DOCUMENTS_MAX_LIMIT}"
            try:
                limit = int(params.get("limit") or DOCUMENTS_DEFAULT_LIMIT)
            except ValueError:
                raise ValueError(limit_error) from None
            if not 1 <= limit <= DOCUMENTS_MAX_LIMIT:
                raise ValueError(limit_error)
            before = params.get("before") or None
            if before:
                try:
                    dbm.decode_documents_cursor(before)
                except ValueError:
                    raise ValueError("before must be <fetched_at>:<id>") from None
            filters: dict[str, Any] = {"pinned": _flag("pinned"), "hidden": _flag("hidden")}
            text = (params.get("q") or "").strip()
            if len(text) > 200:
                raise ValueError("q must be 200 characters or less")
            filters["text"] = text or None
            detail = params.get("detail") or None
            if detail is not None and detail not in ("missing", "mismatched"):
                raise ValueError("detail must be missing or mismatched")
            if detail:
                filters["detail"] = detail
                filters["detail_format"] = render_format
            if "id" in params:
                doc_id_filters = [v for v in params.getlist("id") if v]
                if len(doc_id_filters) > DOCUMENTS_MAX_IDS:
                    raise ValueError(f"id can be given {DOCUMENTS_MAX_IDS} times or less")
                filters["ids"] = doc_id_filters
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

        # Read the DB change token before touching the cache or opening a connection.
        db_token = dbm.db_change_token(theme_settings.db_file)
        body_key = (
            "documents_list",
            str(theme_settings.db_file),
            theme.id,
            theme.label,
            theme.number,
            theme.is_shared,
            include_hidden,
            hides_sources,
            render_format,
            limit,
            before,
            filters["pinned"],
            filters["hidden"],
            filters["text"],
            filters.get("detail"),
            tuple(filters["ids"]) if "ids" in filters else None,
        )
        cached_body = documents_list_cache.get(db_token, body_key)
        if cached_body is not None:
            return Response(cached_body, media_type="application/json", headers={"Vary": "Cookie, Authorization, Sec-Fetch-Dest, Accept"})

        def _documents_bytes() -> bytes:
            conn = dbm.connect_existing(theme_settings.db_file, readonly=True)
            try:
                format_status = dbm.check_format_mismatch(conn, render_format, kb_id=theme.id)
                page = documents_page(conn, limit, before=before, include_hidden=include_hidden, kb_id=theme.id, list_func=documents_list, **filters)
                if hides_sources:
                    page["documents"] = _apply_source_rule(conn, theme, page["documents"])
                if theme.is_shared and page["documents"]:
                    kb_num = ids.format_public_id(theme.number) if theme.number is not None else None
                    doc_ids = [str(d["id"]) for d in page["documents"] if d.get("id")]
                    contrib_by_doc: dict[str, tuple[str, str]] = {}
                    if doc_ids:
                        marks = ",".join("?" for _ in doc_ids)
                        for row in conn.execute(
                            f"SELECT document_id, public_id, state FROM kb_contributions WHERE kb_id=? AND document_id IN ({marks})",
                            (theme.id, *doc_ids),
                        ).fetchall():
                            contrib_by_doc[str(row["document_id"])] = (
                                ids.format_public_id(int(row["public_id"])),
                                str(row["state"] or ""),
                            )
                    for doc in page["documents"]:
                        if kb_num is not None:
                            doc["kb_number"] = kb_num
                        c_info = contrib_by_doc.get(str(doc.get("id") or ""))
                        if c_info is not None:
                            doc["contribution_number"] = c_info[0]
                            doc["contribution_state"] = c_info[1]
                out_payload: dict[str, Any] = {
                    "documents": page["documents"],
                    "format_status": format_status,
                    "kb_id": theme.id,
                    "theme_label": theme.label,
                    "next_before": page["next_before"],
                    "total": page["total"],
                }
                return bytes(JSONResponse(out_payload).body)
            finally:
                conn.close()

        body = await asyncio.to_thread(_documents_bytes)
        documents_list_cache.put(db_token, body_key, body)
        return Response(body, media_type="application/json", headers={"Vary": "Cookie, Authorization, Sec-Fetch-Dest, Accept"})

    async def workspace_view_page_route(request: Request) -> Response:
        ns = request_namespace(request)
        if ns is None or (ns.mode == "network" and not ns.via_prefix):
            return PlainTextResponse("Not Found", status_code=404)
        return await workspace_ui(request)

    async def node_detail(request: Request) -> JSONResponse:
        from ..store.queries import node_detail as _detail

        node_id = request.query_params.get("id", "")
        if not node_id:
            raise HTTPException(status_code=400, detail="id required")

        theme, theme_settings = _get_theme_settings(request)
        include_hidden = _sees_hidden(request, theme)
        hides_sources = _hides_sources(request, theme)
        # docs=brief: the source documents have no detail text (the WebUI sends it). The keyword is sent only in this mode, thus the default call does not change.
        detail_kwargs: dict[str, Any] = {"docs_brief": True} if request.query_params.get("docs", "") == "brief" else {}
        detail_kwargs.update(_entity_language_kwargs(request))
        raw_inf = (request.query_params.get("include_inferred") or "").strip().lower()
        if raw_inf in ("false", "0", "no"):
            detail_kwargs["include_inferred"] = False
        raw_as_of = request.query_params.get("as_of")
        if raw_as_of is not None:
            try:
                detail_kwargs["as_of"] = normalize_utc_instant(raw_as_of, field="as_of")
            except TemporalValidationError as exc:
                return JSONResponse({"error": "invalid_temporal_interval", "message": str(exc)}, status_code=422)

        def _load() -> dict[str, Any] | None:
            conn = dbm.connect_existing(theme_settings.db_file, readonly=True)
            try:
                rep = _detail(conn, node_id, include_hidden=include_hidden, kb_id=theme.id, **detail_kwargs)
                if rep is not None:
                    if hides_sources and isinstance(rep.get("documents"), list):
                        rep["documents"] = _apply_source_rule(conn, theme, rep["documents"])
                    rep["kb_id"] = theme.id
                    rep["theme_label"] = theme.label
                    rep["can_edit_worldview"] = _can_edit_worldview(request, theme)
                return rep
            finally:
                conn.close()

        report = await asyncio.to_thread(_load)
        if report is None:
            raise HTTPException(status_code=404, detail="not found")

        def _address() -> dict[str, Any] | None:
            # The address of the entity (``/entity/{token}``) and its link access, for the actions "copy link" and "link access" of the context panel.
            can_write = request_auth_scope(request) in ("owner", "write")
            try:
                conn = dbm.connect_existing(theme_settings.db_file, readonly=not can_write)
            except sqlite3.OperationalError:
                return None
            try:
                # A readonly or anonymous read never writes: it reads the row that the creation of the entity made.
                token = permalinks.ensure_entity(conn, node_id) if can_write else permalinks.token_of(conn, "entity", node_id)
                if can_write:
                    conn.commit()
                if token is None:
                    return None
                return {"path": permalinks.entity_path(token), "link_access": permalinks.link_access(conn, "entity", node_id), "kb_public": bool(theme.is_public)}
            except sqlite3.OperationalError:
                return None
            finally:
                conn.close()

        report["address"] = await asyncio.to_thread(_address)
        return JSONResponse(report)

    async def entity_share_route(request: Request) -> JSONResponse:
        """``POST`` and ``DELETE {namespace}/entities/{entity_id}/share``: set link access of an entity to 1 or 0 (PERMALINK_UNIFICATION_DESIGN.md U4, Section 6.2). The address of the entity stays."""
        from ..store.queries import node_detail as _detail

        theme, theme_settings = _get_theme_settings(request)
        entity_id = str(request.path_params.get("entity_id", ""))
        value = request.method == "POST"
        include_hidden = _sees_hidden(request, theme)

        def _set() -> str | None:
            conn = dbm.connect_existing(theme_settings.db_file)
            try:
                if _detail(conn, entity_id, include_hidden=include_hidden, kb_id=theme.id, docs_brief=True) is None:
                    return None
                token = permalinks.ensure_entity(conn, entity_id)
                if token is None:
                    return None
                permalinks.set_link_access(conn, "entity", entity_id, value)
                conn.commit()
                return token
            finally:
                conn.close()

        token = await asyncio.to_thread(_set)
        if token is None:
            raise HTTPException(status_code=404, detail="not found")
        return JSONResponse({"token": token, "path": permalinks.entity_path(token), "link_access": value, "kb_id": theme.id})

    def _document_address(token: str | None, *, link_access: bool, kb_public: bool) -> dict[str, Any] | None:
        """The ``address`` object of ``GET /document``: the token and the paths of the document and of its two representations. ``None`` when the document has no row."""
        if token is None:
            return None
        path = permalinks.permalink_path(token)
        return {"token": token, "path": path, "raw_path": f"{path}/raw", "export_markdown_path": f"{path}/export/markdown", "link_access": bool(link_access), "kb_public": bool(kb_public)}

    async def document_detail_route(request: Request) -> JSONResponse:
        from ..extract.rendition_templates import ADDITIONAL_RENDITION_TEMPLATES, PRIMARY_RENDITION_TEMPLATE
        from ..store.queries import document_detail

        document_id = request.query_params.get("id", "")
        if not document_id:
            raise HTTPException(status_code=400, detail="id required")

        language_kwargs = _entity_language_kwargs(request)
        theme, theme_settings = _get_theme_settings(request)
        # A hidden document (also the copy of a pending or hidden contribution) is for the account of a personal knowledge base and for the reviewers of a shared one (design Sections 6.2, 9.4, 9.6).
        include_hidden = _sees_hidden(request, theme)
        hides_sources = _hides_sources(request, theme)
        # Callers with owner scope and curate capability can add renditions via POST /api/v1/kbs/{kb}/documents/{doc_id}/renditions.
        can_add_renditions = bool(request_auth_scope(request) == "owner" and _kb_decide(request, theme, "curate") == "allow")

        def _load(settings: Settings, t_info: KnowledgeBaseInfo) -> dict[str, Any] | None:
            conn = dbm.connect_existing(settings.db_file, readonly=True)
            try:
                # GET은 readonly 사용자에게도 열리므로 열람 상태를 변경하지 않는다.
                rep = document_detail(conn, document_id, include_hidden=include_hidden, kb_id=t_info.id, **language_kwargs)
                if rep is not None and hides_sources:
                    rep = _apply_source_rule(conn, t_info, [rep])[0]
                if rep is not None:
                    rep["kb_id"] = t_info.id
                    rep["theme_label"] = t_info.label
                    rep["can_edit_worldview"] = _can_edit_worldview(request, t_info)
                    # Read-only: the address token is read, never made, on this connection (PERMALINK_UNIFICATION_DESIGN.md PR-D1).
                    rep["address"] = _document_address(permalinks.token_of(conn, "document", document_id), link_access=permalinks.link_access(conn, "document", document_id), kb_public=bool(t_info.is_public))
                    if t_info.is_shared:
                        if t_info.number is not None:
                            rep["kb_number"] = ids.format_public_id(t_info.number)
                        contrib_row = kb_collab.get_contribution_for_document(conn, t_info.id, document_id)
                        if contrib_row is not None:
                            rep["contribution_number"] = ids.format_public_id(int(contrib_row["public_id"]))
                            rep["contribution_state"] = str(contrib_row["state"] or "")
                    listed_renditions = renditions_store.list_renditions(conn, document_id, t_info.id)
                    by_template = {r.template: r for r in listed_renditions}
                    std_row = by_template.get(PRIMARY_RENDITION_TEMPLATE)
                    renditions_payload: list[dict[str, Any]] = [
                        {
                            "template": PRIMARY_RENDITION_TEMPLATE,
                            "template_version": std_row.template_version if std_row is not None else "",
                            "is_primary": True,
                            "detail": rep.get("detail") or "",
                            "detail_format": rep.get("detail_format") or "adoc",
                            "detail_html": rep.get("detail_html") or "",
                            "language": (std_row.language if std_row is not None and std_row.language else rep.get("content_language")),
                            "updated_at": std_row.updated_at if std_row is not None else rep.get("fetched_at"),
                        }
                    ]
                    for r in listed_renditions:
                        if r.primary:
                            continue
                        renditions_payload.append(
                            {
                                "template": r.template,
                                "template_version": r.template_version,
                                "is_primary": False,
                                "detail": r.detail or "",
                                "detail_format": "adoc",
                                "detail_html": r.detail_html or "",
                                "language": r.language,
                                "updated_at": r.updated_at,
                            }
                        )
                    present_templates = {entry["template"] for entry in renditions_payload}
                    rep["renditions"] = renditions_payload
                    rep["can_add_renditions"] = can_add_renditions
                    rep["missing_renditions"] = [t for t in ADDITIONAL_RENDITION_TEMPLATES if t not in present_templates] if can_add_renditions else []
                return rep
            finally:
                conn.close()

        report = await asyncio.to_thread(_load, theme_settings, theme)

        if report is None:
            raise HTTPException(status_code=404, detail="not found")
        if report.get("address") is None and request_auth_scope(request) in ("owner", "write"):
            # A document made by a path without the eager row (an import) gets its row at the first read of an account that can write. A readonly or anonymous read never writes.
            late_token = await asyncio.to_thread(permalinks.ensure_document_token, theme_settings.db_file, document_id, theme.id)
            report["address"] = _document_address(late_token, link_access=False, kb_public=bool(theme.is_public))
        return JSONResponse(report)

    def _raw_response_headers() -> dict[str, str]:
        """The headers of each answer of ``/silvercord/{token}/raw`` (errors too). The global middleware does not overwrite an existing header. The source file is untrusted data for the account that asks: it is never cached and never indexed."""
        return {
            "Content-Security-Policy": "sandbox; default-src 'none'",
            "X-Content-Type-Options": "nosniff",
            "X-Robots-Tag": "noindex, nofollow",
            "Cache-Control": "private, no-store",
            "Referrer-Policy": "strict-origin-when-cross-origin",
            "Vary": "Cookie",
        }

    async def _serve_document_raw(theme: KnowledgeBaseInfo, theme_settings: Settings, doc_id: str, raw_sees_hidden: bool) -> Response:
        """The source file of one document of ``theme`` (``permalink_raw_route`` decides the access before it calls this)."""
        raw_security_headers = _raw_response_headers()

        class _DocumentNotExtracted(Exception):
            pass

        def _find_raw(t_settings: Settings, t_kb_id: int) -> tuple[str, str] | None:
            conn = dbm.connect_existing(t_settings.db_file, readonly=True)
            try:
                doc_state = conn.execute("SELECT hidden, COALESCE(extraction_status, 'extracted') AS extraction_status FROM documents WHERE id=? AND kb_id=?", (doc_id, t_kb_id)).fetchone()
                if doc_state is not None:
                    if not raw_sees_hidden and bool(doc_state["hidden"]):
                        # The source file of a hidden document is not for a requester who does not see hidden documents: the answer is the one of a document that is not there.
                        return None
                    if str(doc_state["extraction_status"] or "extracted") == "pending":
                        if raw_sees_hidden:
                            raise _DocumentNotExtracted()
                        return None
                try:
                    row = conn.execute(
                        "SELECT file_ref, file_name FROM raw_inbox WHERE document_id = ? AND kb_id = ? AND file_ref IS NOT NULL AND trim(file_ref) != '' ORDER BY id DESC LIMIT 1",
                        (doc_id, t_kb_id),
                    ).fetchone()
                    if row and row["file_ref"]:
                        return str(row["file_ref"]), str(row["file_name"] or "")
                except Exception:
                    pass

                row_doc = dbm.get_document_row(conn, doc_id, kb_id=t_kb_id)
                if row_doc:
                    raw_meta = None
                    try:
                        raw_meta = row_doc["meta"]
                    except (IndexError, KeyError):
                        pass
                    if raw_meta:
                        try:
                            meta = json.loads(raw_meta)
                        except Exception:
                            meta = {}
                        pres_pdf = meta.get("presentation_pdf")
                        if isinstance(pres_pdf, dict) and pres_pdf.get("artifact_path"):
                            return str(pres_pdf["artifact_path"]), str(pres_pdf.get("file_name") or "")
                        if meta.get("original_requested_file"):
                            return str(meta["original_requested_file"]), ""
                return None
            finally:
                conn.close()

        try:
            resolved = await asyncio.to_thread(_find_raw, theme_settings, theme.id)
        except _DocumentNotExtracted:
            return JSONResponse({"error": "document_not_extracted"}, status_code=409, headers=raw_security_headers)
        active_settings = theme_settings

        if resolved is None:
            return PlainTextResponse("Not Found", status_code=404, headers=raw_security_headers)

        file_ref, file_name = resolved
        raw_path = Path(file_ref)
        if raw_path.is_absolute():
            target_path = raw_path.resolve()
        else:
            target_path = (active_settings.data_dir / raw_path).resolve()

        allowed_roots: list[Path] = [
            active_settings.data_dir.resolve(),
            s.data_dir.resolve(),
        ]

        is_safe = False
        for root in allowed_roots:
            try:
                target_path.relative_to(root)
                is_safe = True
                break
            except ValueError:
                continue

        if not is_safe or not target_path.is_file():
            return PlainTextResponse("Not Found", status_code=404, headers=raw_security_headers)

        # 업로드 원본은 비신뢰 데이터다. 브라우저가 실행할 수 있는 형식(HTML·SVG·XML·JS)은 앱 origin에서
        # 렌더링되지 않도록 octet-stream + attachment로 내려보낸다. 나머지 안전한 형식만 inline 유지.
        _MEDIA_TYPES = {
            ".pdf": "application/pdf",
            ".odt": "application/vnd.oasis.opendocument.text",
            ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            ".txt": "text/plain; charset=utf-8",
            ".md": "text/markdown; charset=utf-8",
            ".json": "application/json",
            ".png": "image/png",
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
            ".webp": "image/webp",
        }
        _ACTIVE_SUFFIXES = {
            ".html", ".htm", ".xhtml", ".svg", ".svgz", ".xml", ".xsl", ".js", ".mjs",
        }

        def _is_active_type(mt: str) -> bool:
            base = mt.split(";", 1)[0].strip().lower()
            subtype = base.split("/", 1)[1] if "/" in base else ""
            return (
                base in {"text/html", "image/svg+xml", "application/xhtml+xml"}
                or subtype == "xml"
                or subtype.endswith("+xml")
                or "javascript" in base
                or "ecmascript" in base
            )

        suffix = target_path.suffix.lower()
        guessed_type = mimetypes.guess_type(target_path.name)[0] or ""
        if suffix in _ACTIVE_SUFFIXES or _is_active_type(guessed_type):
            media_type = "application/octet-stream"
        else:
            media_type = _MEDIA_TYPES.get(suffix) or guessed_type or "application/octet-stream"
            if _is_active_type(media_type):
                media_type = "application/octet-stream"
        disposition = "attachment" if media_type == "application/octet-stream" else "inline"

        display_name = file_name or target_path.name
        safe_name = re.sub(r'[^a-zA-Z0-9._-]', '_', display_name) or "document"
        quoted_name = quote(display_name, safe="")

        headers = {
            "Content-Disposition": f"{disposition}; filename=\"{safe_name}\"; filename*=UTF-8''{quoted_name}",
            **raw_security_headers,
        }
        if media_type == "application/pdf":
            # 브라우저 내장 PDF 뷰어는 CSP sandbox 문서에서 열리지 않는다. PDF는 HTML로 실행되지 않으므로 sandbox만 뺀다.
            headers.pop("Content-Security-Policy", None)
        return FileResponse(str(target_path), media_type=media_type, headers=headers)

    async def document_seen_route(request: Request) -> JSONResponse:
        body = await _json_object(request)
        theme, theme_settings = _get_theme_settings(request)
        document_id = str(body.get("id") or "").strip()
        if not document_id:
            raise HTTPException(status_code=400, detail="id required")

        def _mark() -> bool:
            conn = dbm.connect_existing(theme_settings.db_file)
            try:
                row = dbm.get_document_row(conn, document_id, kb_id=theme.id)
                if row is None:
                    return False
                dbm.set_document_seen(conn, document_id, seen=True, kb_id=theme.id)
                return True
            finally:
                conn.close()

        if not await asyncio.to_thread(_mark):
            raise HTTPException(status_code=404, detail="not found")
        resp = {"id": document_id, "seen": True}
        if theme.id != 0:
            resp["kb_id"] = theme.id
        return JSONResponse(resp)

    async def document_pin_route(request: Request) -> JSONResponse:
        body = await _json_object(request)
        theme, theme_settings = _get_theme_settings(request)
        document_id = str(body.get("id") or "").strip()
        if not document_id:
            raise HTTPException(status_code=400, detail="id required")
        pinned = bool(body.get("pinned", True))

        def _pin() -> bool:
            conn = dbm.connect_existing(theme_settings.db_file)
            try:
                return dbm.set_document_pinned(conn, document_id, pinned, kb_id=theme.id)
            finally:
                conn.close()

        if not await asyncio.to_thread(_pin):
            raise HTTPException(status_code=404, detail="not found")
        resp = {"id": document_id, "pinned": pinned}
        if theme.id != 0:
            resp["kb_id"] = theme.id
        return JSONResponse(resp)

    async def document_hide_route(request: Request) -> JSONResponse:
        body = await _json_object(request)
        theme, theme_settings = _get_theme_settings(request)
        document_id = str(body.get("id") or "").strip()
        if not document_id:
            raise HTTPException(status_code=400, detail="id required")
        hidden = bool(body.get("hidden", True))

        actor_id = request_principal(request).account_id

        def _hide() -> bool:
            conn = dbm.connect_existing(theme_settings.db_file)
            try:
                if theme.is_shared:
                    # The copy of a contribution: hide and unhide change the state of the contribution too (design Section 9.6). A copy that waits for its merge or its approval stays hidden.
                    row = kb_collab.get_contribution_for_document(conn, theme.id, document_id)
                    if row is not None:
                        try:
                            contributions.set_hidden(conn, kb_id=theme.id, contribution=int(row["public_id"]), account_id=actor_id, hidden=hidden)
                        except contributions.ContributionError as exc:
                            raise HTTPException(status_code=exc.status, detail=exc.code) from exc
                        conn.commit()
                        return True
                return dbm.set_document_hidden(conn, document_id, hidden, kb_id=theme.id)
            finally:
                conn.close()

        if not await asyncio.to_thread(_hide):
            raise HTTPException(status_code=404, detail="not found")
        resp = {"id": document_id, "hidden": hidden}
        if theme.id != 0:
            resp["kb_id"] = theme.id
        return JSONResponse(resp)

    async def document_title_route(request: Request) -> JSONResponse:
        body = await _json_object(request)
        theme, theme_settings = _get_theme_settings(request)
        document_id = str(body.get("id") or "").strip()
        if not document_id:
            raise HTTPException(status_code=400, detail="id required")
        raw_title = body.get("title")
        title = str(raw_title).strip() if raw_title is not None else None

        def _update_title() -> bool:
            conn = dbm.connect_existing(theme_settings.db_file)
            try:
                return dbm.set_document_title(conn, document_id, title, kb_id=theme.id)
            finally:
                conn.close()

        if not await asyncio.to_thread(_update_title):
            raise HTTPException(status_code=404, detail="not found")
        resp = {"id": document_id, "title": title}
        if theme.id != 0:
            resp["kb_id"] = theme.id
        return JSONResponse(resp)

    async def document_purge_route(request: Request) -> JSONResponse:
        body = await _json_object(request)
        theme, theme_settings = _get_theme_settings(request)
        if theme.is_shared:
            # A document of a shared knowledge base goes only by the removal of its contribution: a reason code, a tombstone, and a row in the moderation log (design Section 9.6). Use ``POST /kb/{number}/contributions/{contribution}/remove``.
            raise HTTPException(status_code=403, detail="kb_remove_by_contribution")
        scope = request_auth_scope(request)
        if scope != "owner":
            raise HTTPException(status_code=403, detail="소각(Purge) 권한은 소유자(owner) 전용입니다.")
        if not s.is_purge_allowed:
            return JSONResponse(
                {"error": "데이터 소각이 정책에 의해 차단되었습니다 (CLAIRE_DATA_LIFECYCLE=append-only).", "ok": False},
                status_code=403,
            )
        target = str(body.get("target") or body.get("id") or body.get("doc_id") or "").strip()
        if not target:
            raise HTTPException(status_code=400, detail="target required")
        dry_run = bool(body.get("dry_run", False))
        tombstone = bool(body.get("tombstone", True))
        reason = str(body.get("reason") or "web_purge").strip() or "web_purge"
        background = bool(body.get("background", False))

        def _resolve_targets() -> list[dict[str, Any]]:
            conn = dbm.connect_existing(theme_settings.db_file, readonly=True)
            try:
                return dbm.resolve_document_targets(conn, target=target, kb_id=theme.id)
            finally:
                conn.close()

        matched = await asyncio.to_thread(_resolve_targets)
        if not matched:
            return JSONResponse(
                {"count": 0, "targets": [], "error": f"일치하는 소각 대상 문서를 찾을 수 없습니다: {target}"},
                status_code=404,
            )
        target_ids = [m["id"] for m in matched]
        first_title = str(matched[0].get("title") or matched[0]["id"])
        job_title = first_title if len(matched) == 1 else f"{first_title} (+{len(matched) - 1})"

        if dry_run:
            def _dry_purge() -> dict[str, Any]:
                conn = dbm.connect_existing(theme_settings.db_file, readonly=True)
                try:
                    report = dbm.purge_document_cascade(
                        conn,
                        data_dir=theme_settings.data_dir,
                        target_ids=target_ids,
                        reason=reason,
                        dry_run=True,
                        tombstone=tombstone,
                        kb_id=theme.id,
                    )
                    report["targets"] = matched
                    report["kb_id"] = theme.id
                    return report
                finally:
                    conn.close()

            return JSONResponse(await asyncio.to_thread(_dry_purge))

        if background:
            from ..ingest.queue_manager import get_queue_coordinator

            coordinator = get_queue_coordinator(theme_settings.data_dir)
            op = await asyncio.to_thread(
                coordinator.enqueue_document_purge,
                db_file=theme_settings.db_file,
                kb_id=theme.id,
                account_id=getattr(theme, "account_id", None),
                theme_label=theme.label,
                target_ids=target_ids,
                title=job_title,
                tombstone=tombstone,
                reason=reason,
                source="web",
            )
            return JSONResponse(
                {
                    "ok": True,
                    "queued": True,
                    "job_id": op["job_id"],
                    "targets": matched,
                    "kb_id": theme.id,
                    "dry_run": False,
                    "tombstone": tombstone,
                },
                status_code=202,
            )

        def _do_purge() -> dict[str, Any]:
            from ..ingest.active import active_job
            from ..ingest.queue_manager import get_queue_coordinator

            coordinator = get_queue_coordinator(theme_settings.data_dir)
            with active_job(
                theme_settings.data_dir,
                kind="purge",
                payload=job_title,
                kb_id=theme.id,
                theme_label=theme.label,
                doc_id=(target_ids[0] if len(target_ids) == 1 else None),
                title=job_title,
                source="api",
                account_id=getattr(theme, "account_id", None),
            ) as job_handle:
                job_handle.update(stage="purge", msg="문서 및 그래프 정리 중…")

                def _execute() -> dict[str, Any]:
                    conn = dbm.connect_existing(theme_settings.db_file)
                    try:
                        return dbm.purge_document_cascade(
                            conn,
                            data_dir=theme_settings.data_dir,
                            target_ids=target_ids,
                            reason=reason,
                            dry_run=False,
                            tombstone=tombstone,
                            kb_id=theme.id,
                        )
                    finally:
                        conn.close()

                report = coordinator.run_serialized_write(_execute, operation="document_purge")
                deleted_count = int(report.get("deleted_documents") or 0)
                job_handle.update(
                    stage="done",
                    msg=f"{deleted_count}건 소각 완료",
                    result={
                        "purged_document_ids": target_ids,
                        "deleted_documents": deleted_count,
                        "disk_files_unlinked": int(report.get("disk_files_unlinked") or 0),
                        "purged_count": int(report.get("purged_count") or 0),
                        "graph_healed": report.get("graph_healed") or {},
                    },
                )
            report["targets"] = matched
            report["kb_id"] = theme.id
            return report

        return JSONResponse(await asyncio.to_thread(_do_purge))

    async def synthesize_route(request: Request) -> JSONResponse:
        from ..store.queries import synthesize

        body = await _json_object(request)
        theme, theme_settings, theme_svc = _get_theme_ctx(request, body)
        await _require_theme_feature(theme, theme_svc, "synthesize")

        clean_trail: list[dict[str, Any]] | None = None
        if "trail" in body and body["trail"] is not None:
            raw_trail = body["trail"]
            if not isinstance(raw_trail, list) or not raw_trail or len(raw_trail) > 32:
                raise HTTPException(status_code=400, detail="invalid_trail")
            clean_trail = []
            seen_trail_ids: set[str] = set()
            for step in raw_trail:
                if not isinstance(step, dict):
                    raise HTTPException(status_code=400, detail="invalid_trail")
                raw_id = step.get("id")
                if not isinstance(raw_id, str) or not raw_id.strip() or len(raw_id.strip()) > 128:
                    raise HTTPException(status_code=400, detail="invalid_trail")
                via_edge_id = step.get("via_edge_id")
                if via_edge_id is not None and (not isinstance(via_edge_id, str) or len(via_edge_id) > 128):
                    raise HTTPException(status_code=400, detail="invalid_trail")
                via_predicate = step.get("via_predicate")
                if via_predicate is not None and (not isinstance(via_predicate, str) or len(via_predicate) > 200):
                    raise HTTPException(status_code=400, detail="invalid_trail")
                sid = raw_id.strip()
                if sid in seen_trail_ids:
                    continue
                seen_trail_ids.add(sid)
                clean_trail.append({
                    "id": sid,
                    "via_edge_id": via_edge_id.strip() if isinstance(via_edge_id, str) and via_edge_id.strip() else None,
                    "via_predicate": via_predicate.strip() if isinstance(via_predicate, str) and via_predicate.strip() else None,
                })

        raw_node_ids = body.get("node_ids")
        clean_node_ids: list[str] = []
        if raw_node_ids is not None:
            if not isinstance(raw_node_ids, list):
                raise HTTPException(status_code=400, detail="node_ids required")
            for nid in raw_node_ids:
                if not isinstance(nid, str) or not nid.strip():
                    raise HTTPException(status_code=400, detail="node_ids required")
                clean_node_ids.append(nid.strip())

        if clean_trail:
            effective_ids: list[str] = [step["id"] for step in clean_trail]
            seen_eff = set(effective_ids)
            for nid in clean_node_ids:
                if nid not in seen_eff:
                    seen_eff.add(nid)
                    effective_ids.append(nid)
        else:
            if not clean_node_ids:
                raise HTTPException(status_code=400, detail="node_ids required")
            effective_ids = clean_node_ids

        query = body.get("query")
        synthesis_sees_hidden = _sees_hidden(request, theme)

        def _synthesize_job() -> dict[str, Any]:
            conn = dbm.connect_existing(theme_settings.db_file, readonly=True)
            try:
                res = synthesize(
                    conn,
                    theme_svc.provider,
                    effective_ids,
                    query,
                    kb_id=theme.id,
                    include_hidden=synthesis_sees_hidden,
                    trail_steps=clean_trail,
                )
                res["kb_id"] = theme.id
                res["theme_label"] = theme.label
                return res
            finally:
                conn.close()

        return JSONResponse(await _run_expensive(_synthesize_job))

    async def research_route(request: Request) -> StreamingResponse:
        from ..retrieval.research import contextual_research

        body = await _json_object(request)
        # 요청 테마의 설정(kb_id)으로 맥락을 읽고 적재한다
        research_theme, research_settings, research_svc = _get_theme_ctx(request, body)
        # research(allow_tools=True)는 관리자 전용이다(§10.1). 멤버 테마면 프로바이더에 닿기 전에 403.
        await _require_theme_feature(research_theme, research_svc, "research")
        query = str(body.get("query") or "").strip()
        if not query:
            raise HTTPException(status_code=400, detail="query required")
        if len(query) > _MAX_SEARCH_QUERY_LENGTH:
            raise HTTPException(status_code=400, detail="query is too long")
        node_id = body.get("node_id") or None
        document_id = body.get("doc_id") or None
        allow_fictional_kw: dict[str, Any] = {}
        if "allow_fictional_web_ingest" in body:
            raw_allow = body["allow_fictional_web_ingest"]
            if not isinstance(raw_allow, bool):
                raise HTTPException(status_code=400, detail="allow_fictional_web_ingest_invalid")
            allow_fictional_kw["allow_fictional_web_ingest"] = raw_allow
        if document_id is not None:
            can_see_hidden = _sees_hidden(request, research_theme)

            def _doc_access_issue() -> str | None:
                conn = dbm.connect_existing(research_settings.db_file, readonly=True)
                try:
                    row = conn.execute("SELECT hidden, COALESCE(extraction_status, 'extracted') AS extraction_status FROM documents WHERE id=? AND kb_id=?", (str(document_id), research_theme.id)).fetchone()
                    if row is None:
                        return None
                    if not can_see_hidden and bool(row["hidden"]):
                        # The context of the research reads the document: a hidden document is not there for a requester who does not see hidden documents.
                        return "not_found"
                    if str(row["extraction_status"] or "extracted") == "pending":
                        return "not_extracted" if can_see_hidden else "not_found"
                    return None
                finally:
                    conn.close()

            issue = await asyncio.to_thread(_doc_access_issue)
            if issue == "not_found":
                raise HTTPException(status_code=404, detail="document not found")
            if issue == "not_extracted":
                return JSONResponse({"error": "document_not_extracted"}, status_code=409)

        _reserve_expensive_job()
        loop = asyncio.get_running_loop()
        events: asyncio.Queue[dict[str, Any]] = asyncio.Queue(
            maxsize=_PROGRESS_QUEUE_SIZE
        )

        def _enqueue_progress(event: dict[str, Any]) -> None:
            if not events.full():
                events.put_nowait(event)

        def on_progress(event: dict[str, Any]) -> None:
            try:
                loop.call_soon_threadsafe(_enqueue_progress, event)
            except RuntimeError:
                # 서버 종료 뒤 끝난 sync worker의 늦은 진행 알림은 버린다.
                pass

        try:
            task = asyncio.create_task(
                asyncio.to_thread(
                    contextual_research,
                    research_settings,
                    research_svc.provider,
                    query=query,
                    node_id=node_id,
                    doc_id=document_id,
                    progress=on_progress,
                    **allow_fictional_kw,
                )
            )
        except BaseException:
            _release_expensive_job()
            raise
        task.add_done_callback(_release_expensive_job)
        task.add_done_callback(_consume_task_result)

        async def stream() -> AsyncIterator[bytes]:
            try:
                while True:
                    if task.done() and events.empty():
                        await asyncio.sleep(0.01)
                        if events.empty():
                            break
                    try:
                        event = await asyncio.wait_for(events.get(), timeout=0.1)
                    except asyncio.TimeoutError:
                        continue
                    yield (json.dumps(event, ensure_ascii=False) + "\n").encode()
                try:
                    result = task.result()
                except policy.ProviderPolicyError as exc:
                    result = _failure_result(exc, "research")
                except Exception as exc:  # noqa: BLE001
                    _log_operation_failure(request, "research", exc)
                    result = {"error": "research failed", "ok": False}
                yield (
                    json.dumps(
                        {"done": True, "result": result},
                        ensure_ascii=False,
                    )
                    + "\n"
                ).encode()
            finally:
                if task.done():
                    _consume_task_result(task)

        return StreamingResponse(stream(), media_type="application/x-ndjson")

    async def ingest_stream_route(request: Request) -> Response:
        from ..extract.provider import set_progress_callback

        body = await _read_large_json_object(request, max_bytes=INGEST_REQUEST_MAX_BYTES)
        theme, theme_settings, theme_svc = _get_personal_kb_ctx(request)
        principal = request_principal(request)
        target_kb = _resolve_onestop_target_kb(request, body)
        target_is_reviewer = (_kb_decide(request, target_kb, "review") == "allow") if target_kb is not None else False
        scope = request_auth_scope(request)
        payload = str(body.get("payload") or "").strip()
        if not payload:
            raise HTTPException(status_code=400, detail="payload required")
        expand_max = body.get("expand_max")
        format_arg = str(body.get("format") or "").strip() or None
        # CT28: the focus is sealed. The parser still separates the payload from the text after a separator; the text is ignored.
        from ..telegram.bot import parse_message_focus

        payload, _sealed_focus = parse_message_focus(payload)

        extraction_mode = await _request_extraction_mode(request, body)
        if extraction_mode == "client":
            rate_resp = _client_ingest_rate_response(principal)
            if rate_resp is not None:
                return rate_resp
        renditions = _request_renditions(body)
        full_content = bool(body["full_content"]) if "full_content" in body else (bool(body["no_truncate"]) if "no_truncate" in body else True)
        effort = _validate_request_effort(theme_svc, theme_settings, str(body.get("effort") or "").strip() or None)

        _reserve_expensive_job()
        loop = asyncio.get_running_loop()
        events: asyncio.Queue[dict[str, Any]] = asyncio.Queue(
            maxsize=_PROGRESS_QUEUE_SIZE
        )

        def _enqueue_progress(event: dict[str, Any]) -> None:
            if not events.full():
                events.put_nowait(event)

        def on_progress(message: Any) -> None:
            try:
                if isinstance(message, dict):
                    loop.call_soon_threadsafe(_enqueue_progress, message)
                else:
                    loop.call_soon_threadsafe(
                        _enqueue_progress,
                        {"stage": "work", "msg": str(message)},
                    )
            except RuntimeError:
                pass

        def _run() -> Any:
            set_progress_callback(on_progress)
            try:
                ingest_kwargs: dict[str, Any] = {
                    "source": "web",
                    "expand_max": expand_max,
                    "extraction_mode": extraction_mode,
                    "full_content": full_content,
                }
                if effort is not None:
                    ingest_kwargs["effort"] = effort
                if format_arg is not None:
                    ingest_kwargs["format"] = format_arg
                if renditions:
                    ingest_kwargs["requested_renditions"] = renditions
                from ..ingest.renditions import enqueue_ingest_renditions

                rep = theme_svc.ingest(payload, **ingest_kwargs)
                rd_items = enqueue_ingest_renditions(
                    kb_settings=theme_settings,
                    db_file=theme_settings.db_file,
                    kb_id=theme.id,
                    report=rep,
                    templates=renditions,
                    extraction_mode=extraction_mode,
                    effort=effort,
                    source="web",
                )
                contrib_meta: dict[str, Any] = {}
                if target_kb is not None and principal.account_id is not None:
                    on_progress({"stage": "contribute", "msg": f"contribute -> {target_kb.label}"})
                    contrib_meta = _apply_onestop_contribution(
                        personal_kb=theme,
                        target_kb=target_kb,
                        report=rep,
                        extraction_mode=extraction_mode,
                        account_id=int(principal.account_id),
                        is_reviewer=target_is_reviewer,
                        is_admin=principal.server_role == "admin",
                    )
                return rep, rd_items, contrib_meta
            finally:
                set_progress_callback(None)

        try:
            task = asyncio.create_task(asyncio.to_thread(_run))
        except BaseException:
            _release_expensive_job()
            raise
        task.add_done_callback(_release_expensive_job)
        task.add_done_callback(_consume_task_result)

        async def stream() -> AsyncIterator[bytes]:
            last_emit = time.monotonic()
            try:
                while True:
                    if task.done() and events.empty():
                        await asyncio.sleep(0.01)
                        if events.empty():
                            break
                    try:
                        event = await asyncio.wait_for(events.get(), timeout=0.1)
                    except asyncio.TimeoutError:
                        if time.monotonic() - last_emit >= 15.0:
                            last_emit = time.monotonic()
                            yield (json.dumps({"stage": "heartbeat"}, ensure_ascii=False) + "\n").encode()
                        continue
                    last_emit = time.monotonic()
                    yield (json.dumps(event, ensure_ascii=False) + "\n").encode()
                try:
                    report, rendition_items, contrib_meta = task.result()
                    result = report_to_dict(report)
                    result["renditions"] = rendition_items
                    if contrib_meta:
                        result.update(contrib_meta)
                    if theme.id != 0:
                        result["kb_id"] = theme.id
                        result["theme_label"] = theme.label
                except policy.ProviderPolicyError as exc:
                    result = _failure_result(exc, "ingest")
                except Exception as exc:  # noqa: BLE001
                    _log_operation_failure(request, "ingest stream", exc)
                    result = {"error": "ingest failed", "ok": False}
                yield (
                    json.dumps(
                        {"done": True, "result": result},
                        ensure_ascii=False,
                    )
                    + "\n"
                ).encode()
            finally:
                if task.done():
                    _consume_task_result(task)

        return StreamingResponse(stream(), media_type="application/x-ndjson")

    async def reingest_stream_route(request: Request) -> StreamingResponse:
        from ..extract.provider import set_progress_callback

        body = await _read_large_json_object(request, max_bytes=INGEST_REQUEST_MAX_BYTES)
        # Re-ingest and regenerate extract with the server API (AED4-rev); an agent plugin re-opens a document with ``extract_stage(document_id=..., force=True)``.
        await _refuse_server_api_for_agent_plugin(request)
        theme, theme_settings, theme_svc = _get_theme_ctx(request, body)
        scope = request_auth_scope(request)
        target = str(body.get("target") or body.get("payload") or body.get("id") or body.get("doc_id") or "").strip()
        if not target:
            raise HTTPException(status_code=400, detail="target or payload required")
        expand_max = body.get("expand_max")
        format_arg = str(body.get("format") or "").strip() or None

        full_content = bool(body["full_content"]) if "full_content" in body else (bool(body["no_truncate"]) if "no_truncate" in body else True)
        effort = _validate_request_effort(theme_svc, theme_settings, str(body.get("effort") or "").strip() or None)
        untombstone = bool(body.get("untombstone", False))

        if untombstone:
            def _lift():
                conn = dbm.connect_existing(theme_settings.db_file)
                try:
                    return dbm.remove_tombstones(conn, target=target, kb_id=theme.id)
                finally:
                    conn.close()
            await asyncio.to_thread(_lift)

        _reserve_expensive_job()
        loop = asyncio.get_running_loop()
        events: asyncio.Queue[dict[str, Any]] = asyncio.Queue(
            maxsize=_PROGRESS_QUEUE_SIZE
        )

        def _enqueue_progress(event: dict[str, Any]) -> None:
            if not events.full():
                events.put_nowait(event)

        def on_progress(message: Any) -> None:
            try:
                if isinstance(message, dict):
                    loop.call_soon_threadsafe(_enqueue_progress, message)
                else:
                    loop.call_soon_threadsafe(
                        _enqueue_progress,
                        {"stage": "work", "msg": str(message)},
                    )
            except RuntimeError:
                pass

        def _run() -> Any:
            set_progress_callback(on_progress)
            try:
                conn = dbm.connect_existing(theme_settings.db_file)
                try:
                    matched = dbm.resolve_document_targets(conn, target=target, kb_id=theme.id)
                finally:
                    conn.close()

                if matched:
                    t_doc = matched[0]
                    res = theme_svc.regenerate_components(
                        doc_id=t_doc["id"],
                        refetch=not full_content,
                        refetch_full=full_content,
                        all_components=True,
                        force=True,
                        effort=effort,
                        format=format_arg,
                        on_progress=lambda stage, msg="": on_progress({"stage": stage, "msg": msg or stage}),
                    )
                    t_info = res.get("targets", [{}])[0] if res.get("targets") else {}
                    return {
                        "document_id": t_doc["id"],
                        "title": t_info.get("title") or t_doc.get("title") or target,
                        "updated": True,
                        "duplicate": False,
                        "summary": t_info.get("new_summary") or "",
                        "entities_created": t_info.get("entities_created", 0),
                        "entities_linked": t_info.get("entities_linked", 0),
                        "relations_added": t_info.get("relations_added", 0),
                        "full_content": full_content,
                        "effort": effort,
                        "kb_id": theme.id,
                        "theme_label": theme.label,
                    }
                else:
                    ingest_kwargs: dict[str, Any] = {
                        "source": "api-reingest",
                        "expand_max": expand_max,
                        "extraction_mode": "provider",
                        "full_content": full_content,
                    }
                    if effort is not None:
                        ingest_kwargs["effort"] = effort
                    if format_arg is not None:
                        ingest_kwargs["format"] = format_arg
                    rep = theme_svc.ingest(target, **ingest_kwargs)
                    rep_dict = report_to_dict(rep)
                    rep_dict["kb_id"] = theme.id
                    rep_dict["theme_label"] = theme.label
                    return rep_dict
            finally:
                set_progress_callback(None)

        try:
            task = asyncio.create_task(asyncio.to_thread(_run))
        except BaseException:
            _release_expensive_job()
            raise
        task.add_done_callback(_release_expensive_job)
        task.add_done_callback(_consume_task_result)

        async def stream() -> AsyncIterator[bytes]:
            try:
                while True:
                    if task.done() and events.empty():
                        await asyncio.sleep(0.01)
                        if events.empty():
                            break
                    try:
                        event = await asyncio.wait_for(events.get(), timeout=0.1)
                    except asyncio.TimeoutError:
                        continue
                    yield (json.dumps(event, ensure_ascii=False) + "\n").encode()
                try:
                    result = task.result()
                    if isinstance(result, IngestReport):
                        result = report_to_dict(result)
                    if isinstance(result, dict) and theme.id != 0:
                        result["kb_id"] = theme.id
                        result["theme_label"] = theme.label
                except Exception as exc:  # noqa: BLE001
                    _log_operation_failure(request, "reingest stream", exc)
                    result = _failure_result(exc, "reingest")
                yield (
                    json.dumps(
                        {"done": True, "result": result},
                        ensure_ascii=False,
                    )
                    + "\n"
                ).encode()
            finally:
                if task.done():
                    _consume_task_result(task)

        return StreamingResponse(stream(), media_type="application/x-ndjson")

    async def regenerate_stream_route(request: Request) -> Response:
        from ..extract.provider import set_progress_callback

        body = await _json_object(request)
        # Re-ingest and regenerate extract with the server API (AED4-rev); an agent plugin re-opens a document with ``extract_stage(document_id=..., force=True)``.
        await _refuse_server_api_for_agent_plugin(request)
        theme, theme_settings, theme_svc = _get_theme_ctx(request, body)
        scope = request_auth_scope(request)
        target = str(body.get("target") or body.get("payload") or body.get("id") or body.get("doc_id") or "").strip()
        doc_id = str(body.get("doc_id") or "").strip() or None
        token = str(body.get("token") or "").strip() or None
        if not target and not doc_id and not token:
            raise HTTPException(status_code=400, detail="target, doc_id, or token required")

        component = str(body.get("component") or "").strip().lower()
        all_comp = False
        summary = False
        detail = False
        graph = False
        if component in ("all", ""):
            all_comp = True
        elif component in ("detail", "format"):
            detail = True
        elif component == "summary":
            summary = True
        elif component == "graph":
            graph = True

        if body.get("all") or body.get("all_components"):
            all_comp = True
            summary = detail = graph = False
        elif body.get("detail"):
            detail = True
            all_comp = summary = graph = False
        elif body.get("summary"):
            summary = True
            all_comp = detail = graph = False
        elif body.get("graph"):
            graph = True
            all_comp = summary = detail = False

        dry_run = bool(body.get("dry_run", False))
        force = not dry_run
        refetch = bool(body.get("refetch", False))
        refetch_full = bool(body["refetch_full"]) if "refetch_full" in body else refetch
        effort = _validate_request_effort(theme_svc, theme_settings, str(body.get("effort") or "").strip() or None)
        format_arg = str(body.get("format") or "").strip() or None
        renditions = _regenerate_renditions(body, body_regenerated=bool(detail or graph or all_comp or refetch or refetch_full), full_extraction=bool(graph or all_comp or refetch or refetch_full), refetch=bool(refetch or refetch_full))

        _reserve_expensive_job()
        loop = asyncio.get_running_loop()
        events: asyncio.Queue[dict[str, Any]] = asyncio.Queue(
            maxsize=_PROGRESS_QUEUE_SIZE
        )

        def _enqueue_progress(event: dict[str, Any]) -> None:
            if not events.full():
                events.put_nowait(event)

        def on_progress(message: Any) -> None:
            try:
                if isinstance(message, dict):
                    loop.call_soon_threadsafe(_enqueue_progress, message)
                else:
                    loop.call_soon_threadsafe(
                        _enqueue_progress,
                        {"stage": "work", "msg": str(message)},
                    )
            except RuntimeError:
                pass

        def _run() -> Any:
            set_progress_callback(on_progress)
            try:
                res = theme_svc.regenerate_components(
                    target=target or None,
                    doc_id=doc_id,
                    token=token,
                    summary=summary,
                    detail=detail,
                    graph=graph,
                    all_components=all_comp,
                    refetch=refetch,
                    refetch_full=refetch_full,
                    force=force,
                    effort=effort,
                    format=format_arg,
                    renditions=renditions,
                    on_progress=lambda stage, msg="": on_progress({"stage": stage, "msg": msg or stage}),
                )
                if isinstance(res, dict) and theme.id != 0:
                    res["kb_id"] = theme.id
                    res["theme_label"] = theme.label
                return res
            finally:
                set_progress_callback(None)

        try:
            task = asyncio.create_task(asyncio.to_thread(_run))
        except BaseException:
            _release_expensive_job()
            raise
        task.add_done_callback(_release_expensive_job)
        task.add_done_callback(_consume_task_result)

        async def stream() -> AsyncIterator[bytes]:
            try:
                while True:
                    if task.done() and events.empty():
                        await asyncio.sleep(0.01)
                        if events.empty():
                            break
                    try:
                        event = await asyncio.wait_for(events.get(), timeout=0.1)
                    except asyncio.TimeoutError:
                        continue
                    yield (json.dumps(event, ensure_ascii=False) + "\n").encode()
                try:
                    result = task.result()
                    if isinstance(result, IngestReport):
                        result = report_to_dict(result)
                    if isinstance(result, dict) and theme.id != 0:
                        result["kb_id"] = theme.id
                        result["theme_label"] = theme.label
                except Exception as exc:  # noqa: BLE001
                    _log_operation_failure(request, "regenerate stream", exc)
                    result = _failure_result(exc, "regenerate")
                yield (
                    json.dumps(
                        {"done": True, "result": result},
                        ensure_ascii=False,
                    )
                    + "\n"
                ).encode()
            finally:
                if task.done():
                    _consume_task_result(task)

        return StreamingResponse(stream(), media_type="application/x-ndjson")

    async def entity_primary_label_route(request: Request) -> JSONResponse:
        body = await _json_object(request)
        theme, theme_settings = _get_theme_settings(request)
        entity_id = str(body.get("id") or "").strip()
        new_name = str(body.get("name") or "").strip()
        if not entity_id:
            raise HTTPException(status_code=400, detail="id required")
        if not new_name:
            raise HTTPException(status_code=400, detail="name required")
        language_kwargs = _entity_language_kwargs(request)

        def _select() -> dict[str, Any]:
            conn = dbm.connect_existing(theme_settings.db_file)
            try:
                try:
                    updated = dbm.select_entity_primary_label(conn, entity_id, new_name, kb_id=theme.id)
                except KeyError as e:
                    raise HTTPException(status_code=404, detail=scrub_exception(e))
                except ValueError as e:
                    raise HTTPException(status_code=400, detail=scrub_exception(e))

                from ..store.queries import node_detail as _detail

                rep = _detail(conn, updated.id, kb_id=theme.id, **language_kwargs)
                if rep is not None and theme.id != 0:
                    rep["kb_id"] = theme.id
                    rep["theme_label"] = theme.label
                return rep or {
                    "id": updated.id,
                    "name": updated.name,
                    "type": updated.type,
                    "aliases": updated.aliases,
                }
            finally:
                conn.close()

        result = await asyncio.to_thread(_select)
        return JSONResponse(result)

    async def rollback_resolution_route(request: Request) -> JSONResponse:
        body = await _json_object(request)
        theme, theme_settings, theme_svc = _get_theme_ctx(request, body)
        doc_id = str(body.get("document_id") or "").strip()
        entity_name = str(body.get("entity") or "").strip()
        if not doc_id:
            raise HTTPException(status_code=400, detail="document_id required")
        if not entity_name:
            raise HTTPException(status_code=400, detail="entity required")

        from ..extract.decision import get_resolution_log_from_meta, rollback_resolution

        def _do_rollback() -> dict[str, Any]:
            conn = dbm.connect_existing(theme_settings.db_file)
            try:
                doc = dbm.get_document(conn, doc_id, kb_id=theme.id)
                if not doc:
                    raise HTTPException(status_code=404, detail="document not found")
                decisions = get_resolution_log_from_meta(doc.meta)
                target_dec = None
                for d in decisions:
                    if d.entity == entity_name and d.decision == "MERGE" and not getattr(d, "rolled_back", False):
                        target_dec = d
                        break
                if not target_dec:
                    return {"ok": False, "error": "no eligible merge decision found to rollback"}

                success = rollback_resolution(conn, target_dec, kb_id=theme.id)
                if success:
                    raw_log = (doc.meta or {}).get("resolution_log") or []
                    for item in raw_log:
                        if isinstance(item, dict) and item.get("entity") == entity_name and item.get("decision") == "MERGE":
                            item["rolled_back"] = True
                            item["decision"] = "ROLLED_BACK"
                            item["reason"] = (item.get("reason", "") + " (롤백됨)").strip()
                    dbm.update_document_meta(conn, doc_id, doc.meta, kb_id=theme.id)
                    return {"ok": True, "entity": entity_name}
                return {"ok": False, "error": "rollback execution failed"}
            finally:
                conn.close()

        res = await asyncio.to_thread(_do_rollback)
        return JSONResponse(res)

    async def resolution_decisions_route(request: Request) -> JSONResponse:
        theme, theme_settings = _get_theme_settings(request)
        try:
            limit = min(500, max(1, int(request.query_params.get("limit", 100))))
        except (ValueError, TypeError):
            limit = 100
        try:
            offset = max(0, int(request.query_params.get("offset", 0)))
        except (ValueError, TypeError):
            offset = 0

        from ..extract.decision import get_all_resolution_decisions

        def _fetch() -> list[dict[str, Any]]:
            conn = dbm.connect_existing(theme_settings.db_file)
            try:
                return get_all_resolution_decisions(conn, limit=limit, offset=offset, kb_id=theme.id)
            finally:
                conn.close()

        decisions = await asyncio.to_thread(_fetch)
        return JSONResponse({"ok": True, "decisions": decisions, "limit": limit, "offset": offset})

    async def create_share_route(request: Request) -> JSONResponse:
        body = await _json_object(request)
        theme, theme_settings = _get_theme_settings(request)
        document_id = str(body.get("doc_id") or "").strip()
        if not document_id:
            raise HTTPException(status_code=400, detail="doc_id required")

        include_hidden = _sees_hidden(request, theme)

        def _share(settings: Settings, target_theme_info: KnowledgeBaseInfo) -> tuple[str, str | None]:
            conn = dbm.connect_existing(settings.db_file)
            try:
                row = dbm.get_document_row(conn, document_id, kb_id=target_theme_info.id)
                if row is None:
                    return ("not_found", None)
                if not include_hidden and bool(row["hidden"]):
                    return ("not_found", None)
                doc_status = str(row["extraction_status"] or "extracted") if "extraction_status" in row.keys() else "extracted"
                if doc_status == "pending":
                    return ("not_extracted" if include_hidden else "not_found", None)
                return ("ok", dbm.create_doc_share(conn, document_id, kb_id=target_theme_info.id))
            finally:
                conn.close()

        share_status, token = await asyncio.to_thread(_share, theme_settings, theme)
        target_kb_id = theme.id

        if share_status == "not_extracted":
            return JSONResponse({"error": "document_not_extracted"}, status_code=409)
        if share_status != "ok" or not token:
            raise HTTPException(status_code=404, detail="document not found")
        return JSONResponse({"token": token, "path": permalinks.permalink_path(token), "link_access": True, "kb_id": target_kb_id})

    async def stop_share_route(request: Request) -> JSONResponse:
        """``DELETE /share``: set link access of a document to 0 (PERMALINK_UNIFICATION_DESIGN.md U4). The permalink stays."""
        body = await _json_object(request)
        theme, theme_settings = _get_theme_settings(request)
        document_id = str(body.get("doc_id") or "").strip()
        if not document_id:
            raise HTTPException(status_code=400, detail="doc_id required")

        def _stop() -> str | None:
            conn = dbm.connect_existing(theme_settings.db_file)
            try:
                if dbm.get_document_row(conn, document_id, kb_id=theme.id) is None:
                    return None
                token = permalinks.ensure_document(conn, document_id, theme.id)
                dbm.stop_doc_share(conn, document_id)
                return token
            finally:
                conn.close()

        token = await asyncio.to_thread(_stop)
        if token is None:
            raise HTTPException(status_code=404, detail="document not found")
        return JSONResponse({"token": token, "path": permalinks.permalink_path(token), "link_access": False, "kb_id": theme.id})

    def _workspace_path(kb: KnowledgeBaseInfo) -> str | None:
        """The workspace path of a knowledge base: ``/kb/{number}/`` for a shared one, ``/@{username}/`` for a personal one. None when it has no path now."""
        if kb.is_shared:
            return kb_base_path(kb.number) if kb.number is not None else None
        try:
            owner = namespace_directory.account(int(kb.account_id or 0))
        except accounts_store.AccountNotFound:
            return None
        if owner.status != "active" or not owner.username:
            return None
        return f"/@{owner.username}/"

    def _principal_is_kb_member(principal: Principal | None, kb: KnowledgeBaseInfo) -> bool:
        """True for the account of a personal knowledge base and for an active member of a shared one (PERMALINK_UNIFICATION_DESIGN.md Section 6 rule 4). ``principal`` is the validated session of the caller (``resolve_optional_session_principal``). A knowledge base without a workspace path has no member (``_workspace_path``)."""
        if principal is None or principal.account_id is None or principal.scope not in ("owner", "write", "readonly"):
            return False
        if _workspace_path(kb) is None:
            return False
        if kb.is_personal:
            return principal.account_id == kb.account_id
        if not kb.is_shared:
            return False
        conn = dbm.connect_existing(s.db_file, readonly=True)
        try:
            row = kb_collab.get_membership(conn, kb.id, principal.account_id)
        finally:
            conn.close()
        return row is not None and str(row["state"]) == "active"

    async def _dispatch_workspace(request: Request, path: str, query: str) -> tuple[int, list[tuple[bytes, bytes]], bytes]:
        """Give the request to the public application again, as a ``GET`` of a workspace path with the credentials of the caller. The result is the status, the headers, and the body. The mark ``claire.permalink_dispatch`` tells the workspace route that the query is not a link from outside. The inner request does not go through the listener wrappers (``security.wrap_listeners``): the outer request passed them, and its ``client`` is already the peer address."""
        outer = request.app.state.permalink_public_app
        source = request.scope
        scope = {
            "type": "http", "asgi": source.get("asgi", {"version": "3.0"}), "http_version": source.get("http_version", "1.1"), "method": "GET",
            "scheme": source.get("scheme", "http"), "server": source.get("server"), "client": source.get("client"), "root_path": "",
            "path": path, "raw_path": path.encode("utf-8"), "query_string": query.encode("utf-8"),
            # Without ``Accept-Encoding``: the caller of this function reads and changes the body, thus the inner answer must not be compressed. The answer of the outer request is compressed on its way out.
            "headers": [(k, v) for k, v in source.get("headers", []) if k.lower() not in (b"content-length", b"content-type", b"accept-encoding")],
            "claire.permalink_dispatch": True,
        }
        result: dict[str, Any] = {"status": 500, "headers": [], "body": b""}

        async def _receive() -> dict[str, Any]:
            return {"type": "http.request", "body": b"", "more_body": False}

        async def _send(message: dict[str, Any]) -> None:
            if message["type"] == "http.response.start":
                result["status"] = int(message["status"])
                result["headers"] = list(message.get("headers", []))
            elif message["type"] == "http.response.body":
                result["body"] += message.get("body", b"")

        await outer(scope, _receive, _send)
        return result["status"], result["headers"], result["body"]

    def _passed_response(status: int, headers: list[tuple[bytes, bytes]], body: bytes) -> Response:
        response = Response(content=body, status_code=status)
        for key, value in headers:
            if key.lower() != b"content-length":
                response.headers.append(key.decode("latin-1"), value.decode("latin-1"))
        return response

    async def _caller_is_member(request: Request, kb: KnowledgeBaseInfo) -> bool:
        """True when the caller is a member of the knowledge base. The route is public, thus the authentication layer validates no credential for it: the route validates the session cookie itself."""
        principal = await resolve_optional_session_principal(runtime_cfg, request.scope)
        return await asyncio.to_thread(_principal_is_kb_member, principal, kb)

    async def _workspace_view(request: Request, kb: KnowledgeBaseInfo, *, token: str, kind: str, target: str, readable: bool) -> Response:
        """The workspace of the knowledge base with the item open, at the address of the item (Section 6 rule 4). An answer that is not the workspace page (sign-in redirect, 404) goes to the caller as it is (rule 7).

        ``readable`` false: the caller cannot read the item. Then the request to the workspace path has no item, and the answer gets no mark: the internal ID of the item does not go to this caller."""
        path = _workspace_path(kb)
        if path is None:
            return PlainTextResponse("Not Found", status_code=404)
        from urllib.parse import quote as _quote

        query = (("doc=" if kind == "document" else "node=") + _quote(target, safe="")) if readable else ""
        status, headers, body = await _dispatch_workspace(request, path, query)
        content_type = next((v.decode("latin-1") for k, v in headers if k.lower() == b"content-type"), "")
        if readable and status == 200 and content_type.startswith("text/html"):
            mark = f'<meta name="claire-open-item" content="{html.escape(kind, quote=True)}:{html.escape(target, quote=True)}"/><link rel="canonical" href="{html.escape(permalinks.path_of("entity" if kind == "entity" else "document", token), quote=True)}"/>'.encode("utf-8")
            body = body.replace(b"</head>", mark + b"</head>", 1)
        response = _passed_response(status, headers, body)
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        return response

    def _wants_activitypub_only(request: Request) -> bool:
        return prefers_activitypub(request.headers.get("accept", ""))

    # The mark of a Silvercord page for a viewer with an account: the scripts of the page ask for the translation state only with it, thus a visitor sends no request (FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md unit FNU4).
    VIEWER_ACCOUNT_META = '<meta name="claire-viewer-account" content="1"/>'

    def _viewer_has_account(principal: Any) -> bool:
        return principal is not None and principal.account_id is not None and principal.scope != "anonymous"

    def _own_server_reply_target(iri: str) -> tuple[str | None] | None:
        """Resolve a reply target of a note to an address of this server (PERMALINK_UNIFICATION_DESIGN.md PR-D5, U10). ``None``: the IRI is not an object of this server. ``(None,)``: it is one, but its target is not public now (private, removed, hidden, or unknown), thus no link. ``(path,)``: the ``/silvercord/{token}`` path of a ``public`` or ``unlisted`` note, or of a published document that is not hidden in a public knowledge base."""
        from ..store import federation_notes as notes_store

        origins = [o.rstrip("/") for o in dict.fromkeys([runtime_cfg.public_origin, getattr(s, "public_url", "") or ""]) if o]
        conn = dbm.connect_existing(s.db_file, readonly=True)
        client = _open_optional_client_readonly()
        try:
            public_id = next((pid for pid in (portable.local_object_public_id(conn, o, iri, client_conn=client) for o in origins) if pid is not None), None)
            if public_id is None:
                return None
            if client is not None:
                note = notes_store.get_note(client, public_id)
                if note is not None:
                    if note.deleted_at is not None or note.visibility not in ("public", "unlisted"):
                        return (None,)
                    token = permalinks.token_of(conn, "note", public_id)
                    return (None,) if token is None else (permalinks.permalink_path(token),)
            row = conn.execute(
                "SELECT o.document_id, d.id FROM federation_objects o JOIN knowledge_bases k ON k.id = o.kb_id JOIN documents d ON d.id = o.document_id AND d.kb_id = o.kb_id "
                "WHERE o.public_id=? AND o.withdrawn_at IS NULL AND k.is_public=1 AND COALESCE(d.hidden, 0)=0 AND COALESCE(d.extraction_status, 'extracted') != 'pending'",
                (public_id,),
            ).fetchone()
            if row is None:
                return (None,)
            token = permalinks.token_of(conn, "document", str(row[0]))
            row_link = None if token is None else permalinks.resolve(conn, token)
            if token is None or row_link is None or row_link.gone_at is not None:
                return (None,)
            return (permalinks.permalink_path(token),)
        finally:
            conn.close()
            if client is not None:
                client.close()

    def _note_item_page(found: permalinks.Permalink, *, viewer_account: bool = False) -> Response:
        """The item view of a note (PERMALINK_UNIFICATION_DESIGN.md Section 6): the author, the time, and the text. A note is public. ``viewer_account``: the viewer has an account of this server; the page then has the mark for the translation control and is not for a shared cache."""
        import nh3

        from ..store import federation_notes as notes_store

        client = _open_optional_client_readonly()
        if client is None:
            return PlainTextResponse("Not Found", status_code=404)
        try:
            note = notes_store.get_note(client, int(found.target))
        finally:
            client.close()
        if note is None:
            return PlainTextResponse("Not Found", status_code=404)
        if note.deleted_at is not None:
            return PlainTextResponse("Gone", status_code=410)
        if note.visibility not in ("public", "unlisted"):
            return PlainTextResponse("Not Found", status_code=404)
        try:
            author = namespace_directory.account(int(note.account_id))
        except accounts_store.AccountNotFound:
            return PlainTextResponse("Not Found", status_code=404)
        if author.status != "active" or not author.username:
            return PlainTextResponse("Not Found", status_code=404)
        origin = s.public_url.rstrip("/") if getattr(s, "public_url", "") else ""
        display_name = author.display_name or author.username
        excerpt = " ".join(str(note.summary or note.content_text or "").split())[:160]
        # The mentions at the start of the first paragraph show as a row of mentions above the text (owner request 2026-12-02), and above a closed content warning too (owner decision 2026-12-02).
        from ..federation.lead_mentions import lead_mentions_html, split_lead_mentions

        lead, rest = split_lead_mentions(note.content_html)
        # The row is made here with escaped values and http(s) addresses only; the rest of the note goes through nh3 as before.
        row = lead_mentions_html(lead, label=_t("post.mention.row_label"))
        # The body element names the language of the note for browsers and assistive technology, or lang="" to isolate unlabelled notes from <html lang>. The script of the page changes it while a translation shows (silvercord_opinions.js).
        from . import usercontent
        from ..translation.detect import normalize_bcp47

        lang_attr = f' lang="{html.escape(normalize_bcp47(note.language) or "", quote=True)}"'
        body = f'<div class="ni-body cb-prose" id="ni-body"{lang_attr}>{usercontent.mark_bare_url_links(nh3.clean(rest if lead else note.content_html))}</div>'
        if note.sensitive:
            # ``data-cw-template`` is the text of the content warning with the slot of the summary: the script of the page puts the translated summary into it.
            body = f'<details class="ni-cw" data-cw-template="{html.escape(_t("home.timeline.cw_prefix", summary="{summary}"), quote=True)}"><summary>{html.escape(_t("home.timeline.cw_prefix", summary=note.summary or ""))}</summary>{body}</details>'
        body = row + body
        reply = ""
        if note.in_reply_to_iri:
            # Only an http(s) IRI becomes a link; another value shows as text (security review 2026-12-14, XSS-3).
            reply_target = html.escape(note.in_reply_to_iri)
            own_reply = _own_server_reply_target(note.in_reply_to_iri.strip())
            if own_reply is not None:
                # An object of this server: a public target links to its permalink, any other target shows as text without a link (PR-D5, U10). The object path of a private or removed item is never a link.
                own_path = own_reply[0]
                if own_path is not None:
                    own_href = permalinks.permalink_url(origin, own_path.rsplit("/", 1)[-1]) if origin else own_path
                    reply_target = f'<a href="{html.escape(own_path, quote=True)}" rel="nofollow">{html.escape(own_href)}</a>'
            elif urlsplit(note.in_reply_to_iri.strip()).scheme.lower() in ("http", "https"):
                reply_target = f'<a href="{html.escape(note.in_reply_to_iri.strip(), quote=True)}" rel="nofollow noopener noreferrer">{reply_target}</a>'
            reply = f'<div class="ni-reply">{html.escape(_t("home.note_page.reply_to"))}: {reply_target}</div>'
        from ..i18n import browser_catalog_json

        # An unlisted note is for the ones who have its address: search engines must not index it (PR-D5). A public note is indexable.
        robots = "noindex, nofollow" if note.visibility == "unlisted" else "index, follow"
        locale = get_locale()
        published_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(float(note.published_at)))
        template_path = Path(__file__).resolve().parent / "templates" / "note_item.html"
        page = string.Template(template_path.read_text(encoding="utf-8")).safe_substitute(
            lang=html.escape(locale, quote=True),
            title=html.escape(f"{display_name}: {excerpt[:80]}", quote=True),
            robots=robots,
            description=html.escape(excerpt, quote=True),
            url=html.escape(permalinks.permalink_url(origin, found.token) if origin else permalinks.permalink_path(found.token), quote=True),
            object_url=html.escape(f"{origin}{portable.object_portable_path(note.public_id, portable_did=author.portable_did, portable_path=note.portable_path)}", quote=True),
            # The address and the language of the note for the translation control (``POST /api/translations`` finds the note by this address).
            translation_object=html.escape(f"{runtime_cfg.public_origin}{portable.default_portable_object_path(note.public_id)}", quote=True),
            translation_language=html.escape(note.language or "", quote=True),
            display_name=html.escape(display_name),
            handle=html.escape(f"@{author.username}"),
            home_path=html.escape(f"/@{author.username}/", quote=True),
            kind_label=html.escape(_t("home.timeline.kind_note")),
            reply=reply,
            body=body,
            published_iso=published_iso,
            edited="" if note.edited_at is None else f'<span class="ni-chip">{html.escape(_t("home.timeline.edited"))}</span>',
            opinions_title=html.escape(_t("share.sc.tab_opinions")),
            opinions_url=html.escape(f"{permalinks.permalink_path(found.token)}/opinions", quote=True),
            i18n_catalog_json=browser_catalog_json(locale, scope="share"),
        )
        if viewer_account:
            page = page.replace("</head>", VIEWER_ACCOUNT_META + "</head>", 1)
            return HTMLResponse(page, headers={"Referrer-Policy": "strict-origin-when-cross-origin", "Vary": "Accept, Cookie", "Cache-Control": "private, no-store", "X-Robots-Tag": robots})
        return HTMLResponse(page, headers={"Referrer-Policy": "strict-origin-when-cross-origin", "Vary": "Accept", "X-Robots-Tag": robots})

    def _note_object_path(public_id: int) -> str | None:
        from ..store import federation_notes as notes_store

        client = _open_optional_client_readonly()
        if client is None:
            return portable.default_portable_object_path(public_id)
        try:
            note = notes_store.get_note(client, public_id)
        finally:
            client.close()
        if note is None:
            return portable.default_portable_object_path(public_id)
        if note.visibility not in ("public", "unlisted"):
            return None
        try:
            author = namespace_directory.account(int(note.account_id))
        except accounts_store.AccountNotFound:
            return portable.default_portable_object_path(public_id)
        return portable.object_portable_path(public_id, portable_did=author.portable_did, portable_path=note.portable_path)

    def _load_document_permalink(token: str, *, entity_language: str | None = None, with_detail: bool = False) -> tuple[permalinks.Permalink | None, dict[str, Any] | None, bool, bool]:
        from ..store.queries import document_detail

        conn = dbm.connect_existing(s.db_file)
        try:
            found = permalinks.resolve(conn, token)
            if found is None or found.kind != "document":
                return found, None, False, False
            row = dbm.get_document_row(conn, found.target, kb_id=dbm.kb_or_any(found.kb_id))
            if row is None:
                if found.gone_at is None:
                    permalinks.mark_gone(conn, "document", found.target)
                    conn.commit()
                return found, None, True, False
            is_pending = str((row["extraction_status"] if "extraction_status" in row.keys() else None) or "extracted") == "pending"
            if with_detail:
                detail = document_detail(conn, found.target, include_hidden=True, kb_id=found.kb_id, entity_language=entity_language)
            else:
                detail = {"id": str(row["id"]), "title": str(row["title"] or ""), "hidden": bool(row["hidden"])}
            return found, detail, False, is_pending
        finally:
            conn.close()

    def _build_silvercord_graph_payload(conn: sqlite3.Connection, *, found: permalinks.Permalink, kb: KnowledgeBaseInfo, doc_title: str, is_member: bool, readable_kb: bool, entity_language: str | None, can_edit_worldview: bool = False) -> dict[str, Any]:
        from ..ontology.label_language import display_names
        from ..ontology.wikidata import _entity_same_as_qid
        from ..store.queries import _entity_worldview_sources, _excluded_document_ids, _observation_worldview_details, active_relations, mixed_ids_for_view, unit_worldview_reader

        include_hidden = is_member
        scope = "full" if (is_member or readable_kb) else "link_only"
        hidden_doc_ids = _excluded_document_ids(conn, include_hidden=include_hidden, kb_id=kb.id)
        all_ents = dbm.all_entities(conn, kb_id=kb.id)
        all_rels = active_relations(conn, kb_id=kb.id, include_hidden=include_hidden, hidden_doc_ids=hidden_doc_ids)

        visible_ents_by_id: dict[str, Any] = {}
        visible_sources_by_id: dict[str, list[str]] = {}
        for ent in all_ents:
            sources = list(ent.sources or [])
            if not include_hidden and hidden_doc_ids and sources:
                valid_sources = [src for src in sources if src not in hidden_doc_ids]
                if not valid_sources:
                    continue
                visible_sources_by_id[ent.id] = valid_sources
            else:
                visible_sources_by_id[ent.id] = sources
            visible_ents_by_id[ent.id] = ent

        visible_rels = [rel for rel in all_rels if rel["source_id"] in visible_ents_by_id and rel["target_id"] in visible_ents_by_id]
        degrees: Counter[str] = Counter()
        for rel in visible_rels:
            degrees[rel["source_id"]] += 1
            degrees[rel["target_id"]] += 1

        names_by_id = {eid: display_names(ent.name, ent.aliases or [], entity_language) for eid, ent in visible_ents_by_id.items()}
        doc_ent_ids = [eid for eid, srcs in visible_sources_by_id.items() if found.target in srcs]
        doc_ent_set = set(doc_ent_ids)
        doc_ent_ids.sort(key=lambda eid: (-degrees.get(eid, 0), names_by_id[eid][0].lower(), names_by_id[eid][0], eid))
        ring1_ids = doc_ent_ids[:24]
        ring1_set = set(ring1_ids)
        unshown_r1 = max(0, len(doc_ent_ids) - 24)

        r2_connected: dict[str, set[str]] = {}
        for rel in visible_rels:
            if rel["source_id"] in ring1_set and rel["target_id"] not in doc_ent_set:
                r2_connected.setdefault(rel["target_id"], set()).add(rel["source_id"])
            if rel["target_id"] in ring1_set and rel["source_id"] not in doc_ent_set:
                r2_connected.setdefault(rel["source_id"], set()).add(rel["target_id"])
        r2_candidate_ids = sorted(r2_connected.keys(), key=lambda eid: (-degrees.get(eid, 0), names_by_id[eid][0].lower(), names_by_id[eid][0], eid))
        ring2_ids = r2_candidate_ids[:12]
        unshown_r2 = max(0, len(r2_candidate_ids) - 12)

        rendered_ids = ring1_ids + ring2_ids
        rendered_set = set(rendered_ids)
        # The effective worldviews of the units (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md rules U5 and U9, Section 16): the view marks a real, fictional, or mixed entity and each fictional statement.
        unit_wv = unit_worldview_reader(conn, kb.id)
        mixed_ids = mixed_ids_for_view(conn, kb.id, rendered_ids)
        wv_sources = _entity_worldview_sources(conn, kb.id, rendered_ids) if scope == "full" else {}
        id_map = {eid: f"e{idx}" for idx, eid in enumerate(rendered_ids)} if scope == "link_only" else {eid: eid for eid in rendered_ids}

        pair_edges: dict[tuple[str, str], dict[str, Any]] = {}
        for rel in visible_rels:
            src_id = rel["source_id"]
            tgt_id = rel["target_id"]
            if src_id in rendered_set and tgt_id in rendered_set and src_id != tgt_id:
                pair_key = (src_id, tgt_id) if src_id < tgt_id else (tgt_id, src_id)
                existing = pair_edges.get(pair_key)
                if existing is None or (existing["provisional"] and not bool(rel["provisional"])):
                    edge_item: dict[str, Any] = {
                        "from": id_map[src_id],
                        "to": id_map[tgt_id],
                        "rel": str(rel["type"]),
                        "provisional": bool(rel["provisional"]),
                        "worldview": unit_wv(rel.get("worldview")),
                        "worldview_disputed": bool(rel.get("worldview_disputed", False)),
                    }
                    if scope == "full":
                        edge_item["proposition_id"] = rel.get("proposition_id")
                        edge_item["worldview_source"] = rel.get("worldview_source")
                    pair_edges[pair_key] = edge_item

        candidate_doc_ids: set[str] = set()
        for eid in doc_ent_ids:
            candidate_doc_ids.update(visible_sources_by_id.get(eid, []))
        for eid in rendered_ids:
            candidate_doc_ids.update(visible_sources_by_id.get(eid, []))
        candidate_doc_ids.discard(found.target)
        if not include_hidden and hidden_doc_ids:
            candidate_doc_ids -= hidden_doc_ids

        doc_rows_by_id: dict[str, tuple[str, str]] = {}
        if candidate_doc_ids:
            chunk_list = sorted(candidate_doc_ids)
            for start in range(0, len(chunk_list), 500):
                chunk = chunk_list[start:start + 500]
                marks = ",".join("?" for _ in chunk)
                sql = f"SELECT id, title, source_type FROM documents WHERE kb_id=? AND id IN ({marks})"
                if not include_hidden:
                    sql += " AND COALESCE(hidden, 0)=0 AND COALESCE(extraction_status, 'extracted') != 'pending'"
                for drow in conn.execute(sql, (kb.id, *chunk)):
                    doc_rows_by_id[str(drow["id"])] = (str(drow["title"] or "(제목 없음)"), str(drow["source_type"] or ""))

        def _entity_item(eid: str, *, connected_r1_real_ids: set[str] | None = None) -> dict[str, Any]:
            ent = visible_ents_by_id[eid]
            shown_name, other_names = names_by_id[eid]
            obs_details = _observation_worldview_details(conn, eid, kb_id=kb.id)
            seen_other: set[str] = set()
            unique_other_ids: list[str] = []
            for did in visible_sources_by_id.get(eid, []):
                if did != found.target and did in doc_rows_by_id and did not in seen_other:
                    seen_other.add(did)
                    unique_other_ids.append(did)
            if scope == "full":
                ent_token = permalinks.ensure_entity(conn, eid)
                entity_path = permalinks.entity_path(ent_token) if ent_token else None
                other_docs = [{"title": doc_rows_by_id[did][0], "path": permalinks.permalink_path(permalinks.ensure_document(conn, did, kb.id))} for did in unique_other_ids[:5]]
                hidden_other_docs_count = 0
            else:
                ent_token = permalinks.token_of(conn, "entity", eid)
                entity_path = permalinks.entity_path(ent_token) if (ent_token and permalinks.link_access(conn, "entity", eid)) else None
                other_docs = []
                hidden_other_docs_count = len(unique_other_ids)
            ent_worldview = unit_wv(ent.worldview)
            item: dict[str, Any] = {
                "id": id_map[eid],
                "label": shown_name,
                "group": ent.type,
                "degree": degrees.get(eid, 0),
                "aliases": other_names,
                "observations": list(ent.observations or []),
                "observation_worldviews": [unit_wv((obs_details.get(obs) or {}).get("worldview")) for obs in ent.observations or []],
                "observation_worldview_disputed": [bool((obs_details.get(obs) or {}).get("worldview_disputed", False)) for obs in ent.observations or []],
                "worldview": ent_worldview,
                "mixed": eid in mixed_ids,
                "entity_path": entity_path,
                "other_docs": other_docs,
                "hidden_other_docs_count": hidden_other_docs_count,
            }
            if scope == "full":
                item["worldview_source"] = wv_sources.get(eid)
                item["observation_proposition_ids"] = [(obs_details.get(obs) or {}).get("id") for obs in ent.observations or []]
                item["observation_worldview_sources"] = [(obs_details.get(obs) or {}).get("worldview_source") for obs in ent.observations or []]
                item["wikidata_qid"] = _entity_same_as_qid({"props": ent.props}) if ent_worldview == "real" else None
            if connected_r1_real_ids is not None:
                item["connected_r1"] = [id_map[r1_id] for r1_id in ring1_ids if r1_id in connected_r1_real_ids]
            return item

        shared_counts: Counter[str] = Counter()
        for eid in doc_ent_ids:
            for did in set(visible_sources_by_id.get(eid, [])):
                if did != found.target and did in doc_rows_by_id:
                    shared_counts[did] += 1
        if scope == "full":
            top_shared = sorted(shared_counts.items(), key=lambda pair: (-pair[1], pair[0]))[:5]
            shared_docs = [
                {
                    "title": doc_rows_by_id[did][0],
                    "path": permalinks.permalink_path(permalinks.ensure_document(conn, did, kb.id)),
                    "shared_count": count,
                    "source_type": doc_rows_by_id[did][1],
                }
                for did, count in top_shared
            ]
            hidden_shared_docs_count = 0
            conn.commit()
        else:
            shared_docs = []
            hidden_shared_docs_count = len(shared_counts)

        payload: dict[str, Any] = {
            "scope": scope,
            "document": {"token": found.token, "title": doc_title},
            "ring1": [_entity_item(eid) for eid in ring1_ids],
            "ring2": [_entity_item(eid, connected_r1_real_ids=r2_connected[eid]) for eid in ring2_ids],
            "edges": list(pair_edges.values()),
            "unshown_r1": unshown_r1,
            "unshown_r2": unshown_r2,
            "shared_docs": shared_docs,
            "hidden_shared_docs_count": hidden_shared_docs_count,
            "can_edit_worldview": bool(scope == "full" and can_edit_worldview),
        }
        if scope == "full":
            payload["kb_number"] = "personal" if kb.is_personal else (ids.format_public_id(kb.number) if kb.number is not None else None)
        return payload

    # The documents of the picker group "같은 출처 · 이 서버" (DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md Section 5.10 rule 10): the newest publications first.
    SAME_SOURCE_DOCUMENTS_MAX = 30

    async def permalink_route(request: Request) -> Response:
        """``GET /silvercord/{token}``: the one address of a document, a note, or an entity (PERMALINK_UNIFICATION_DESIGN.md Section 6)."""
        return await _document_permalink_page(request, rendition=None)

    async def permalink_rendition_route(request: Request) -> Response:
        """``GET /silvercord/{token}/renditions/{template}``: one other rendition of the document (DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md Section 5.8). The template ``standard`` is the 대표 정리본, whose address is the document: 308. A template outside the set, or one that the document does not have, gives 404."""
        token = str(request.path_params.get("token", ""))
        template = str(request.path_params.get("template", ""))
        if not permalinks.plausible_token(token) or template not in RENDITION_TEMPLATE_IDS:
            return PlainTextResponse("Not Found", status_code=404)
        if template == PRIMARY_RENDITION_TEMPLATE:
            return RedirectResponse(permalinks.permalink_path(token), status_code=308)
        return await _document_permalink_page(request, rendition=template)

    async def _document_permalink_page(request: Request, *, rendition: str | None) -> Response:
        """The page of a permalink. ``rendition``: a template that is not the 대표 정리본 (the sub-path of Section 5.8), else ``None``."""
        token = str(request.path_params.get("token", ""))
        if not permalinks.plausible_token(token):
            return PlainTextResponse("Not Found", status_code=404)

        viewer_principal = await resolve_optional_session_principal(runtime_cfg, request.scope)
        entity_language = viewer_principal.entity_language if viewer_principal is not None else None
        found, document, gone, pending = await asyncio.to_thread(_load_document_permalink, token, entity_language=entity_language, with_detail=True)
        if found is None:
            return PlainTextResponse("Not Found", status_code=404)
        if found.alias is not None:
            # A sub-path takes the alias of the document token (Section 5.8 rule 2).
            return RedirectResponse(permalinks.permalink_path(found.token) + (f"/renditions/{rendition}" if rendition else ""), status_code=308)
        if found.gone_at is not None or gone:
            return PlainTextResponse("Gone", status_code=410)
        if found.kind == "note" and rendition is not None:
            return PlainTextResponse("Not Found", status_code=404)
        if found.kind == "note":
            if _wants_activitypub_only(request):
                # An ActivityPub client at the permalink goes to the object ID (design U11). 303: the permalink did not move.
                target_path = await asyncio.to_thread(_note_object_path, int(found.target))
                if target_path is None:
                    return PlainTextResponse("Not Found", status_code=404)
                return RedirectResponse(target_path, status_code=303, headers={"Vary": "Accept"})
            return await asyncio.to_thread(lambda: _note_item_page(found, viewer_account=_viewer_has_account(viewer_principal)))
        if found.kind != "document" or document is None:
            # An entity is not at this path: Silvercord is only for ActivityPub object kinds, and the address of an entity is ``/entity/{token}``. No fallback.
            return PlainTextResponse("Not Found", status_code=404)
        try:
            kb = theme_mgr.get_kb(int(found.kb_id or 0))
        except KnowledgeBaseNotFound:
            return PlainTextResponse("Not Found", status_code=404)
        is_member = await asyncio.to_thread(_principal_is_kb_member, viewer_principal, kb)
        if not is_member and (pending or document.get("hidden")):
            # A document that only its members see (not extracted, or hidden) does not exist for another caller.
            return PlainTextResponse("Not Found", status_code=404)
        readable_kb = _kb_decide(request, kb, "read") == "allow"
        if not is_member and not readable_kb and not found.link_access:
            return await _workspace_view(request, kb, token=found.token, kind="document", target=found.target, readable=False)

        def _publication() -> tuple[int | None, float | None, str, str, int | None, str | None, str | None]:
            # The published object of the document while its knowledge base is public (its public ID and the time of the publication), the account of a personal knowledge base (USERNAME, display name) for the citation tags, and the published object of the selected rendition. A withdrawn object (PUBLISH_VIEW_AND_PREVIEW_DESIGN.md PV7) exists, so its ID is in the answer; it is not a publication, so it gives no time.
            conn = dbm.connect_existing(s.db_file, readonly=True)
            try:
                row = conn.execute("SELECT public_id, CASE WHEN withdrawn_at IS NULL THEN published_at END, portable_path, account_id FROM federation_objects WHERE kb_id=? AND document_id=?", (kb.id, found.target)).fetchone() if kb.is_public else None
                account = conn.execute("SELECT username, display_name, portable_did FROM accounts WHERE id=? AND status='active'", (kb.account_id,)).fetchone() if (kb.is_personal and kb.account_id is not None) else None
                owner_did = None if account is None or account[2] is None else str(account[2])
                if owner_did is None and row is not None and row[3] is not None:
                    did_row = conn.execute("SELECT portable_did FROM accounts WHERE id=?", (int(row[3]),)).fetchone()
                    owner_did = None if did_row is None or did_row[0] is None else str(did_row[0])
                doc_object_id = None if row is None else int(row[0])
                doc_portable_path = None if row is None or row[2] is None else str(row[2])
                doc_object_path = None if doc_object_id is None else portable.object_portable_path(doc_object_id, portable_did=owner_did, portable_path=doc_portable_path)
                rendition_object_id: int | None = None
                rendition_object_path: str | None = None
                if rendition is not None:
                    from .accounts_routes import rendition_marks

                    target = rendition_marks.local_rendition_object(conn, kb_id=kb.id, document_id=found.target, template=rendition, include_withdrawn=True)
                    if target is not None:
                        rendition_object_id = target[0]
                        rend_owner_did = owner_did
                        if rend_owner_did is None:
                            rend_did_row = conn.execute("SELECT portable_did FROM accounts WHERE id=?", (int(target[1]),)).fetchone()
                            rend_owner_did = None if rend_did_row is None or rend_did_row[0] is None else str(rend_did_row[0])
                        rendition_object_path = portable.object_portable_path(rendition_object_id, portable_did=rend_owner_did)
                return (doc_object_id, None if row is None or row[1] is None else float(row[1]), str((account[0] if account else "") or ""), str((account[1] if account else "") or ""), rendition_object_id, doc_object_path, rendition_object_path)
            finally:
                conn.close()

        object_id, published_at, owner_username, owner_name, rendition_object_id, doc_object_path, rendition_object_path = await asyncio.to_thread(_publication) if (is_member or readable_kb) else (None, None, "", "", None, None, None)

        def _renditions() -> tuple[list[Any], str | None]:
            from .federation_routes import _document_language

            conn = dbm.connect_existing(s.db_file, readonly=True)
            try:
                doc_row = dbm.get_document_row(conn, found.target, kb_id=kb.id)
                return renditions_store.list_renditions(conn, found.target, kb.id), _document_language(doc_row)
            finally:
                conn.close()

        def _same_source() -> list[dict[str, Any]]:
            # The published renditions of other documents of this server with the same source key (Section 5.4 rule 1, the picker group "같은 출처 · 이 서버"). An unpublished rendition of another account is never in the set (RD10 rule 2).
            from .accounts_routes import rendition_marks
            from ..store import plus_ones

            conn = dbm.connect_existing(s.db_file, readonly=True)
            try:
                row = conn.execute("SELECT source_key FROM documents WHERE id=? AND kb_id=?", (found.target, kb.id)).fetchone()
                if row is None or not row[0]:
                    return []
                others = conn.execute(
                    "SELECT d.id, d.kb_id, a.username, a.display_name FROM documents d JOIN federation_objects o ON o.kb_id = d.kb_id AND o.document_id = d.id "
                    "JOIN knowledge_bases k ON k.id = d.kb_id JOIN accounts a ON a.id = o.account_id "
                    "WHERE d.source_key=? AND NOT (d.id=? AND d.kb_id=?) AND o.withdrawn_at IS NULL AND COALESCE(d.hidden, 0)=0 AND k.is_public=1 AND a.status='active' AND a.username IS NOT NULL "
                    "ORDER BY o.published_at DESC LIMIT ?",
                    (row[0], found.target, kb.id, SAME_SOURCE_DOCUMENTS_MAX),
                ).fetchall()
                items: list[dict[str, Any]] = []
                for document_id, document_kb, username, display_name in others:
                    token = permalinks.token_of(conn, "document", str(document_id))
                    if token is None:
                        continue
                    base = permalinks.permalink_path(token)
                    for r in renditions_store.list_renditions(conn, str(document_id), int(document_kb)):
                        target = rendition_marks.local_rendition_object(conn, kb_id=int(document_kb), document_id=str(document_id), template=r.template, include_withdrawn=False)
                        items.append({"template": r.template, "version": r.template_version, "updated_at": r.updated_at, "primary": r.primary, "url": base + ("" if r.primary else f"/renditions/{r.template}"), "account": str(display_name or f"@{username}"), "plus": None if target is None else {"score": plus_ones.counts(conn, target[0])["score"]}})
                return items
            finally:
                conn.close()

        # The renditions are parts of the document: each reader of the page sees them (Section 5.8 rule 1).
        renditions, doc_lang = await asyncio.to_thread(_renditions)
        same_source = await asyncio.to_thread(_same_source) if renditions else []

        def _ask_other_servers() -> None:
            # The renditions of other Claire servers for the same source (Section 5.4 rules 3 and 6): at most one index read for each server and key in the lifetime. The sidecar does the reads later; this request does not wait.
            conn = dbm.connect_existing(s.db_file)
            try:
                row = conn.execute("SELECT source_key FROM documents WHERE id=? AND kb_id=?", (found.target, kb.id)).fetchone()
                if row is not None and row[0] and remote_renditions.request_set(conn, str(row[0]), origin=base_origin, now=time.time()):
                    conn.commit()
            finally:
                conn.close()

        # The account of the reader for the +1 marks (Section 5.12): a session with the scope "owner". The page route is public; the route of the mark decides each request.
        viewer_account = viewer_principal.account_id if (viewer_principal is not None and viewer_principal.scope == "owner") else None
        page_origin = s.public_url.rstrip("/") if getattr(s, "public_url", "") else _public_origin(request)

        def _marks() -> tuple[dict[str, dict[str, Any] | None], bool]:
            # The +1 of each rendition of the document that has an object (a published document), and if the reader is a federation actor.
            from ..federation import portable
            from ..store import accounts as accounts_store
            from ..store import plus_ones
            from .accounts_routes import rendition_marks

            conn = dbm.connect_existing(s.db_file, readonly=True)
            try:
                viewer_acct = None if viewer_account is None else accounts_store.AccountStore(conn).find_by_public_id(int(conn.execute("SELECT public_id FROM accounts WHERE id=? AND status='active' AND username IS NOT NULL", (viewer_account,)).fetchone()[0])) if conn.execute("SELECT 1 FROM accounts WHERE id=? AND status='active' AND username IS NOT NULL", (viewer_account,)).fetchone() is not None else None
                viewer_aliases = set() if viewer_acct is None else portable.actor_iri_aliases(page_origin, int(viewer_acct.public_id), portable_did=viewer_acct.portable_did, portable_actor_path=viewer_acct.portable_actor_path, gateways=viewer_acct.portable_gateways)
                marks: dict[str, dict[str, Any] | None] = {}
                for r in renditions:
                    target = rendition_marks.local_rendition_object(conn, kb_id=kb.id, document_id=found.target, template=r.template, include_withdrawn=False)
                    marks[r.template] = None if target is None else {"score": plus_ones.counts(conn, target[0])["score"], "mine": any(plus_ones.has_mark(conn, target[0], actor_iri=alias) for alias in viewer_aliases), "own": viewer_account == target[1]}
                return marks, viewer_acct is not None
            finally:
                conn.close()

        local_marks, viewer_is_actor = await asyncio.to_thread(_marks) if renditions else ({}, False)

        def _other_servers() -> list[dict[str, Any]]:
            # The renditions of other Claire servers that the cache can show now (Section 5.4 rule 1, the picker group "같은 출처 · 다른 서버"). The body is not in the page: the frame route gives it.
            conn = dbm.connect_existing(s.db_file, readonly=True)
            try:
                row = conn.execute("SELECT source_key FROM documents WHERE id=? AND kb_id=?", (found.target, kb.id)).fetchone()
                if row is None or not row[0]:
                    return []
                from . import usercontent
                from .accounts_routes import rendition_marks

                uc_origin = runtime_cfg.host_roles.origin("usercontent") if runtime_cfg.host_roles is not None else None
                sec_svc = getattr(s, "secret_service", None)
                out: list[dict[str, Any]] = []
                for r in remote_renditions.renditions_of(conn, str(row[0]), now=time.time()):
                    score, mine = rendition_marks.remote_score(conn, r, viewer_account if viewer_is_actor else None)
                    if uc_origin is not None:
                        rtoken = usercontent.create_public_render_token("remote_rendition", r.key, secret_service=sec_svc)
                        frame_url = f"{uc_origin}/render/remote-rendition/{r.key}?t={rtoken}"
                    else:
                        frame_url = f"{permalinks.permalink_path(found.token)}/renditions/remote/{r.key}"
                    plain_len = len(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", r.body_html or "")).strip())
                    heading_count = len(re.findall(r"<h[1-6]\b", r.body_html or "", re.IGNORECASE))
                    estimated_height = max(360, min(900, 180 + int(plain_len * 0.35) + heading_count * 48))
                    entry: dict[str, Any] = {
                        "key": r.key,
                        "template": r.template,
                        "version": r.template_version,
                        "updated": r.updated,
                        "account": r.account_handle or r.account_name or r.domain,
                        "domain": r.domain,
                        "origin_url": r.url or r.iri,
                        "frame_url": frame_url,
                        "estimated_height": estimated_height,
                        "opinions_url": f"{permalinks.permalink_path(found.token)}/renditions/remote/{r.key}/opinions",
                        "plus": {"score": score, "mine": mine, "own": False},
                    }
                    if _viewer_has_account(viewer_principal) and (is_member or readable_kb):
                        entry["body_iri"] = r.body_iri
                        entry["language"] = r.language
                    out.append(entry)
                return out
            finally:
                conn.close()

        other_servers = await asyncio.to_thread(_other_servers) if renditions else []
        if renditions:
            base_origin = s.public_url.rstrip("/") if getattr(s, "public_url", "") else _public_origin(request)
            try:
                await asyncio.to_thread(_ask_other_servers)
            except Exception:  # noqa: BLE001  (the page does not fail for the request of a read)
                log.warning("rendition set request failed", exc_info=True)
        selected = next((r for r in renditions if r.template == rendition), None) if rendition is not None else None
        if rendition is not None and selected is None:
            return PlainTextResponse("Not Found", status_code=404)
        if _wants_activitypub_only(request):
            if rendition is not None:
                if rendition_object_path is not None:
                    # An ActivityPub client at the rendition permalink goes to its rendition object ID.
                    return RedirectResponse(rendition_object_path, status_code=303, headers={"Vary": "Accept"})
                return PlainTextResponse("Not Acceptable", status_code=406, headers={"Vary": "Accept"})
            if doc_object_path is not None:
                # An ActivityPub client at the permalink goes to the object ID (design U11).
                return RedirectResponse(doc_object_path, status_code=303, headers={"Vary": "Accept"})

        from ..ingest.source_key import source_identifier

        base_url = s.public_url.rstrip("/") if getattr(s, "public_url", "") else _public_origin(request)
        doc_for_page = dict(document)
        if not readable_kb:
            doc_for_page.pop("nodes", None)
        source_id = source_identifier(document.get("url")) or source_identifier(document.get("canonical_url"))
        if source_id:
            doc_for_page["source_identifier"] = source_id
        active_rendition = selected if selected is not None else next((r for r in renditions if r.primary), None)
        if active_rendition is not None:
            doc_for_page["rendition_version"] = f"{active_rendition.template}/{active_rendition.template_version}" if active_rendition.template_version else active_rendition.template
        can_add_silvercord_rendition = bool(is_member and kb.is_personal and kb.number is not None and viewer_principal is not None and viewer_principal.scope == "owner" and viewer_principal.account_id == kb.account_id)
        add_rendition_disabled = False
        if can_add_silvercord_rendition and viewer_principal is not None:
            from ..accounts.provider_view import account_has_api_provider

            add_rendition_disabled = not account_has_api_provider(s, account_id=viewer_principal.account_id, db_path=s.db_file)
        doc_for_page["silvercord"] = {
            "token": found.token,
            "kb_label": (kb.label if (is_member or readable_kb) else ""),
            "kb_public": bool(kb.is_public),
            "can_open_workspace": bool(is_member or readable_kb),
            "workspace_url": (f"/silvercord/{found.token}/workspace" if (is_member or readable_kb) else None),
            "graph_url": f"/silvercord/{found.token}/graph",
            # The JSON of the 의견 tab (Section 5.11 D7): the page asks for it only when the reader opens the tab.
            "opinions_url": permalinks.permalink_path(found.token) + (f"/renditions/{rendition}" if rendition else "") + "/opinions",
            "object_id": object_id,
            "entity_count": len(document.get("nodes") or []),
            "link_only": bool(not is_member and not readable_kb and found.link_access),
            # The renditions of the document in the template order, for the section "정리본" (Section 5.10 rules 9 and 10). Only the owner gets the route of 정리본 추가 (Section 5.3 rule 2).
            "renditions": [{"template": r.template, "version": r.template_version, "updated_at": r.updated_at, "primary": r.primary, "language": (r.language or document.get("content_language")) if r.primary else r.language, "url": permalinks.permalink_path(found.token) + ("" if r.primary else f"/renditions/{r.template}"), "plus": local_marks.get(r.template)} for r in renditions],
            # The +1 control (Section 5.10 rule 2): the route for a reader that is a federation actor; a visitor without a session gets the sign-in address.
            "plus_one": {"url": "/api/renditions/plus-one" if viewer_is_actor else None, "sign_in": None if viewer_principal is not None else "/login?next=" + quote(permalinks.permalink_path(found.token) + (f"/renditions/{rendition}" if rendition else ""), safe="")},
            "rendition": selected.template if selected is not None else (PRIMARY_RENDITION_TEMPLATE if any(r.primary for r in renditions) else None),
            # The page route is public and has no validated credential: the session of the owner of a personal knowledge base shows the control, and the route of API v1 decides the request.
            "add_rendition_url": (f"/api/v1/kbs/{ids.format_public_id(kb.number)}/documents/{found.target}/renditions" if can_add_silvercord_rendition else None),
            "add_rendition_disabled": add_rendition_disabled,
            "missing_renditions": [t for t in ADDITIONAL_RENDITION_TEMPLATES if t not in {r.template for r in renditions}] if renditions else [],
            "rendition_account": owner_name or (f"@{owner_username}" if owner_username else ""),
            # Template order, then the newest first for the same template (Section 5.10 rule 10).
            "same_source_renditions": sorted(same_source, key=lambda r: (RENDITION_TEMPLATE_IDS.index(r["template"]), -float(r["updated_at"]))),
            "remote_renditions": other_servers,
        }
        if selected is not None:
            doc_for_page["detail"] = selected.detail or ""
            doc_for_page["detail_html"] = selected.detail_html or ""
        doc_for_page["summary_language"] = document.get("summary_language")
        selected_rend_lang = selected.language if selected is not None else (active_rendition.language if active_rendition is not None else None)
        text_language = selected_rend_lang or document.get("content_language")
        doc_for_page["content_language"] = text_language

        def _translation_source() -> dict[str, Any] | None:
            # The address and the content language of the published object of the page, for the translation control (FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md unit FNU4). These are the object and the language that ``translation.sources`` finds for ``POST /api/translations``. An object that is withdrawn or not public now has no translation: ``None``.
            from .accounts_routes import rendition_marks
            from .federation_routes import published_object_content_language, published_object_text

            template = rendition if rendition is not None else PRIMARY_RENDITION_TEMPLATE
            conn = dbm.connect_existing(s.db_file, readonly=True)
            try:
                target = rendition_marks.local_rendition_object(conn, kb_id=kb.id, document_id=found.target, template=template, include_withdrawn=False)
                obj = None if target is None else federation_store.get_object_for_document(conn, kb_id=kb.id, document_id=found.target)
                if target is None or obj is None:
                    return None
                settings_lang = getattr(s, "ui_lang", "") or None
                _name, summary, _content = published_object_text(conn, obj, template=template, share_url=None, settings_lang=settings_lang)
                language = published_object_content_language(conn, obj, template=template, summary=summary, settings_lang=settings_lang)
                return {"object": f"{base_url}{portable.default_portable_object_path(target[0])}", "language": language}
            finally:
                conn.close()

        # Only an account gets a translation (``GET /api/translations/state``): a visitor without a session gets no data for the control.
        if _viewer_has_account(viewer_principal) and (is_member or readable_kb):
            translation_source = await asyncio.to_thread(_translation_source)
            if translation_source is not None:
                doc_for_page["translation"] = translation_source

        viewer_hides_sources = bool(
            kb.is_personal
            and kb.account_id is not None
            and not (viewer_principal is not None and viewer_principal.account_id == kb.account_id and viewer_principal.scope != "anonymous")
        )

        def _merge_view() -> dict[str, Any] | None:
            if not (is_member or readable_kb):
                return None
            conn = dbm.connect_existing(s.db_file)
            try:
                return _load_document_merge_view(
                    conn,
                    document_id=found.target,
                    kb=kb,
                    is_member=is_member,
                    hides_sources=viewer_hides_sources,
                )
            finally:
                conn.close()

        merge_view = await asyncio.to_thread(_merge_view)
        if merge_view is not None:
            doc_for_page["merge"] = merge_view

        page = get_web_ui_renderer().shared_html(doc_for_page, s, base_url=base_url, share_token=found.token, can_access_raw=False)
        merge_html = _render_document_merge_html(merge_view)
        if merge_html:
            page = page.replace('<div class="wrap" id="wrap"></div>', f'{merge_html}<div class="wrap" id="wrap"></div>', 1)
        headers = {"Referrer-Policy": "strict-origin-when-cross-origin", "Vary": "Accept, Cookie"}
        if viewer_principal is not None or is_member or not readable_kb:
            headers["Cache-Control"] = "private, no-store"
        active_object_path = rendition_object_path if rendition is not None else doc_object_path
        if active_object_path is not None:
            page = page.replace("</head>", f'<link rel="alternate" type="application/activity+json" href="{html.escape(base_url, quote=True)}{html.escape(active_object_path, quote=True)}"/></head>', 1)
        # Citation tags (DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md Section 5.7). The author is the account of a personal knowledge base; the date is the publication, else the ingest. The language is the language of the text of a document (``text_language``).
        cited_at = published_at if published_at is not None else document.get("fetched_at")
        handle_host = runtime_cfg.handle_host
        citation = render_citation_tags(
            # The address of a rendition page is the address of the rendition (Section 5.10 rule 11).
            permalink_url=f"{base_url}{permalinks.permalink_path(found.token)}" + (f"/renditions/{rendition}" if rendition else ""),
            title=str(document.get("title") or ""),
            author_name=owner_name or (f"@{owner_username}" if owner_username else ""),
            publication_date=datetime.fromtimestamp(float(cited_at), tz=timezone.utc).strftime("%Y/%m/%d") if cited_at else "",
            language=text_language or "",
            creator_handle=f"@{owner_username}@{handle_host}" if (object_id is not None and owner_username) else "",
            indexable=readable_kb,
        )
        page = page.replace("</head>", citation + "</head>", 1)
        if _viewer_has_account(viewer_principal):
            page = page.replace("</head>", VIEWER_ACCOUNT_META + "</head>", 1)
        if not readable_kb:
            # Only link access or private membership makes the document readable: search engines must not get the address (U9).
            page = page.replace('<meta name="robots" content="index, follow, max-snippet:-1, max-image-preview:large, max-video-preview:-1"/>', '<meta name="robots" content="noindex, nofollow"/>')
            headers["X-Robots-Tag"] = "noindex, nofollow"
        return HTMLResponse(page, headers=headers)

    async def permalink_workspace_route(request: Request) -> Response:
        """``GET /silvercord/{token}/workspace``: open the document inside the knowledge base workspace (SILVERCORD_RENDERING_DESIGN.md U8)."""
        token = str(request.path_params.get("token", ""))
        if not permalinks.plausible_token(token):
            return PlainTextResponse("Not Found", status_code=404)
        found, doc_meta, gone, pending = await asyncio.to_thread(_load_document_permalink, token, with_detail=False)
        if found is None or found.kind != "document":
            return PlainTextResponse("Not Found", status_code=404)
        if found.alias is not None:
            return RedirectResponse(f"{permalinks.permalink_path(found.token)}/workspace", status_code=308)
        if found.gone_at is not None or gone or doc_meta is None:
            return PlainTextResponse("Gone", status_code=410)
        try:
            kb = theme_mgr.get_kb(int(found.kb_id or 0))
        except KnowledgeBaseNotFound:
            return PlainTextResponse("Not Found", status_code=404)
        is_member = await _caller_is_member(request, kb)
        readable_kb = _kb_decide(request, kb, "read") == "allow"
        if is_member or (readable_kb and not pending and not bool(doc_meta.get("hidden"))):
            return await _workspace_view(request, kb, token=found.token, kind="document", target=found.target, readable=True)
        return await _workspace_view(request, kb, token=found.token, kind="document", target=found.target, readable=False)

    def _principal_sees_hidden(request: Request, kb: KnowledgeBaseInfo, principal: Principal | None) -> bool:
        """Hidden documents for the session of a public route: in a personal knowledge base only for its account; in a shared knowledge base only for reviewers (the rule of ``_sees_hidden``)."""
        if kb.is_shared:
            return _kb_decide(request, kb, "review", principal) == "allow"
        return principal is not None and principal.account_id is not None and principal.account_id == kb.account_id and principal.scope != "anonymous"

    async def permalink_raw_route(request: Request) -> Response:
        """``GET/HEAD /silvercord/{token}/raw``: the source file of a document (PERMALINK_UNIFICATION_DESIGN.md PR-D2, U8). The rule is the one of the old ``/document/raw``: a session with the scope ``write`` or ``owner`` and the capability ``read`` of the knowledge base. Link access never opens it. Each answer that is not the file is 404, so that a caller learns nothing about the document; an alias is 308 and a removed document is 410."""
        headers = _raw_response_headers()
        token = str(request.path_params.get("token", ""))
        if not permalinks.plausible_token(token):
            return PlainTextResponse("Not Found", status_code=404, headers=headers)
        found, doc_meta, gone, _pending = await asyncio.to_thread(_load_document_permalink, token, with_detail=False)
        if found is None or found.kind != "document":
            return PlainTextResponse("Not Found", status_code=404, headers=headers)
        if found.alias is not None:
            return RedirectResponse(f"{permalinks.permalink_path(found.token)}/raw", status_code=308, headers=headers)
        if found.gone_at is not None or gone or doc_meta is None:
            return PlainTextResponse("Gone", status_code=410, headers=headers)
        try:
            kb = theme_mgr.get_kb(int(found.kb_id or 0))
            kb_settings = theme_mgr.get_settings_for_kb(kb.id, s)
        except KnowledgeBaseNotFound:
            return PlainTextResponse("Not Found", status_code=404, headers=headers)
        principal = await resolve_optional_session_principal(runtime_cfg, request.scope)
        if principal is None or principal.scope not in ("owner", "write") or _kb_decide(request, kb, "read", principal) != "allow":
            return PlainTextResponse("Not Found", status_code=404, headers=headers)
        return await _serve_document_raw(kb, kb_settings, found.target, _principal_sees_hidden(request, kb, principal))

    async def permalink_export_route(request: Request) -> Response:
        """``GET/HEAD /silvercord/{token}/export/{format}``: one document as a file (RD24, MD-3; PERMALINK_UNIFICATION_DESIGN.md PR-D2, U8). ``markdown`` is the only format: the AsciiDoc body becomes Markdown with a YAML front matter header. ``md`` is 308 to ``markdown``; another format is 400. The rule is the one of the old ``/document/export``: a member of the knowledge base, or a reader of a readable knowledge base. Link access never opens it."""
        from urllib.parse import quote as _quote

        from ..store.queries import document_detail

        token = str(request.path_params.get("token", ""))
        fmt = str(request.path_params.get("format", ""))
        base_headers = {"X-Robots-Tag": "noindex, nofollow", "Referrer-Policy": "strict-origin-when-cross-origin", "Vary": "Cookie"}
        if not permalinks.plausible_token(token):
            return JSONResponse({"error": "not_found"}, status_code=404, headers=base_headers)
        if fmt == "md":
            return RedirectResponse(f"{permalinks.permalink_path(token)}/export/markdown", status_code=308, headers=base_headers)
        if fmt != "markdown":
            return JSONResponse({"error": "unsupported_format", "formats": ["markdown"]}, status_code=400, headers=base_headers)
        found, doc_meta, gone, pending = await asyncio.to_thread(_load_document_permalink, token, with_detail=False)
        if found is None or found.kind != "document":
            return JSONResponse({"error": "not_found"}, status_code=404, headers=base_headers)
        if found.alias is not None:
            return RedirectResponse(f"{permalinks.permalink_path(found.token)}/export/{fmt}", status_code=308, headers=base_headers)
        if found.gone_at is not None or gone or doc_meta is None:
            return JSONResponse({"error": "gone"}, status_code=410, headers=base_headers)
        try:
            kb = theme_mgr.get_kb(int(found.kb_id or 0))
            kb_settings = theme_mgr.get_settings_for_kb(kb.id, s)
        except KnowledgeBaseNotFound:
            return JSONResponse({"error": "not_found"}, status_code=404, headers=base_headers)
        principal = await resolve_optional_session_principal(runtime_cfg, request.scope)
        is_member = await asyncio.to_thread(_principal_is_kb_member, principal, kb)
        readable_kb = _kb_decide(request, kb, "read") == "allow"
        if not (is_member or readable_kb):
            return JSONResponse({"error": "not_found"}, status_code=404, headers=base_headers)
        include_hidden = _principal_sees_hidden(request, kb, principal)
        if not include_hidden and (pending or doc_meta.get("hidden")):
            return JSONResponse({"error": "not_found"}, status_code=404, headers=base_headers)
        hides_sources = bool(kb.is_personal and kb.account_id is not None and not (principal is not None and principal.account_id == kb.account_id and principal.scope != "anonymous"))
        document_id = found.target

        def _load() -> dict[str, Any] | None:
            conn = dbm.connect_existing(kb_settings.db_file, readonly=True)
            try:
                report = document_detail(conn, document_id, include_hidden=include_hidden, kb_id=kb.id)
                if report is not None and hides_sources:
                    report = _apply_source_rule(conn, kb, [report])[0]
                return report
            finally:
                conn.close()

        report = await asyncio.to_thread(_load)
        if report is None:
            return JSONResponse({"error": "not_found"}, status_code=404, headers=base_headers)
        from ..store.account_time_zone import stored_account_zone

        # U7: the dates of the file are in the time zone of the account that asks for it; without an account or a zone they are UTC.
        zone = await asyncio.to_thread(stored_account_zone, s.db_file, principal.account_id if principal is not None else None)
        body = get_document_renderer().document_markdown(report, zone=zone)
        ascii_name = f"claire-{found.token}.md"
        title_name = _quote((str(report.get("title") or found.token).strip() or found.token)[:120] + ".md", safe="")
        response_headers = {
            **base_headers,
            "Content-Disposition": f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{title_name}",
            "X-Content-Type-Options": "nosniff",
        }
        if principal is not None or not kb.is_public:
            response_headers["Cache-Control"] = "private, no-store"
        return Response(body, media_type="text/markdown; charset=utf-8", headers=response_headers)

    def _opinion_frame_url_fn(object_iri: str) -> Any:
        from . import usercontent
        from ..store import federation_opinions as opinions_store

        uc_origin = runtime_cfg.host_roles.origin("usercontent") if runtime_cfg.host_roles is not None else None
        if uc_origin is None:
            return None
        obj_key = opinions_store.opinion_key(object_iri)
        sec_svc = getattr(s, "secret_service", None)

        def _make(opinion_iri: str) -> str:
            op_key = opinions_store.opinion_key(opinion_iri)
            tok = usercontent.create_public_render_token("opinion", op_key, obj_key, secret_service=sec_svc)
            return f"{uc_origin}/render/opinion/{obj_key}/{op_key}?t={tok}"

        return _make

    def _opinions_actions_payload(client: Any, *, viewer: Any, actor_ids: set[int], object_iri: str, opinions: list[dict[str, Any]], is_post: bool, author_handle: str | None, remote_object: bool = False) -> dict[str, Any] | None:
        from .accounts_routes import opinion_actions

        if viewer is None or viewer.scope != "owner" or viewer.account_id is None or viewer.account_id not in actor_ids:
            return None
        states = opinion_actions.item_states(client, viewer.account_id, [object_iri, *(o["iri"] for o in opinions)])
        obj_state = states.get(object_iri, {})
        payload: dict[str, Any] = {
            "item_url": opinion_actions.OPINION_ITEM_PATH,
            "notes_url": "/api/federation/notes",
            "post": is_post,
            "author_handle": author_handle,
            "liked": bool(obj_state.get("favourited")),
            "boosted": bool(obj_state.get("boosted")),
            "starred": bool(obj_state.get("starred")),
            "states": {iri: value for iri, value in states.items() if iri != object_iri},
        }
        if remote_object:
            payload["remote_object"] = True
        return payload

    async def permalink_opinions_route(request: Request) -> Response:
        """``GET /silvercord/{token}/opinions`` and ``GET /silvercord/{token}/renditions/{template}/opinions``: the opinions of the document or note of the page, with the refresh state of its fetch and ActivityPub interaction state."""
        from ..federation import opinions as opinions_mod
        from ..store import federation_notes as notes_store
        from ..store import federation_opinions as opinions_store
        from .accounts_routes import rendition_marks

        token = str(request.path_params.get("token", ""))
        template = request.path_params.get("template")
        if not permalinks.plausible_token(token) or (template is not None and template not in RENDITION_TEMPLATE_IDS):
            return PlainTextResponse("Not Found", status_code=404)
        found, doc_meta, gone, pending = await asyncio.to_thread(_load_document_permalink, token, with_detail=False)
        if found is None or found.kind not in ("document", "note"):
            return PlainTextResponse("Not Found", status_code=404)
        if found.alias is not None:
            return RedirectResponse(permalinks.permalink_path(found.token) + (f"/renditions/{template}" if template else "") + "/opinions", status_code=308)
        if found.gone_at is not None or gone:
            return PlainTextResponse("Gone", status_code=410)
        origin = s.public_url.rstrip("/") if getattr(s, "public_url", "") else _public_origin(request)
        viewer = await resolve_optional_session_principal(runtime_cfg, request.scope)
        headers = {"Cache-Control": "private, no-store", "X-Robots-Tag": "noindex, nofollow", "Referrer-Policy": "strict-origin-when-cross-origin", "Vary": "Cookie"}

        if found.kind == "note":
            if template is not None:
                return PlainTextResponse("Not Found", status_code=404)

            def _note_view() -> tuple[int, dict[str, Any] | None]:
                conn = dbm.connect_existing(s.db_file)
                client = client_db.connect_client_existing(client_db.client_db_path(s.db_file))
                try:
                    note = notes_store.get_note(client, int(found.target))
                    if note is None:
                        return 404, None
                    if note.deleted_at is not None:
                        return 410, None
                    if note.visibility not in ("public", "unlisted"):
                        return 404, None
                    author_row = conn.execute("SELECT status, username, portable_did FROM accounts WHERE id=?", (int(note.account_id),)).fetchone()
                    if author_row is None or str(author_row[0]) != "active" or not author_row[1]:
                        return 404, None
                    object_iri = portable.object_portable_iri(origin, note.public_id, portable_did=None if author_row[2] is None else str(author_row[2]), portable_path=note.portable_path)
                    if opinions_store.request_fetch(client, object_iri, own=True, object_published=float(note.published_at), now=time.time()) is not None:
                        client.commit()
                    actor_ids = {int(row[0]) for row in conn.execute("SELECT id FROM accounts WHERE status='active' AND username IS NOT NULL")}
                    moderator = viewer is not None and viewer.scope == "owner" and (viewer.account_id == int(note.account_id) or viewer.server_role == "admin")
                    frame_url_fn = _opinion_frame_url_fn(object_iri)
                    view = opinions_mod.opinions_view(conn, client, object_iri=object_iri, object_public_id=int(note.public_id), origin=origin, handle_host=runtime_cfg.handle_host, actor_ids=actor_ids, now=time.time(), reader_account_id=None if viewer is None else viewer.account_id, moderator=moderator, frame_base=None if frame_url_fn is not None else request.url.path, frame_url_fn=frame_url_fn)
                    author_handle = None if (viewer is not None and viewer.account_id == int(note.account_id)) else note_handle(f"@{author_row[1]}@{runtime_cfg.handle_host}")
                    view["actions"] = _opinions_actions_payload(client, viewer=viewer, actor_ids=actor_ids, object_iri=object_iri, opinions=view["opinions"], is_post=True, author_handle=author_handle)
                    view["origin_url"] = permalinks.permalink_url(origin, found.token)
                    return 200, view
                finally:
                    client.close()
                    conn.close()

            status_code, note_view = await asyncio.to_thread(_note_view)
            if status_code == 410:
                return PlainTextResponse("Gone", status_code=410)
            if status_code != 200 or note_view is None:
                return PlainTextResponse("Not Found", status_code=404)
            return JSONResponse(note_view, headers=headers)

        if doc_meta is None:
            return PlainTextResponse("Gone", status_code=410)
        try:
            kb = theme_mgr.get_kb(int(found.kb_id or 0))
        except KnowledgeBaseNotFound:
            return PlainTextResponse("Not Found", status_code=404)
        is_member = await _caller_is_member(request, kb)
        if not is_member and (pending or bool(doc_meta.get("hidden"))):
            return PlainTextResponse("Not Found", status_code=404)
        if not is_member and _kb_decide(request, kb, "read") != "allow" and not found.link_access:
            return PlainTextResponse("Not Found", status_code=404)

        def _view() -> dict[str, Any]:
            conn = dbm.connect_existing(s.db_file)
            client = client_db.connect_client_existing(client_db.client_db_path(s.db_file))
            try:
                target = rendition_marks.local_rendition_object(conn, kb_id=kb.id, document_id=found.target, template=template or PRIMARY_RENDITION_TEMPLATE, include_withdrawn=True)
                if target is None:
                    return {"published": False, "object": None, "opinions": [], "counts": None, "refresh": None}
                public_id, author_account_id = target
                obj = federation_store.get_object(conn, public_id)
                rendition_object = None if obj is not None else federation_store.get_rendition_object(conn, public_id)
                if obj is not None:
                    published = obj.published_at
                elif rendition_object is not None:
                    published = rendition_object.created_at
                else:
                    return {"published": False, "object": None, "opinions": [], "counts": None, "refresh": None}
                author_row = conn.execute("SELECT portable_did FROM accounts WHERE id=?", (int(author_account_id),)).fetchone()
                author_did = None if author_row is None or author_row[0] is None else str(author_row[0])
                object_iri = portable.object_portable_iri(origin, public_id, portable_did=author_did, portable_path=None if obj is None else obj.portable_path)
                if opinions_store.request_fetch(client, object_iri, own=True, object_published=published, now=time.time()) is not None:
                    client.commit()
                actor_ids = {int(row[0]) for row in conn.execute("SELECT id FROM accounts WHERE status='active' AND username IS NOT NULL")}
                # The author of the object and a server admin can hide an opinion (Section 5.11 D5).
                moderator = viewer is not None and viewer.scope == "owner" and (viewer.account_id == author_account_id or viewer.server_role == "admin")
                frame_url_fn = _opinion_frame_url_fn(object_iri)
                view = opinions_mod.opinions_view(conn, client, object_iri=object_iri, object_public_id=public_id, origin=origin, handle_host=runtime_cfg.handle_host, actor_ids=actor_ids, now=time.time(), reader_account_id=None if viewer is None else viewer.account_id, moderator=moderator, frame_base=None if frame_url_fn is not None else request.url.path, frame_url_fn=frame_url_fn)
                is_post = template in (None, PRIMARY_RENDITION_TEMPLATE)
                author_handle = None if (viewer is not None and viewer.account_id == author_account_id) else next((note_handle(f"@{row[0]}@{runtime_cfg.handle_host}") for row in conn.execute("SELECT username FROM accounts WHERE id=? AND username IS NOT NULL", (author_account_id,))), None)
                view["actions"] = _opinions_actions_payload(client, viewer=viewer, actor_ids=actor_ids, object_iri=object_iri, opinions=view["opinions"], is_post=is_post, author_handle=author_handle)
                return view
            finally:
                client.close()
                conn.close()

        view = await asyncio.to_thread(_view)
        # The posts of other people are not indexed under this server (Section 5.11 D7).
        return JSONResponse(view, headers=headers)

    async def permalink_opinion_frame_route(request: Request) -> Response:
        """``GET /silvercord/{token}/opinions/{key}`` and ``GET /silvercord/{token}/renditions/{template}/opinions/{key}``: the formatted body and the attachments of one opinion of the document or note, as a page for a sandbox frame."""
        from . import usercontent
        from ..store import federation_notes as notes_store
        from ..federation import moderation as federation_moderation
        from ..store import federation_opinions as opinions_store
        from .accounts_routes import rendition_marks

        token = str(request.path_params.get("token", ""))
        template = request.path_params.get("template")
        key = str(request.path_params.get("key", ""))
        if not permalinks.plausible_token(token) or not re.fullmatch(r"[0-9a-f]{16}", key) or (template is not None and template not in RENDITION_TEMPLATE_IDS):
            return PlainTextResponse("Not Found", status_code=404)
        found, doc_meta, gone, pending = await asyncio.to_thread(_load_document_permalink, token, with_detail=False)
        if found is None or found.kind not in ("document", "note"):
            return PlainTextResponse("Not Found", status_code=404)
        if found.alias is not None:
            return RedirectResponse(permalinks.permalink_path(found.token) + (f"/renditions/{template}" if template else "") + f"/opinions/{key}", status_code=308)
        if found.gone_at is not None or gone:
            return PlainTextResponse("Gone", status_code=410)
        origin = s.public_url.rstrip("/") if getattr(s, "public_url", "") else _public_origin(request)
        # An opinion of an author on a host with the severity ``limit`` has no frame for a reader that does not follow the author, as it is not in the view of the opinions (FEDERATED_SERVER_MANAGEMENT_DESIGN.md Section 8.3).
        viewer = await resolve_optional_session_principal(runtime_cfg, request.scope)
        reader_account_id = None if viewer is None else viewer.account_id

        if found.kind == "note":
            if template is not None:
                return PlainTextResponse("Not Found", status_code=404)

            def _note_opinion() -> tuple[int, Any]:
                conn = dbm.connect_existing(s.db_file, readonly=True)
                client = client_db.connect_client_existing(client_db.client_db_path(s.db_file))
                try:
                    note = notes_store.get_note(client, int(found.target))
                    if note is None:
                        return 404, None
                    if note.deleted_at is not None:
                        return 410, None
                    if note.visibility not in ("public", "unlisted"):
                        return 404, None
                    author_row = conn.execute("SELECT status, username FROM accounts WHERE id=?", (int(note.account_id),)).fetchone()
                    if author_row is None or str(author_row[0]) != "active" or not author_row[1]:
                        return 404, None
                    opinion = next((o for o in opinions_store.opinions_of(client, f"{origin}/ap/objects/{note.public_id}") if opinions_store.opinion_key(o.opinion_iri) == key), None)
                    if opinion is None or federation_moderation.limit_hides(conn, client, account_id=reader_account_id, author_iri=opinion.author_iri):
                        return 404, None
                    return 200, opinion
                finally:
                    client.close()
                    conn.close()

            status_code, opinion = await asyncio.to_thread(_note_opinion)
            if status_code == 410:
                return PlainTextResponse("Gone", status_code=410)
            if opinion is None:
                return PlainTextResponse("Not Found", status_code=404)
            return usercontent.remote_item_response(content_html=opinion.content_html, attachments=opinion.attachments, language=opinion.language, frame_ancestors="'self'", extra_headers={"x-frame-options": "SAMEORIGIN", "x-robots-tag": "noindex, nofollow"})

        if doc_meta is None:
            return PlainTextResponse("Gone", status_code=410)
        try:
            kb = theme_mgr.get_kb(int(found.kb_id or 0))
        except KnowledgeBaseNotFound:
            return PlainTextResponse("Not Found", status_code=404)
        is_member = await _caller_is_member(request, kb)
        if not is_member and (pending or bool(doc_meta.get("hidden"))):
            return PlainTextResponse("Not Found", status_code=404)
        if not is_member and _kb_decide(request, kb, "read") != "allow" and not found.link_access:
            return PlainTextResponse("Not Found", status_code=404)

        def _opinion() -> Any:
            conn = dbm.connect_existing(s.db_file, readonly=True)
            try:
                target = rendition_marks.local_rendition_object(conn, kb_id=kb.id, document_id=found.target, template=template or PRIMARY_RENDITION_TEMPLATE, include_withdrawn=True)
                if target is None:
                    return None
                client = client_db.connect_client_existing(client_db.client_db_path(s.db_file))
                try:
                    opinion = next((o for o in opinions_store.opinions_of(client, f"{origin}/ap/objects/{target[0]}") if opinions_store.opinion_key(o.opinion_iri) == key), None)
                    if opinion is not None and federation_moderation.limit_hides(conn, client, account_id=reader_account_id, author_iri=opinion.author_iri):
                        return None
                    return opinion
                finally:
                    client.close()
            finally:
                conn.close()

        opinion = await asyncio.to_thread(_opinion)
        if opinion is None:
            return PlainTextResponse("Not Found", status_code=404)
        return usercontent.remote_item_response(content_html=opinion.content_html, attachments=opinion.attachments, language=opinion.language, frame_ancestors="'self'", extra_headers={"x-frame-options": "SAMEORIGIN", "x-robots-tag": "noindex, nofollow"})

    async def permalink_remote_opinions_route(request: Request) -> Response:
        """``GET /silvercord/{token}/renditions/remote/{key}/opinions``: the opinions of a cached rendition of another Claire server, fetched from its origin (DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md Section 5.11 C2). A request asks for a fetch with the conditions of rule B2 (the sidecar walks from the object at its origin)."""
        from ..federation import opinions as opinions_mod
        from ..store import federation_opinions as opinions_store

        token = str(request.path_params.get("token", ""))
        key = str(request.path_params.get("key", ""))
        if not permalinks.plausible_token(token) or not re.fullmatch(r"[0-9a-f]{16}", key):
            return PlainTextResponse("Not Found", status_code=404)
        found, doc_meta, gone, pending = await asyncio.to_thread(_load_document_permalink, token, with_detail=False)
        if found is None or found.kind != "document":
            return PlainTextResponse("Not Found", status_code=404)
        if found.alias is not None:
            return RedirectResponse(f"{permalinks.permalink_path(found.token)}/renditions/remote/{key}/opinions", status_code=308)
        if found.gone_at is not None or gone or doc_meta is None:
            return PlainTextResponse("Gone", status_code=410)
        try:
            kb = theme_mgr.get_kb(int(found.kb_id or 0))
        except KnowledgeBaseNotFound:
            return PlainTextResponse("Not Found", status_code=404)
        is_member = await _caller_is_member(request, kb)
        if not is_member and (pending or bool(doc_meta.get("hidden"))):
            return PlainTextResponse("Not Found", status_code=404)
        if not is_member and _kb_decide(request, kb, "read") != "allow" and not found.link_access:
            return PlainTextResponse("Not Found", status_code=404)
        origin = s.public_url.rstrip("/") if getattr(s, "public_url", "") else _public_origin(request)
        viewer = await resolve_optional_session_principal(runtime_cfg, request.scope)

        def _view() -> dict[str, Any] | None:
            conn = dbm.connect_existing(s.db_file)
            client = client_db.connect_client_existing(client_db.client_db_path(s.db_file))
            try:
                row = conn.execute("SELECT source_key FROM documents WHERE id=? AND kb_id=?", (found.target, kb.id)).fetchone()
                copy = None if row is None or not row[0] else next((r for r in remote_renditions.renditions_of(conn, str(row[0]), now=time.time()) if r.key == key), None)
                if copy is None:
                    return None
                # The age of a remote object is not known here; the interval of rule B2 still limits the fetches.
                if opinions_store.request_fetch(client, copy.iri, own=False, object_published=0.0, now=time.time()) is not None:
                    client.commit()
                actor_ids = {int(r[0]) for r in conn.execute("SELECT id FROM accounts WHERE status='active' AND username IS NOT NULL")}
                frame_url_fn = _opinion_frame_url_fn(copy.iri)
                view = opinions_mod.opinions_view(conn, client, object_iri=copy.iri, object_public_id=None, origin=origin, handle_host=runtime_cfg.handle_host, actor_ids=actor_ids, now=time.time(), reader_account_id=None if viewer is None else viewer.account_id, frame_base=None if frame_url_fn is not None else request.url.path, frame_url_fn=frame_url_fn)
                author_handle = None if not copy.account_handle else note_handle(copy.account_handle)
                view["actions"] = _opinions_actions_payload(client, viewer=viewer, actor_ids=actor_ids, object_iri=copy.iri, opinions=view["opinions"], is_post=copy.rendition_of is None, author_handle=author_handle, remote_object=True)
                view["origin_url"] = copy.url or copy.iri
                return view
            finally:
                client.close()
                conn.close()

        view = await asyncio.to_thread(_view)
        if view is None:
            return PlainTextResponse("Not Found", status_code=404)
        return JSONResponse(view, headers={"Cache-Control": "private, no-store", "X-Robots-Tag": "noindex, nofollow", "Referrer-Policy": "strict-origin-when-cross-origin", "Vary": "Cookie"})

    async def permalink_remote_opinion_frame_route(request: Request) -> Response:
        """``GET /silvercord/{token}/renditions/remote/{rkey}/opinions/{key}``: app-origin fallback frame for one opinion of a cached remote rendition."""
        from . import usercontent
        from ..store import federation_opinions as opinions_store

        token = str(request.path_params.get("token", ""))
        rkey = str(request.path_params.get("rkey", ""))
        key = str(request.path_params.get("key", ""))
        if not permalinks.plausible_token(token) or not re.fullmatch(r"[0-9a-f]{16}", rkey) or not re.fullmatch(r"[0-9a-f]{16}", key):
            return PlainTextResponse("Not Found", status_code=404)
        found, doc_meta, gone, pending = await asyncio.to_thread(_load_document_permalink, token, with_detail=False)
        if found is None or found.kind != "document":
            return PlainTextResponse("Not Found", status_code=404)
        if found.alias is not None:
            return RedirectResponse(f"{permalinks.permalink_path(found.token)}/renditions/remote/{rkey}/opinions/{key}", status_code=308)
        if found.gone_at is not None or gone or doc_meta is None:
            return PlainTextResponse("Gone", status_code=410)
        try:
            kb = theme_mgr.get_kb(int(found.kb_id or 0))
        except KnowledgeBaseNotFound:
            return PlainTextResponse("Not Found", status_code=404)
        is_member = await _caller_is_member(request, kb)
        if not is_member and (pending or bool(doc_meta.get("hidden"))):
            return PlainTextResponse("Not Found", status_code=404)
        if not is_member and _kb_decide(request, kb, "read") != "allow" and not found.link_access:
            return PlainTextResponse("Not Found", status_code=404)

        def _opinion() -> Any:
            conn = dbm.connect_existing(s.db_file, readonly=True)
            client = client_db.connect_client_existing(client_db.client_db_path(s.db_file), readonly=True)
            try:
                row = conn.execute("SELECT source_key FROM documents WHERE id=? AND kb_id=?", (found.target, kb.id)).fetchone()
                copy = None if row is None or not row[0] else next((r for r in remote_renditions.renditions_of(conn, str(row[0]), now=time.time()) if r.key == rkey), None)
                if copy is None:
                    return None
                opinion = next((o for o in opinions_store.opinions_of(client, copy.iri) if opinions_store.opinion_key(o.opinion_iri) == key), None)
                if opinion is None:
                    return None
                hosts = [federation_store.iri_host(iri) for iri in (opinion.opinion_iri, opinion.author_iri)]
                if any(host is None or federation_store.blocking_domain(conn, host) is not None for host in hosts):
                    return None
                return opinion
            finally:
                client.close()
                conn.close()

        opinion = await asyncio.to_thread(_opinion)
        if opinion is None:
            return PlainTextResponse("Not Found", status_code=404)
        return usercontent.remote_item_response(content_html=opinion.content_html, attachments=opinion.attachments, language=opinion.language, frame_ancestors="'self'", extra_headers={"x-frame-options": "SAMEORIGIN", "x-robots-tag": "noindex, nofollow"})

    async def permalink_remote_rendition_route(request: Request) -> Response:
        """``GET /silvercord/{token}/renditions/remote/{key}``: the body of one rendition of another Claire server, as a page for the sandbox frame of the document page (DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md Sections 5.5 and 5.8 rule 4, phase E5c). The access rules are the ones of the document; the page has no script and an opaque origin (``usercontent.remote_item_response``). When ``?lang=`` is passed, requires a signed-in viewer and serves the translated body from ``remote_rendition_translations`` or ``stored_translations``."""
        from ..store import translations as translations_store
        from ..translation import service as translation_service
        from ..translation import sources as translation_sources
        from . import usercontent

        token = str(request.path_params.get("token", ""))
        key = str(request.path_params.get("key", ""))
        if not permalinks.plausible_token(token) or not re.fullmatch(r"[0-9a-f]{16}", key):
            return PlainTextResponse("Not Found", status_code=404)
        raw_lang = request.query_params.get("lang")
        req_lang: str | None = None
        if raw_lang is not None:
            viewer_principal = await resolve_optional_session_principal(runtime_cfg, request.scope)
            if not _viewer_has_account(viewer_principal):
                return PlainTextResponse("Not Found", status_code=404)
            req_lang = raw_lang.strip()
            if not re.fullmatch(r"[A-Za-z]{2,3}(?:-[A-Za-z0-9]{1,8}){0,3}", req_lang):
                return PlainTextResponse("Not Found", status_code=404)
        found, doc_meta, gone, pending = await asyncio.to_thread(_load_document_permalink, token, with_detail=False)
        if found is None or found.kind != "document":
            return PlainTextResponse("Not Found", status_code=404)
        if found.alias is not None:
            return RedirectResponse(f"{permalinks.permalink_path(found.token)}/renditions/remote/{key}", status_code=308)
        if found.gone_at is not None or gone or doc_meta is None:
            return PlainTextResponse("Gone", status_code=410)
        try:
            kb = theme_mgr.get_kb(int(found.kb_id or 0))
        except KnowledgeBaseNotFound:
            return PlainTextResponse("Not Found", status_code=404)
        is_member = await _caller_is_member(request, kb)
        if not is_member and (pending or bool(doc_meta.get("hidden"))):
            return PlainTextResponse("Not Found", status_code=404)
        if not is_member and _kb_decide(request, kb, "read") != "allow" and not found.link_access:
            return PlainTextResponse("Not Found", status_code=404)

        def _body() -> tuple[str, str | None] | None:
            conn = dbm.connect_existing(s.db_file, readonly=True)
            try:
                row = conn.execute("SELECT source_key FROM documents WHERE id=? AND kb_id=?", (found.target, kb.id)).fetchone()
                if row is None or not row[0]:
                    return None
                rendition = next((r for r in remote_renditions.renditions_of(conn, str(row[0]), now=time.time()) if r.key == key), None)
                if rendition is None:
                    return None
                if req_lang is None:
                    return rendition.body_html, rendition.language
                pub_tr = remote_renditions.get_translation(conn, rendition.iri, req_lang, body_hash=rendition.body_hash)
                if pub_tr is not None:
                    return translation_service.clean_document_html(pub_tr.body_html), pub_tr.target_language
            finally:
                conn.close()
            assert req_lang is not None
            client_path = client_db.client_db_path(s.db_file)
            if not client_path.is_file():
                return None
            source = translation_sources.Source(
                iri=rendition.iri,
                object_type="Article",
                part=translation_sources.PART_BODY,
                language=rendition.language,
                content_html=rendition.body_html,
                name=rendition.name or None,
                summary=None,
                long=True,
            )
            made = translation_service.plan(source)
            if not made.texts:
                return None
            client = client_db.connect_client_existing(client_path)
            try:
                for candidate_iri in dict.fromkeys((rendition.iri, rendition.body_iri)):
                    if not candidate_iri:
                        continue
                    valid_rows = translations_store.list_valid(client, candidate_iri, translation_sources.PART_BODY, texts=made.texts)
                    if not valid_rows:
                        continue
                    matched_lang = translations_store.match_language_tag(req_lang, [st.target_language for st in valid_rows])
                    if matched_lang is not None:
                        st = next(item for item in valid_rows if item.target_language == matched_lang)
                        fields = translation_service.build_fields(source, made, st.texts)
                        return str(fields["content_html"]), st.target_language
            finally:
                client.close()
            return None

        result = await asyncio.to_thread(_body)
        if result is None:
            return PlainTextResponse("Not Found", status_code=404)
        body_html, body_lang = result
        return usercontent.remote_item_response(content_html=body_html, attachments=[], language=body_lang, frame_ancestors="'self'", extra_headers={"x-frame-options": "SAMEORIGIN", "x-robots-tag": "noindex, nofollow"})

    async def permalink_graph_route(request: Request) -> Response:
        """``GET /silvercord/{token}/graph``: document-scoped Ring 1 + Ring 2 local graph JSON (SILVERCORD_RENDERING_DESIGN.md SD2)."""
        token = str(request.path_params.get("token", ""))
        if not permalinks.plausible_token(token):
            return PlainTextResponse("Not Found", status_code=404)
        viewer_principal = await resolve_optional_session_principal(runtime_cfg, request.scope)
        entity_language = viewer_principal.entity_language if viewer_principal is not None else None
        found, doc_meta, gone, pending = await asyncio.to_thread(_load_document_permalink, token, with_detail=False)
        if found is None or found.kind != "document":
            return PlainTextResponse("Not Found", status_code=404)
        if found.alias is not None:
            return RedirectResponse(f"{permalinks.permalink_path(found.token)}/graph", status_code=308)
        if found.gone_at is not None or gone or doc_meta is None:
            return PlainTextResponse("Gone", status_code=410)
        try:
            kb = theme_mgr.get_kb(int(found.kb_id or 0))
        except KnowledgeBaseNotFound:
            return PlainTextResponse("Not Found", status_code=404)
        is_member = await asyncio.to_thread(_principal_is_kb_member, viewer_principal, kb)
        if not is_member and (pending or bool(doc_meta.get("hidden"))):
            return PlainTextResponse("Not Found", status_code=404)
        readable_kb = _kb_decide(request, kb, "read") == "allow"
        if not is_member and not readable_kb and not found.link_access:
            return PlainTextResponse("Not Found", status_code=404)
        can_edit_wv = _can_edit_worldview(request, kb) if (is_member or readable_kb) else False

        def _build() -> dict[str, Any]:
            conn = dbm.connect_existing(s.db_file)
            try:
                return _build_silvercord_graph_payload(conn, found=found, kb=kb, doc_title=str(doc_meta.get("title") or ""), is_member=is_member, readable_kb=readable_kb, entity_language=entity_language, can_edit_worldview=can_edit_wv)
            finally:
                conn.close()

        payload = await asyncio.to_thread(_build)
        return JSONResponse(payload, headers={"Cache-Control": "private, no-store", "Referrer-Policy": "strict-origin-when-cross-origin", "X-Robots-Tag": "noindex, nofollow", "Vary": "Cookie"})

    def _entity_link_page(found: permalinks.Permalink, kb: KnowledgeBaseInfo) -> str | None:
        """The page of an entity for a caller who has only link access (PERMALINK_UNIFICATION_DESIGN.md Section 6.2 rule 3): the graph of this entity and the entities that have a direct relation with it. The page has no internal ID. A source document is a link only when it has link access itself; the other source documents are only in the count."""
        from ..store.queries import node_detail as _detail

        conn = dbm.connect_existing(s.db_file, readonly=True)
        try:
            detail = _detail(conn, found.target, include_hidden=False, kb_id=kb.id, docs_brief=True)
            if detail is None:
                return None
            open_documents: list[tuple[str, str]] = []
            closed = 0
            for document in detail.get("documents") or []:
                document_token = permalinks.token_of(conn, "document", str(document["id"]))
                if document_token is not None and permalinks.link_access(conn, "document", str(document["id"])):
                    open_documents.append((str(document.get("title") or ""), permalinks.permalink_path(document_token)))
                else:
                    closed += 1
        finally:
            conn.close()

        name, entity_type = str(detail["name"]), str(detail["type"])
        index: dict[str, str] = {}
        nodes: list[dict[str, Any]] = [{"id": "e0", "label": name, "group": entity_type, "degree": 0}]
        edges: list[dict[str, Any]] = []
        relations_html: list[str] = []
        for neighbor in detail.get("neighbors") or []:
            node_id = index.get(str(neighbor["id"]))
            if node_id is None:
                node_id = f"e{len(nodes)}"
                index[str(neighbor["id"])] = node_id
                nodes.append({"id": node_id, "label": str(neighbor["name"]), "group": str(neighbor["type"]), "degree": 0})
            outgoing = neighbor.get("dir") == "out"
            edges.append({"id": f"r{len(edges)}", "from": "e0" if outgoing else node_id, "to": node_id if outgoing else "e0", "label": str(neighbor["rel"]), "arrows": "to", "dashes": bool(neighbor.get("provisional"))})
            relations_html.append(f'<li><span class="el-rel">{"→" if outgoing else "←"} {html.escape(str(neighbor["rel"]))}</span>{html.escape(str(neighbor["name"]))} <span class="el-rel">{html.escape(str(neighbor["type"]))}</span></li>')
        degrees: dict[str, int] = {}
        for edge in edges:
            degrees[edge["from"]] = degrees.get(edge["from"], 0) + 1
            degrees[edge["to"]] = degrees.get(edge["to"], 0) + 1
        for node in nodes:
            node["degree"] = degrees.get(node["id"], 0)

        panel = [f'<h1>{html.escape(name)}<small>{html.escape(entity_type)}</small></h1>']
        aliases = [str(a) for a in detail.get("aliases") or []]
        if aliases:
            panel.append(f'<h2>{html.escape(_t("ws.entity_link.aliases"))}</h2><div class="el-chips">' + "".join(f'<span class="el-chip">{html.escape(a)}</span>' for a in aliases) + "</div>")
        observations = [str(o) for o in detail.get("observations") or []]
        if observations:
            panel.append(f'<h2>{html.escape(_t("ws.entity_link.observations"))}</h2><ul>' + "".join(f"<li>{html.escape(o)}</li>" for o in observations) + "</ul>")
        panel.append(f'<h2>{html.escape(_t("ws.entity_link.relations", count=len(edges)))}</h2><ul id="entity-relations">' + "".join(relations_html) + "</ul>")
        panel.append(f'<h2>{html.escape(_t("ws.entity_link.documents", count=len(open_documents) + closed))}</h2>')
        if open_documents:
            panel.append("<ul>" + "".join(f'<li><a href="{html.escape(path, quote=True)}">{html.escape(title)}</a></li>' for title, path in open_documents) + "</ul>")
        if closed:
            panel.append(f'<p class="el-rel">{html.escape(_t("ws.entity_link.documents_closed", count=closed))}</p>')
        data = json.dumps({"nodes": nodes, "edges": edges}, ensure_ascii=False).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
        template_path = Path(__file__).resolve().parent / "templates" / "entity_link.html"
        return string.Template(template_path.read_text(encoding="utf-8")).safe_substitute(
            lang=html.escape(get_locale(), quote=True),
            title=html.escape(f"{name} · Claire Bible"),
            canonical=html.escape(permalinks.entity_path(found.token), quote=True),
            graph_label=html.escape(_t("ws.entity_link.graph_label", name=name), quote=True),
            panel="".join(panel),
            note=html.escape(_t("ws.entity_link.note")),
            data=data,
        )

    async def entity_address_route(request: Request) -> Response:
        """``GET /entity/{token}``: the address of an entity (PERMALINK_UNIFICATION_DESIGN.md Section 6.2). A caller that can read the knowledge base gets its graph with the entity selected."""
        token = str(request.path_params.get("token", ""))
        if not permalinks.plausible_token(token):
            return PlainTextResponse("Not Found", status_code=404)

        def _load() -> tuple[permalinks.Permalink | None, bool]:
            conn = dbm.connect_existing(s.db_file)
            try:
                found = permalinks.resolve(conn, token)
                if found is None or found.kind != "entity":
                    return None, False
                exists = conn.execute("SELECT 1 FROM entities WHERE id=? AND kb_id=?", (found.target, found.kb_id)).fetchone() is not None
                if not exists and found.gone_at is None:
                    permalinks.mark_gone(conn, "entity", found.target)
                    conn.commit()
                return found, exists
            finally:
                conn.close()

        found, exists = await asyncio.to_thread(_load)
        if found is None:
            return PlainTextResponse("Not Found", status_code=404)
        if found.gone_at is not None or not exists:
            return PlainTextResponse("Gone", status_code=410)
        try:
            kb = theme_mgr.get_kb(int(found.kb_id or 0))
        except KnowledgeBaseNotFound:
            return PlainTextResponse("Not Found", status_code=404)
        # A member, a reader of a public knowledge base, and each other caller get the answer of the workspace path: the graph with the entity selected, or the sign-in redirect, the private profile page, or 404. The view for link access alone is not made.
        readable = await _caller_is_member(request, kb) or _kb_decide(request, kb, "read") == "allow"
        if not readable and found.link_access:
            page = await asyncio.to_thread(_entity_link_page, found, kb)
            if page is None:
                return PlainTextResponse("Not Found", status_code=404)
            return HTMLResponse(page, headers={"X-Robots-Tag": "noindex, nofollow", "Referrer-Policy": "strict-origin-when-cross-origin", "Cache-Control": "no-store"})
        return await _workspace_view(request, kb, token=found.token, kind="entity", target=found.target, readable=readable)

    def _presentation_document_title(kb: KnowledgeBaseInfo, db_file: Path, doc_id: str, *, include_hidden: bool) -> str:
        """The title of ``doc_id`` when it is a document of ``kb`` that the requester may see. Else 404, also for a document of another knowledge base. The rule is the rule of ``GET /document``: hidden and pending documents only with ``include_hidden``."""
        conn = dbm.connect_existing(db_file, readonly=True)
        try:
            row = dbm.get_document_row(conn, doc_id, kb_id=kb.id)
        finally:
            conn.close()
        if row is None:
            raise HTTPException(status_code=404, detail="document not found")
        status = str(row["extraction_status"] or "extracted") if "extraction_status" in row.keys() else "extracted"
        if not include_hidden and (bool(row["hidden"]) or status == "pending"):
            raise HTTPException(status_code=404, detail="document not found")
        return str(row["title"] or "")

    def _resolve_presentation_target(
        request: Request, doc_id: str = "", token: str = ""
    ) -> tuple[KnowledgeBaseInfo, Settings, Path, Path, str, str]:
        """The knowledge base and the document of a presentation request (security review AUTHZ-1, AUTHZ-2).

        A share token selects its own knowledge base (the token is the capability) and never a hidden or pending document. Else the selection rules apply (design Section 5.2): the path, or ``kb`` on a route without a namespace. There is no search in other knowledge bases. The ID must have the form of a document ID (400), and the document must be a document of the selected knowledge base that the requester may see (404). Each presentation route calls this before any file or LLM work.
        """
        from ..ontology.base import is_document_id

        if token:
            resolved = theme_mgr.resolve_share_token(token, include_hidden=False)
            if resolved is None:
                raise HTTPException(status_code=404, detail="not found")
            try:
                target_theme = theme_mgr.get_kb(resolved[0])
            except KnowledgeBaseNotFound:
                # 삭제된 지식 베이스의 공유 토큰은 찾지 못한 것으로 본다
                raise HTTPException(status_code=404, detail="not found") from None
            theme_settings = theme_mgr.get_settings_for_kb(target_theme.id, s)
            doc_obj = resolved[2]
            token_doc_id = str(doc_obj.get("id", ""))
            if doc_obj.get("hidden") or not is_document_id(token_doc_id):
                raise HTTPException(status_code=404, detail="not found")
            title = _presentation_document_title(target_theme, theme_settings.db_file, token_doc_id, include_hidden=False)
            return target_theme, theme_settings, theme_settings.db_file, theme_settings.data_dir, token_doc_id, title
        if not is_document_id(doc_id):
            raise HTTPException(status_code=400, detail="invalid document id")
        target_theme, theme_settings = _get_theme_settings(request)
        title = _presentation_document_title(target_theme, theme_settings.db_file, doc_id, include_hidden=_sees_hidden(request, target_theme))
        return target_theme, theme_settings, theme_settings.db_file, theme_settings.data_dir, doc_id, title

    def _presentation_style_error(theme: Any, transition: Any) -> str | None:
        """The error text when the reveal.js theme or transition of a request is not a known value (security review XSS-1). The values go into the attribute lines of the deck."""
        if not isinstance(theme, str) or not isinstance(transition, str):
            return "theme and transition must be strings"
        try:
            get_slide_renderer().validate_presentation_style(theme, transition)
        except ValueError as exc:
            return str(exc)
        return None

    def _presentation_style_response(theme: Any, transition: Any) -> JSONResponse | None:
        error = _presentation_style_error(theme, transition)
        return None if error is None else JSONResponse({"error": "invalid_presentation_style", "detail": error}, status_code=400)

    def _presentation_record(record: dict[str, Any]) -> dict[str, Any]:
        """A presentation record for a JSON response. The path of the file on the server is not sent (security review AUTHZ-2)."""
        return {k: v for k, v in record.items() if k != "file_path"}

    def _presentation_sealed_json() -> JSONResponse:
        return JSONResponse(
            {"error": "presentation_sealed", "detail": "Presentations are temporarily sealed for redesign."},
            status_code=410,
            headers={"cache-control": "no-store"},
        )

    async def presentation_page(request: Request) -> Response:
        """``GET /p/presentation?id=`` or ``?s=``: sealed for redesign (returns 410 Gone)."""
        return PlainTextResponse("Presentations are temporarily unavailable.", status_code=410, headers={"cache-control": "no-store"})

    async def document_presentation_get_route(request: Request) -> JSONResponse:
        return _presentation_sealed_json()

    async def document_presentation_generate_route(request: Request) -> JSONResponse:
        return _presentation_sealed_json()

    async def document_presentation_compose_route(request: Request) -> JSONResponse:
        return _presentation_sealed_json()

    async def document_presentation_compile_route(request: Request) -> JSONResponse:
        return _presentation_sealed_json()

    async def document_presentation_adoc_route(request: Request) -> Response:
        return _presentation_sealed_json()

    mcp_app = build_mcp_app(s, theme_mgr=theme_mgr, svc=svc, service_pool=service_pool)

    async def mcp_route(request: Request) -> Response:
        guard = LargePayloadGuard(request)
        if not guard.check_initial():
            return JSONResponse({"error": "server_busy", "message": "Server is busy; retry later"}, status_code=429, headers={"Retry-After": "1"})

        response_meta: dict = {}
        chunks: list[bytes] = []

        async def send(message: dict) -> None:
            if guard.busy:
                return
            if message["type"] == "http.response.start":
                response_meta["status"] = message["status"]
                response_meta["headers"] = message.get("headers", [])
            elif message["type"] == "http.response.body":
                chunks.append(message.get("body", b""))

        try:
            try:
                await mcp_app(request.scope, guard.make_receive(), send)
            except LargePayloadBusy:
                pass
            if guard.busy:
                return JSONResponse({"error": "server_busy", "message": "Server is busy; retry later"}, status_code=429, headers={"Retry-After": "1"})
        finally:
            guard.release()
        status_code = response_meta.get("status", 500)
        resp = Response(
            content=b"".join(chunks),
            status_code=status_code,
        )
        for k, v in response_meta.get("headers", []):
            name = k.decode("latin-1")
            if name.lower() == "content-length":
                continue
            resp.headers[name] = v.decode("latin-1")

        if status_code >= 400:
            from ..store.telemetry import record_mcp_telemetry

            principal = getattr(request.state, PRINCIPAL_STATE_KEY, None)
            client_attr = None
            if principal is not None and not principal.is_anonymous:
                client_attr = principal.credential_id or principal.channel
            record_mcp_telemetry(
                s.data_dir,
                client_id=client_attr,
                call_type="http_mcp",
                tool_name=None,
                status="UNAUTHORIZED" if status_code == 401 else "ERROR",
                error_code=status_code,
                error_message=f"HTTP {status_code}",
                response_bytes=len(resp.body) if hasattr(resp, "body") else len(b"".join(chunks)),
            )

        return resp

    async def download_support_bundle_route(request: Request) -> Response:
        from ..ops.support_bundle import get_support_bundle, lookup_support_bundle_by_token

        token = str(request.path_params.get("token", "")).strip()
        if not token or len(token) < 16:
            return PlainTextResponse("Not Found", status_code=404)

        record = await asyncio.to_thread(lookup_support_bundle_by_token, s.data_dir, token)
        if not record:
            return PlainTextResponse("Not Found", status_code=404)

        bundle = await asyncio.to_thread(get_support_bundle, s.data_dir, token)
        if not bundle:
            return JSONResponse(
                {"error": "support bundle has expired and was purged"},
                status_code=410,
            )

        filepath = Path(bundle["filepath"])
        if not filepath.is_file():
            return PlainTextResponse("Not Found", status_code=404)

        return FileResponse(
            str(filepath),
            media_type="application/zstd",
            filename=bundle["filename"],
            headers={
                "Cache-Control": "no-store, private",
                "Content-Disposition": f'attachment; filename="{bundle["filename"]}"',
            },
        )

    async def create_graph_bundle_route(request: Request) -> JSONResponse:
        from ..ops.graph_bundle import create_graph_bundle

        scope = request_auth_scope(request)
        if scope != "owner":
            raise HTTPException(status_code=401, detail="owner authorization required")

        content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        if content_type in ("application/json", "application/problem+json"):
            body = await _json_object(request)
        else:
            body = {}

        theme, _ = _get_theme_settings(request)
        kb_id = theme.id
        # The data bundle of a shared knowledge base (design Section 13.2) is for its moderators and the admin: the capability ``settings`` of the route. The registry records the account that made it, because a shared knowledge base has no owner account.
        bundle_account = request_principal(request).account_id if theme.is_shared else None

        source_channel = str(body.get("source_channel") or "api")
        if source_channel not in {"api", "telegram_command", "telegram_callback"}:
            source_channel = "api"

        def _generate() -> dict[str, Any]:
            info = create_graph_bundle(
                s,
                kb_id=kb_id,
                request_context={"channel": source_channel},
                account_id=bundle_account,
            )
            return info.to_dict()

        try:
            bundle_dict = await asyncio.to_thread(_generate)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=scrub_exception(exc))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=scrub_exception(exc))
        return JSONResponse(bundle_dict)

    async def download_graph_bundle_route(request: Request) -> Response:
        from ..ops.graph_bundle import get_graph_bundle, lookup_graph_bundle_by_token

        token = str(request.path_params.get("token", "")).strip()
        if not token or len(token) < 16:
            return PlainTextResponse("Not Found", status_code=404)

        record = await asyncio.to_thread(lookup_graph_bundle_by_token, s.data_dir, token)
        if not record:
            return PlainTextResponse("Not Found", status_code=404)

        bundle = await asyncio.to_thread(get_graph_bundle, s.data_dir, token)
        if not bundle:
            return JSONResponse(
                {"error": "graph bundle has expired and was purged"},
                status_code=410,
            )

        filepath = Path(bundle["filepath"])
        if not filepath.is_file():
            return PlainTextResponse("Not Found", status_code=404)

        return FileResponse(
            str(filepath),
            media_type="application/zstd",
            filename=bundle["filename"],
            headers={
                "Cache-Control": "no-store, private",
                "Content-Disposition": f'attachment; filename="{bundle["filename"]}"',
            },
        )

    @asynccontextmanager
    async def app_lifespan(_app: Starlette):
        from ..ops.support_bundle import purge_expired_bundles
        from ..ops.graph_bundle import purge_expired_graph_bundles

        from ..ops.host_runtime import set_api_loop

        set_api_loop(asyncio.get_running_loop())
        await asyncio.to_thread(purge_expired_bundles, s.data_dir)
        await asyncio.to_thread(purge_expired_graph_bundles, s.data_dir)
        # Skip flat presentation file relocation while presentations are sealed for redesign.
        backup_task = asyncio.create_task(_account_backup_scheduler())
        from ..feeds.poller import run_scheduler as _feed_poll_scheduler

        feed_task = asyncio.create_task(_feed_poll_scheduler(s))
        from ..federation.media_proxy import run_cleanup_scheduler as _media_cleanup_scheduler

        def _stored_translation_sweep() -> None:
            # A stored translation is kept while its object is on this server (FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md unit FNU4): after the retention run, the translations of the posts that went are deleted.
            from ..store import client_db as _client_db
            from ..translation import service as _translation_service

            client_path = _client_db.client_db_path(s.db_file)
            if not client_path.exists():
                return
            conn = dbm.connect_existing(s.db_file, readonly=True)
            client = _client_db.connect_client_existing(client_path)
            try:
                removed = _translation_service.sweep_stored(conn, client, origin=runtime_cfg.public_origin.rstrip("/"), settings_lang=getattr(s, "ui_lang", "") or None)
                if removed:
                    log.info("stored translations: %d translation(s) without their object deleted", removed)
            finally:
                client.close()
                conn.close()

        def _daily_data_sweeps() -> None:
            # The clients of /oauth/register that got no grant (security review RATE-3) and expired transient OAuth rows. An error here does not stop the sweep of the stored translations.
            try:
                oauth_conn = dbm.connect_existing(s.db_file)
                try:
                    pruned = dbm.prune_unused_oauth_clients(oauth_conn)
                    transient = dbm.prune_expired_oauth_transient_rows(oauth_conn)
                finally:
                    oauth_conn.close()
                if pruned:
                    log.info("oauth clients: %d registered client(s) without a grant deleted", pruned)
                if any(transient.values()):
                    log.info(
                        "oauth transient rows deleted: pending=%d device=%d codes=%d",
                        transient["pending_requests"],
                        transient["device_codes"],
                        transient["codes"],
                    )
            except Exception as exc:  # noqa: BLE001
                log.warning("oauth client sweep failed: %s", type(exc).__name__)
            try:
                from ..store import auth_db as _auth_db

                auth_path = _auth_db.auth_db_path(s.data_dir)
                if auth_path.is_file():
                    auth_conn = sqlite3.connect(str(auth_path), timeout=5.0)
                    try:
                        auth_conn.execute("PRAGMA busy_timeout=5000;")
                        pruned_states = _auth_db.prune_stale_oidc_states(auth_conn)
                        pruned_throttle = _auth_db.prune_login_throttle(auth_conn)
                    finally:
                        auth_conn.close()
                    if pruned_states or pruned_throttle:
                        log.info("auth transient rows deleted: oidc_states=%d login_throttle=%d", pruned_states, pruned_throttle)
            except Exception as exc:  # noqa: BLE001
                log.warning("auth transient sweep failed: %s", type(exc).__name__)
            _stored_translation_sweep()

        media_cleanup_task = asyncio.create_task(_media_cleanup_scheduler(s, after_retention=_daily_data_sweeps))
        from ..notifications.sender import run_scheduler as _web_push_scheduler

        web_push_task = asyncio.create_task(_web_push_scheduler(s))
        from ..federation.opinion_scheduler import run_scheduler as _opinion_scheduler

        opinion_task = asyncio.create_task(_opinion_scheduler(s))
        # The status check at the IdP of the accounts created through an IdP (external IdP completion design XA13).
        idp_status_task = asyncio.create_task(_idp_status_scheduler(s))
        # The retention of the log files (TIME_AND_LOG_UNIFICATION_DESIGN.md Section 3.8 "Retention (TD13)"): at the start and one time each day.
        from ..ops.log_retention import run_scheduler as _log_retention_scheduler

        log_retention_task = asyncio.create_task(_log_retention_scheduler(s))
        from ..federation.actor_hydrate import run_backfill_scheduler as _actor_hydrate_scheduler

        actor_hydrate_task = asyncio.create_task(_actor_hydrate_scheduler(s))
        sse_stop_event = asyncio.Event()
        _app.state.sse_stop_event = sse_stop_event
        case_events.install_case_event_broadcaster()
        webhook_wake_event = asyncio.Event()
        _lifespan_loop = asyncio.get_running_loop()

        def _webhook_wake_listener(_events: list[dict[str, Any]] | tuple[dict[str, Any], ...] | Any) -> None:
            if not _lifespan_loop.is_closed():
                try:
                    _lifespan_loop.call_soon_threadsafe(webhook_wake_event.set)
                except RuntimeError:
                    pass

        cases.register_case_event_listener(_webhook_wake_listener)

        async def _case_webhook_scheduler() -> None:
            while not sse_stop_event.is_set():
                try:
                    await asyncio.wait_for(webhook_wake_event.wait(), timeout=30.0)
                except asyncio.TimeoutError:
                    pass
                webhook_wake_event.clear()
                if sse_stop_event.is_set():
                    break
                try:
                    if Path(s.db_file).is_file():
                        await case_webhooks.run_webhook_dispatch_once(s.db_file, settings=s)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001
                    log.warning("case webhook scheduler failed: %s", type(exc).__name__)

        webhook_task = asyncio.create_task(_case_webhook_scheduler())
        try:
            async with mcp_app.router.lifespan_context(mcp_app):
                yield
        finally:
            sse_stop_event.set()
            webhook_wake_event.set()
            cases.unregister_case_event_listener(_webhook_wake_listener)
            case_events.uninstall_case_event_broadcaster()
            for task in (backup_task, feed_task, media_cleanup_task, web_push_task, opinion_task, idp_status_task, log_retention_task, actor_hydrate_task, webhook_task):
                task.cancel()
                try:
                    await task
                except (asyncio.CancelledError, Exception):  # noqa: BLE001
                    pass

    async def _account_backup_scheduler() -> None:
        """계정 자동 백업(``account_backup.run_due_backups``)을 주기적으로 실행한다. 첫 실행은 기동 1분 뒤다."""
        from ..ops.account_backup import run_due_backups

        await asyncio.sleep(ACCOUNT_BACKUP_SCHEDULER_START_DELAY)
        while True:
            try:
                results = await asyncio.to_thread(run_due_backups, s)
                for item in results:
                    log.info("scheduled account backup: %s", item)
            except Exception as exc:  # noqa: BLE001
                log.warning("scheduled account backup cycle failed: %s", type(exc).__name__)
            await asyncio.sleep(ACCOUNT_BACKUP_SCHEDULER_INTERVAL)

    from ..core.ports import get_web_ui_renderer
    from . import oauth

    static_dir = get_web_ui_renderer().static_dir
    static_dir.mkdir(parents=True, exist_ok=True)

    routes = [
        Route("/health", health, methods=["GET"]),
        *build_public_site_routes(
            settings=s,
            theme_mgr=theme_mgr,
            sitemap_cache=_sitemap_cache,
        ),
        Route("/whoami", whoami, methods=["GET"]),
        Route("/home-profile", home_profile_route, methods=["GET"]),
        Route("/home-timeline", home_timeline_route, methods=["GET"]),
        Route("/home-followers", home_followers_route, methods=["GET", "HEAD"]),
        Route("/home-following", home_following_route, methods=["GET", "HEAD"]),
        Route("/followers", home_connections_page_route, methods=["GET", "HEAD"]),
        Route("/following", home_connections_page_route, methods=["GET", "HEAD"]),
        Route("/posts/{post_id}/thread", home_thread_route, methods=["GET", "HEAD"]),
        Route("/posts/{post_id}/thread/{key}", home_thread_frame_route, methods=["GET", "HEAD"]),
        Route("/stats", stats, methods=["GET"]),
        Route("/kb", kb_collection_route, methods=["GET", "HEAD"]),
        Route("/kb", kb_create_route, methods=["POST"]),
        Route("/", kb_settings_route, methods=["PATCH"]),
        Route("/", kb_delete_route, methods=["DELETE"]),
        Route("/membership", kb_join_route, methods=["POST"]),
        Route("/membership", kb_leave_route, methods=["DELETE"]),
        Route("/members", kb_members_route, methods=["GET", "HEAD"]),
        Route("/members/bulk", kb_members_bulk_route, methods=["POST"]),
        Route("/members/{account}", kb_member_change_route, methods=["PATCH"]),
        Route("/scribe-federation/terminate", kb_scribe_terminate_route, methods=["POST"]),
        Route("/cases", kb_cases_route, methods=["GET", "HEAD", "POST"]),
        Route("/cases/{case_id}", kb_case_detail_route, methods=["GET", "HEAD", "PATCH"]),
        Route("/cases/{case_id}/items", kb_case_items_route, methods=["POST"]),
        Route("/cases/{case_id}/items/{item_kind}/{item_id}", kb_case_item_delete_route, methods=["DELETE"]),
        Route("/cases/{case_id}/digest", kb_case_digest_route, methods=["GET", "HEAD"]),
        Route("/cases/{case_id}/research", kb_case_research_route, methods=["POST"]),
        Route("/cases/{case_id}/synthesis", kb_case_synthesis_route, methods=["GET", "HEAD", "POST"]),
        Route("/cases/{case_id}/guardrails", kb_case_guardrails_route, methods=["GET", "HEAD", "PATCH"]),
        Route("/timeline/permissions", kb_timeline_permissions_route, methods=["GET", "HEAD"]),
        Route("/timeline/media", kb_timeline_media_route, methods=["POST"]),
        Route("/timeline", kb_timeline_route, methods=["GET", "HEAD", "POST"]),
        Route("/timeline/{post_id}/react", kb_timeline_react_route, methods=["POST"]),
        Route("/events/stream", kb_events_stream_route, methods=["GET", "HEAD"]),
        Route("/events/inbox", kb_events_inbox_route, methods=["GET", "HEAD"]),
        Route("/events/ack", kb_events_ack_route, methods=["POST"]),
        Route("/webhooks", kb_webhooks_route, methods=["GET", "HEAD", "POST"]),
        Route("/webhooks/{webhook_id}", kb_webhook_detail_route, methods=["PATCH", "DELETE"]),
        Route("/webhooks/{webhook_id}/rotate-secret", kb_webhook_rotate_secret_route, methods=["POST"]),
        Route("/webhooks/{webhook_id}/deliveries", kb_webhook_deliveries_route, methods=["GET", "HEAD"]),
        Route("/moderation-log", kb_moderation_log_route, methods=["GET", "HEAD"]),
        Route("/auto-denials", kb_auto_denials_route, methods=["GET", "HEAD"]),
        Route("/auto-denials/{account}", kb_auto_denial_route, methods=["PUT", "DELETE"]),
        Route("/api/seed-entities/search", seed_entities_search_route, methods=["GET", "HEAD"]),
        Route("/api/auto-rule", auto_rule_route, methods=["GET", "HEAD", "PUT"]),
        Route("/api/auto-rule/dry-run", auto_rule_dry_run_route, methods=["POST"]),
        Route("/api/contributions", account_contributions_route, methods=["GET", "HEAD"]),
        Route("/api/contribution-blocks", contribution_blocks_route, methods=["GET", "HEAD"]),
        Route("/api/contribution-blocks/{document}", contribution_block_route, methods=["PUT", "DELETE"]),
        Route("/api/mutual-collaborations", mutual_collaborations_route, methods=["GET", "HEAD", "POST"]),
        Route("/api/mutual-collaborations/{account}", mutual_collaboration_route, methods=["PUT", "DELETE"]),
        Route("/api/admin/auto-contribution", admin_auto_contribution_route, methods=["GET", "HEAD", "PUT"]),
        Route("/api/reputation", reputation_route, methods=["GET", "HEAD"]),
        Route("/api/admin/reputations", admin_reputations_route, methods=["GET", "HEAD"]),
        Route("/api/admin/expansion/shadow", admin_expansion_shadow_route, methods=["GET", "HEAD"]),
        Route("/api/admin/expansion/shadow/{record_id}/verdict", admin_expansion_shadow_verdict_route, methods=["PUT"]),
        Route("/api/me/pair-review/items", pair_review_items_route, methods=["GET", "HEAD"]),
        Route("/api/me/pair-review/items/{item_id}/verdict", pair_review_verdict_route, methods=["PUT", "DELETE"]),
        Route("/api/me/pair-review/stats", pair_review_stats_route, methods=["GET", "HEAD"]),
        Route("/api/admin/pair-review/report", admin_pair_review_report_route, methods=["GET", "HEAD"]),
        Route("/api/admin/reputations/settings", admin_reputation_settings_route, methods=["PUT"]),
        Route("/api/admin/themes", admin_themes_route, methods=["GET", "HEAD", "POST"]),
        Route("/api/admin/themes/settings", admin_themes_settings_route, methods=["PUT"]),
        Route("/api/admin/themes/judge", admin_themes_judge_route, methods=["POST"]),
        Route("/api/admin/themes/{number}", admin_theme_route, methods=["PATCH", "DELETE"]),
        Route("/api/admin/themes/{number}/knowledge-bases/{kb}", admin_theme_member_route, methods=["PUT"]),
        Route("/api/admin/themes/{number}/remote-knowledge-bases/{remote_id}", admin_theme_remote_member_route, methods=["PUT"]),
        Route("/api/admin/themes/{number}/merge", admin_theme_merge_route, methods=["POST"]),
        Route("/api/kb/similar", kb_similar_route, methods=["GET", "HEAD"]),
        Route("/submissions", submissions_route, methods=["GET", "HEAD", "POST"]),
        Route("/submissions/{number}", submission_route, methods=["GET", "HEAD"]),
        Route("/curations", kb_curations_route, methods=["POST"]),
        Route("/remote-sources", kb_remote_sources_route, methods=["GET", "HEAD"]),
        Route("/remote-collaborators", kb_remote_collaborators_route, methods=["GET", "HEAD", "POST"]),
        Route("/remote-collaborators/{grant}", kb_remote_collaborator_route, methods=["DELETE"]),
        Route("/api/kb/remote-grants", kb_remote_grants_route, methods=["GET", "HEAD"]),
        Route("/contributions", kb_contribute_route, methods=["POST"]),
        Route("/contributions", kb_contributions_route, methods=["GET", "HEAD"]),
        Route("/contributions/{number}", kb_contribution_withdraw_route, methods=["DELETE"]),
        Route("/contributions/{number}", kb_contribution_review_route, methods=["PATCH"]),
        Route("/contributions/{number}/remove", kb_contribution_remove_route, methods=["POST"]),
        Route("/contributions/{number}/retry", kb_contribution_retry_route, methods=["POST"]),
        Route("/api/admin/kb/{number}/moderators/{account}", admin_kb_moderator_route, methods=["PUT", "DELETE"]),
        Route("/api/admin/kb/{number}/worldview-override", admin_kb_worldview_override_route, methods=["POST"]),
        Route("/themes", themes_collection_route, methods=["GET", "HEAD"]),
        *build_providers_limits_routes(
            get_settings_fn=_get_current_settings,
            update_settings_fn=_set_current_settings,
            service_pool=service_pool,
        ),
        Route("/ingest", do_ingest, methods=["POST"]),
        Route("/api/federation/timeline/{item_id}/ingest", federation_timeline_ingest_route, methods=["POST"]),
        Route("/api/feeds/items/{item_id}/ingest", feed_item_ingest_route, methods=["POST"]),
        Route("/ingest-stream", ingest_stream_route, methods=["POST"]),
        Route("/reingest", do_reingest, methods=["POST"]),
        Route("/reingest-stream", reingest_stream_route, methods=["POST"]),
        Route("/regenerate", do_regenerate, methods=["POST"]),
        Route("/regenerate-stream", regenerate_stream_route, methods=["POST"]),
        Route("/ingest/active", active_ingest_route, methods=["GET"]),
        Route("/search", do_search, methods=["POST"]),
        Route("/directory", public_directory_route, methods=["GET", "HEAD"]),
        Route("/tags/{tag}", public_tag_route, methods=["GET", "HEAD"]),
        *build_public_about_routes(settings=s, ctx=account_routes.context),
        Route("/", workspace_ui, methods=["GET"]),
        Route("/syndication", syndication_ui_route, methods=["GET", "HEAD"]),
        Route("/api/syndication/dispatch", syndication_dispatch_route, methods=["POST"]),
        Route("/api/syndication/dispatches", syndication_dispatches_route, methods=["GET"]),
        Route("/api/syndication/link-preview", syndication_link_preview_route, methods=["POST"]),
        Route("/api/syndication/mediation", syndication_mediation_route, methods=["GET", "HEAD"]),
        Route("/graph", graph_data, methods=["GET"]),
        Route("/entities", workspace_view_page_route, methods=["GET", "HEAD"]),
        Route("/node", node_detail, methods=["GET"]),
        Route("/documents", documents_list_route, methods=["GET", "HEAD"]),
        Route("/image", image_route, methods=["GET"]),
        Route("/images/{filename:path}", presentation_image_route, methods=["GET", "HEAD"]),
        Route("/p/images/{filename:path}", presentation_image_route, methods=["GET", "HEAD"]),
        Route("/document", document_detail_route, methods=["GET"]),
        Route("/document/seen", document_seen_route, methods=["POST"]),
        Route("/document/pin", document_pin_route, methods=["POST"]),
        Route("/document/hide", document_hide_route, methods=["POST"]),
        Route("/document/title", document_title_route, methods=["POST"]),
        Route("/document/purge", document_purge_route, methods=["POST"]),
        Route("/document/presentation", document_presentation_get_route, methods=["GET", "HEAD"]),
        Route("/document/presentation/generate", document_presentation_generate_route, methods=["POST"]),
        Route("/document/presentation/compose", document_presentation_compose_route, methods=["POST"]),
        Route("/document/presentation/compile", document_presentation_compile_route, methods=["POST"]),
        Route("/document/presentation/adoc", document_presentation_adoc_route, methods=["GET", "PUT"]),
        Route("/synthesize", synthesize_route, methods=["POST"]),
        Route("/research", research_route, methods=["POST"]),
        Route("/entity/primary-label", entity_primary_label_route, methods=["POST"]),
        Route("/resolution/rollback", rollback_resolution_route, methods=["POST"]),
        Route("/resolution/decisions", resolution_decisions_route, methods=["GET"]),
        Route("/share", create_share_route, methods=["POST"]),
        Route("/share", stop_share_route, methods=["DELETE"]),
        Route("/silvercord/{token}", permalink_route, methods=["GET", "HEAD"]),
        Route("/silvercord/{token}/workspace", permalink_workspace_route, methods=["GET", "HEAD"]),
        Route("/silvercord/{token}/raw", permalink_raw_route, methods=["GET", "HEAD"]),
        Route("/silvercord/{token}/export/{format}", permalink_export_route, methods=["GET", "HEAD"]),
        Route("/silvercord/{token}/graph", permalink_graph_route, methods=["GET", "HEAD"]),
        Route("/silvercord/{token}/renditions/{template}", permalink_rendition_route, methods=["GET", "HEAD"]),
        Route("/silvercord/{token}/renditions/remote/{key}", permalink_remote_rendition_route, methods=["GET", "HEAD"]),
        Route("/silvercord/{token}/renditions/remote/{key}/opinions", permalink_remote_opinions_route, methods=["GET", "HEAD"]),
        Route("/silvercord/{token}/renditions/remote/{rkey}/opinions/{key}", permalink_remote_opinion_frame_route, methods=["GET", "HEAD"]),
        Route("/silvercord/{token}/opinions", permalink_opinions_route, methods=["GET", "HEAD"]),
        Route("/silvercord/{token}/renditions/{template}/opinions", permalink_opinions_route, methods=["GET", "HEAD"]),
        Route("/silvercord/{token}/opinions/{key}", permalink_opinion_frame_route, methods=["GET", "HEAD"]),
        Route("/silvercord/{token}/renditions/{template}/opinions/{key}", permalink_opinion_frame_route, methods=["GET", "HEAD"]),
        Route("/entity/{token}", entity_address_route, methods=["GET", "HEAD"]),
        Route("/entities/{entity_id}/share", entity_share_route, methods=["POST", "DELETE"]),
        Route("/p/presentation", presentation_page, methods=["GET", "HEAD"]),
        Route("/support/bundle/{token}", download_support_bundle_route, methods=["GET"]),
        Route("/media/scribe/{media_id}", scribe_media_fetch_route, methods=["GET", "HEAD"]),
        Route("/support/graph-bundle", create_graph_bundle_route, methods=["POST"]),
        Route("/support/graph-bundle/{token}", download_graph_bundle_route, methods=["GET"]),
        *build_reference_routes(runtime_cfg),
        *build_interaction_timing_routes(),
        *build_v1_routes(
            s,
            context=v1_ctx,
        ),
        *oauth.build_oauth_routes(),
        *build_client_extraction_routes(
            get_settings_fn=_get_current_settings,
            svc=svc,
            theme_mgr=theme_mgr,
            get_personal_kb_ctx=_get_personal_kb_ctx,
        ),
        Route("/mcp", mcp_route, methods=["GET", "POST"]),
        *account_routes.routes,
        Mount("/static/locales", StaticFiles(directory=str(LOCALES_DIR), check_dir=False), name="static-locales"),
        Mount(
            "/static",
            BundleStaticFiles(
                directory=str(static_dir),
                bundles=get_web_ui_renderer().bundle_assets,
                theme_css_provider=lambda: get_web_ui_renderer().compose_style_css("default").encode("utf-8"),
            ),
            name="static",
        ),
    ]

    app = Starlette(
        debug=False,
        routes=routes,
        # Starlette의 ServerErrorMiddleware 안쪽에서 endpoint 예외를 먼저 정제한다.
        middleware=[Middleware(ErrorBoundaryMiddleware)],
        exception_handlers={HTTPException: _http_error, policy.ProviderPolicyError: _policy_error},
        lifespan=app_lifespan,
    )
    app.state.runtime_config = runtime_cfg
    app.state.settings = s

    def _add_static(prefix: str, path: str | Path, name: str = "static") -> None:
        p = Path(path)
        p.mkdir(parents=True, exist_ok=True)
        norm_prefix = "/" + prefix.strip("/")
        for r in app.router.routes:
            if isinstance(r, Mount) and r.path == norm_prefix:
                return
        app.router.mount(norm_prefix, StaticFiles(directory=str(p), check_dir=False), name=name)

    app.router.add_static = _add_static  # type: ignore[attr-defined]
    app.router.add_static("/static/", path=str(static_dir), name="static")

    namespace_directory = SqliteNamespaceDirectory(s.db_file)

    # GateMiddleware는 없앴다(§5.1 Rev. 2.3). 정적 자산도 HostRouter와 보안 헤더 안쪽을 지난다.
    public_app = wrap_public_web_app(
        app,
        s,
        theme_manager=theme_mgr,
        namespace_directory=namespace_directory,
    )
    # The permalink route gives a request to the public application again (``_dispatch_workspace``). Not to the listener wrappers: the edge listener reads and removes its header from the outer request, so an inner request through it gets 400.
    app.state.permalink_public_app = public_app
    return wrap_listeners(public_app, s)


def run_api() -> int:
    s = get_settings()
    try:
        import uvicorn
    except Exception as exc:  # noqa: BLE001
        print(f"Uvicorn 미설치: {exc}\n  uv sync 후 다시 시도하세요.")
        return 2

    from ..core.log_paths import claire_log_dir, daily_log_handler, is_daily_log_handler
    from ..core.timefmt import configure_process_logging

    # Before create_app: the MCP server calls logging.basicConfig with a second form when the root logger has no handler.
    configure_process_logging()
    # The file log of the api service (docs/design/TIME_AND_LOG_UNIFICATION_DESIGN.md Section 3.8). Without CLAIRE_LOG_DIR the process writes no log file.
    service_log_dir = claire_log_dir(s.log_dir)
    if service_log_dir is not None:
        api_log_file = service_log_dir / "api.log"
        root_logger = logging.getLogger()
        if not any(is_daily_log_handler(h, api_log_file) for h in root_logger.handlers):
            try:
                root_logger.addHandler(daily_log_handler(api_log_file))
            except OSError as exc:
                print(f"Cannot write the api log {api_log_file}: {type(exc).__name__}: {exc}", flush=True)

    try:
        conn = dbm.connect(s.db_file)
        try:
            dbm.init_db(conn)
        finally:
            conn.close()

        runtime = WebRuntimeConfig.from_settings(s)
        app = create_app(s)
    except ValueError as exc:
        print(f"웹 서비스 설정 오류: {exc}")
        return 2

    from ..ops.host_runtime import start_host_recorder

    start_host_recorder(s.data_dir, "api", log_dir=s.log_dir, public_url=getattr(s, "public_url", None), api_address=(str(s.inject_host), int(s.inject_port)))

    from .dev_listeners import dev_listeners

    prototype_authority_value = runtime.host_roles.prototype if runtime.host_roles is not None else None
    listeners = dev_listeners(s, prototype=prototype_authority_value)
    # The prototype listener (RD20) is a tool of the maintainer on a fixed port. When another process has that port (a second development server, parallel tests), the server starts without it.
    optional_listeners = set(listeners[1:]) - set(dev_listeners(s))
    listen = ", ".join(f"{host}:{port}" for host, port in listeners)
    print(
        "Claire ASGI 웹 서비스 시작: "
        f"{runtime.public_origin} "
        f"(listen={listen}, env={runtime.environment})",
        flush=True,
    )
    uvicorn_options: dict[str, Any] = {
        "workers": 1,
        "access_log": False,
        "proxy_headers": False,
        "server_header": False,
        "limit_concurrency": 64,
        "timeout_keep_alive": 5,
        # Uvicorn adds no own handlers: its loggers go to the root handlers (standard error and api.log, TR3 lines).
        "log_config": None,
    }
    import socket

    from .bot_internal import bot_service_key_path, bot_socket_path
    from .federation_internal import ServiceKeyError, ensure_service_key, federation_socket_path, open_federation_socket

    # The internal federation listener (docs/implementation/FEDERATION.md). A failure here does not stop the public service: the sidecar cannot connect, and the federation readiness check shows that state.
    internal_path = federation_socket_path(s.data_dir)
    internal_sock: socket.socket | None = None
    bot_path = bot_socket_path(s.data_dir)
    bot_sock: socket.socket | None = None
    if hasattr(socket, "AF_UNIX"):
        try:
            internal_sock = open_federation_socket(internal_path)
        except OSError as exc:
            print(f"internal federation listener failed {internal_path}: {exc}", flush=True)
        try:
            ensure_service_key(bot_service_key_path(s.data_dir))
            bot_sock = open_federation_socket(bot_path)
        except (OSError, ServiceKeyError) as exc:
            print(f"internal bot listener failed {bot_path}: {exc}", flush=True)
    # The edge listener (CLAIRE_EDGE_LISTENER=1, api/edge_listener.py). The edge service has no other way to Claire, so a failure here stops the start.
    edge_path = None
    edge_sock: socket.socket | None = None
    if getattr(s, "edge_listener", False) is True:
        from .edge_listener import edge_socket_path

        edge_path = edge_socket_path(s.data_dir)
        try:
            edge_sock = open_federation_socket(edge_path)
        except OSError as exc:
            print(f"edge listener failed {edge_path}: {exc}", flush=True)
            if internal_sock is not None:
                internal_sock.close()
            if bot_sock is not None:
                bot_sock.close()
            return 1
    if internal_sock is None and bot_sock is None and edge_sock is None and len(listeners) == 1:
        uvicorn.run(app, host=s.inject_host, port=s.inject_port, **uvicorn_options)
        return 0

    # One Server opens all listener sockets: the app listener, the development role-host ports (§5.1, O16), and the internal federation socket.
    # One Server for each listener would run the lifespan (MCP session manager and others) more than one time and would replace the signal handlers.
    sockets: list[socket.socket] = []
    try:
        if internal_sock is not None:
            sockets.append(internal_sock)
        if bot_sock is not None:
            sockets.append(bot_sock)
        if edge_sock is not None:
            sockets.append(edge_sock)
        for host, port in listeners:
            sock = socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET, socket.SOCK_STREAM)
            # Each accepted connection gets this option from the listener. Without it the body of an answer waits for the acknowledgement of the header segment (the Nagle algorithm against the delayed acknowledgement of the client): each request after the first one on a connection then takes 40 ms more. asyncio sets the option only for a socket that was made with the TCP protocol number, and this socket has the number 0.
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            sockets.append(sock)
            optional = (host, port) in optional_listeners
            # SO_REUSEADDR lets two processes bind the same port; the second one then fails at listen(). The optional prototype listener listens at once, so that a port in use is found here and skipped.
            if not optional:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.bind((host, port))
                if optional:
                    sock.listen(128)
            except OSError as exc:
                if (host, port) in optional_listeners:
                    print(f"prototype listener skipped {host}:{port}: {exc}", flush=True)
                    sockets.remove(sock)
                    sock.close()
                    continue
                print(f"listen 실패 {host}:{port}: {exc}")
                return 1
            sock.set_inheritable(True)
        config = uvicorn.Config(app, host=s.inject_host, port=s.inject_port, **uvicorn_options)
        server = uvicorn.Server(config)
        for sock in sockets:
            if sock.family in (socket.AF_INET, socket.AF_INET6):
                bound_host, bound_port = sock.getsockname()[:2]
                logging.getLogger("uvicorn.error").info("Uvicorn running on http://%s:%d", bound_host, bound_port)
        if internal_sock is not None:
            logging.getLogger("uvicorn.error").info("Internal federation listener on unix:%s", internal_path)
        if bot_sock is not None:
            logging.getLogger("uvicorn.error").info("Internal bot listener on unix:%s", bot_path)
        if edge_sock is not None:
            logging.getLogger("uvicorn.error").info("Edge listener on unix:%s", edge_path)
        try:
            server.run(sockets=sockets)
        except KeyboardInterrupt:
            pass
    finally:
        for sock in sockets:
            sock.close()
        if internal_sock is not None:
            try:
                internal_path.unlink()
            except OSError:
                pass
        if bot_sock is not None:
            try:
                bot_path.unlink()
            except OSError:
                pass
        if edge_sock is not None and edge_path is not None:
            try:
                edge_path.unlink()
            except OSError:
                pass
    return 0 if server.started else 1
