"""The console section ``/admin/graph`` (그래프 정비, Graph Maintenance) and its admin API (ALIAS_CORRECTION_DESIGN.md Sections 11 and 12.2).

- ``GET /api/admin/graph/overview``: the card "개요".
- ``GET /api/admin/graph/references?kb=<number>|all``: the counts of the broken reference cleanup without a change (``heal_graph`` with ``dry_run``).
- ``POST /api/admin/graph/references/cleanup`` with ``{"kb": <number> | "all"}``: the broken reference cleanup; ``admin_audit`` ``graph_reference_cleanup``.
- ``GET``, ``PUT /api/admin/alias-correction/settings``: the settings of Section 11.3; ``admin_audit`` ``alias_correction_settings``.
- ``POST /api/admin/alias-correction/sweep`` with ``{"kb": <number> | "all"}``: a sweep in a thread of this process; the request takes the lock of the sweep, thus 409 ``sweep_running`` while a sweep of this process runs, and 409 ``invalid_stored_setting`` when a stored setting is out of its range; ``admin_audit`` ``alias_correction_sweep``.
- ``GET /api/admin/alias-correction/report``: Section 10.3, and the state of the sweep. The scope of the last sweep has public numbers, not internal IDs.
- ``GET /api/admin/alias-correction/cases``: the cases of the knowledge bases where the administrator has ``maintain``.

Each caller that is not the server administrator gets 404. The content of a personal knowledge base of another account never goes out: one summed row of counts only (Section 11.1). ``api.security.ROUTE_POLICY`` has the access rules.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from typing import Any, Final

from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from ...extract import alias_correction as ac
from ...extract import alias_correction_sweep as acs
from ...extract.decisions_prelabel import CreateFn
from ...i18n import t
from ...store import alias_correction as ac_store
from ...store import auth_db
from ...store import db as dbm
from .. import alias_correction_view as view
from ..principal import request_principal
from ..security import read_json_body
from .admin import is_admin
from .common import AccountsContext, escape, json_error, not_found, open_auth_db, open_db, same_origin
from .console import _current_settings
from .console_ui import console_card, console_host

log = logging.getLogger(__name__)

OVERVIEW_API_PATH: Final = "/api/admin/graph/overview"
REFERENCES_API_PATH: Final = "/api/admin/graph/references"
CLEANUP_API_PATH: Final = "/api/admin/graph/references/cleanup"
SETTINGS_API_PATH: Final = "/api/admin/alias-correction/settings"
SWEEP_API_PATH: Final = "/api/admin/alias-correction/sweep"
REPORT_API_PATH: Final = "/api/admin/alias-correction/report"
CASES_API_PATH: Final = "/api/admin/alias-correction/cases"
AUDIT_CLEANUP: Final = "graph_reference_cleanup"
AUDIT_SETTINGS: Final = "alias_correction_settings"
AUDIT_SWEEP: Final = "alias_correction_sweep"
CASES_LIMIT_MAX: Final = 200
_NO_STORE: Final = {"Cache-Control": "no-store"}


def sweep_engine(settings: Any) -> tuple[str, CreateFn | None]:
    """The engine of a sweep from the console: the server Gemini key of ``settings`` (the live settings that the request read off the event loop, design D7), and no create function (the sweep makes the client of the key). Only the start script of the E2E server replaces this function (e2e/serve_api.py)."""
    return str(getattr(settings, "gemini_api_key", "") or ""), None


def admin_graph_body(ctx: AccountsContext) -> tuple[str, dict[str, Any]]:
    """The body of ``/admin/graph``: the hosts of the cards (``console_graph.js``: overview, cleanup, settings, state; then report, pair review, near-duplicate merge), between them the host of the case list and the case view (``console_alias_correction.js``), and the link to the laboratory."""
    del ctx
    cards = console_host("admin-graph-host", loading_text=t("console.common.loading"), attrs={"data-console-host": "admin-graph", "aria-label": t("console.graph.label")})
    cases = console_host("admin-graph-cases-host", loading_text=t("console.common.loading"), attrs={"data-console-host": "alias-correction", "data-ac-scope": "admin", "aria-label": t("console.graph.cases_label")})
    more = console_host("admin-graph-more-host", loading_text=t("console.common.loading"), attrs={"data-console-host": "admin-graph-more", "aria-label": t("console.graph.more_label")})
    link = console_card(
        escape(t("console.graph.lab.title")),
        f'<p class="hint">{escape(t("console.graph.lab.hint"))}</p><div class="console-actions"><a class="pref-btn" href="/laboratory/shadows" id="admin-graph-lab-link">{escape(t("console.graph.lab.link"))}</a></div>',
        id="admin-graph-lab",
        icon="eye",
        split=False,
        aria_label=t("console.graph.lab.title"),
    )
    return cards + cases + more + link, {}


def _audit(ctx: AccountsContext, principal: Any, action: str, detail: dict[str, Any]) -> None:
    auth_conn = open_auth_db(ctx)
    try:
        auth_db.record_admin_audit(auth_conn, actor_account_id=principal.account_id, action=action, detail=detail)
    finally:
        auth_conn.close()


def _kb_scope(conn: Any, raw: Any, admin_account_id: int) -> tuple[str, view.KbRow | None] | None:
    """``all`` or a knowledge base where the administrator has ``maintain``. None: not valid, or another account's personal knowledge base (the caller gives 404)."""
    if raw == "all":
        return "all", None
    if not isinstance(raw, str) or not raw.strip().isdigit():
        return None
    kb = view.kb_by_number(conn, raw.strip())
    if kb is None or kb.id not in {k.id for k in view.content_kbs(conn, admin_account_id)}:
        return None
    return kb.number, kb


def _sweep_worker(ctx: AccountsContext, kb_ids: list[int] | None, api_key: str, create: CreateFn | None, settings: Any) -> None:
    """The thread of a sweep from the console. The request took the lock (``acs.reserve_sweep``); ``run_sweep`` releases it, or this function when the database does not open."""
    try:
        conn = dbm.connect_existing(ctx.db_file)
    except Exception:  # noqa: BLE001 - a thread of the api process; the log has the cause
        acs.release_reserved_sweep()
        log.exception("alias correction: the sweep from the console did not open the database")
        return
    try:
        acs.run_sweep(
            conn, trigger="admin", kb_ids=kb_ids, api_key=api_key, create=create,
            data_dir=getattr(settings, "data_dir", None) or ctx.data_dir,
            embedding_for=(lambda kb_id: ac.embedding_tools(settings, conn, kb_id)) if settings is not None else None,
            reserved=True,
        )
    except Exception:  # noqa: BLE001 - a thread of the api process; the log has the cause
        log.exception("alias correction: the sweep from the console failed")
    finally:
        conn.close()


def _scope_view(conn: Any, kb_scope: Any, admin_account_id: int) -> dict[str, Any]:
    """The scope of a sweep row for the console: ``all``, or the public number and the label of each knowledge base with content for the administrator, and a count of the other personal knowledge bases. The internal IDs of ``kb_scope`` never go out."""
    if kb_scope == "all":
        return {"all": True, "knowledge_bases": [], "other_personal": 0}
    wanted = [int(p) for p in str(kb_scope or "").split(",") if p.strip().isdigit()]
    visible = {k.id: k for k in view.content_kbs(conn, admin_account_id)}
    shown = [{"kb": visible[k].number, "label": visible[k].label} for k in wanted if k in visible]
    return {"all": False, "knowledge_bases": shown, "other_personal": len(wanted) - len(shown)}


def routes(ctx: AccountsContext) -> list[Route]:
    def _admin(request: Request) -> Any | None:
        principal = request_principal(request)
        return principal if is_admin(principal) else None

    async def overview(request: Request) -> Response:
        principal = _admin(request)
        if principal is None:
            return not_found()

        def _build() -> dict[str, Any]:
            conn = open_db(ctx, readonly=True)
            try:
                kbs = view.content_kbs(conn, principal.account_id)
                others = view.other_personal_kb_ids(conn, principal.account_id)
                # One read of the document IDs and the entity IDs for all rows (not one scan of all entities for each knowledge base).
                broken = dbm.heal_graph_dry_run_many(conn, [kb.id for kb in kbs] + others)
                rows = [dict(kb.to_dict(), **view.kb_counts(conn, [kb.id], broken_by_kb=broken)) for kb in kbs]
                contradictions = view.kb_contradictions(conn, kbs)
                return {"knowledge_bases": rows, "other_personal": dict(view.kb_counts(conn, others, broken_by_kb=broken), knowledge_bases=len(others)), "contradictions": contradictions}
            finally:
                conn.close()

        return JSONResponse(await asyncio.to_thread(_build), headers=_NO_STORE)

    async def references(request: Request) -> Response:
        principal = _admin(request)
        if principal is None:
            return not_found()
        raw = request.query_params.get("kb", "")

        def _check() -> dict[str, Any] | None:
            conn = open_db(ctx, readonly=True)
            try:
                scope = _kb_scope(conn, raw, principal.account_id)
                if scope is None:
                    return None
                counts = dbm.heal_graph(conn, kb_id=None if scope[1] is None else scope[1].id, dry_run=True)
                return {"kb": scope[0], "dry_run": True, "counts": counts, "broken_references": view.broken_reference_total(counts)}
            finally:
                conn.close()

        out = await asyncio.to_thread(_check)
        return not_found() if out is None else JSONResponse(out, headers=_NO_STORE)

    async def cleanup(request: Request) -> Response:
        principal = _admin(request)
        if principal is None:
            return not_found()
        if not same_origin(request):
            return json_error(403, "forbidden")
        body = await read_json_body(request)
        if not isinstance(body, dict) or set(body) != {"kb"}:
            return json_error(400, "invalid_request", fields=["kb"])

        def _run() -> dict[str, Any] | None:
            conn = open_db(ctx)
            try:
                scope = _kb_scope(conn, body["kb"], principal.account_id)
                if scope is None:
                    return None
                counts = dbm.heal_graph(conn, kb_id=None if scope[1] is None else scope[1].id)
            finally:
                conn.close()
            _audit(ctx, principal, AUDIT_CLEANUP, {"kb": scope[0], "counts": counts})
            return {"kb": scope[0], "dry_run": False, "counts": counts, "broken_references": view.broken_reference_total(counts)}

        out = await asyncio.to_thread(_run)
        return not_found() if out is None else JSONResponse(out, headers=_NO_STORE)

    async def settings_get(request: Request) -> Response:
        if _admin(request) is None:
            return not_found()

        def _read() -> dict[str, Any]:
            conn = open_db(ctx, readonly=True)
            try:
                return view.settings_view(conn)
            finally:
                conn.close()

        try:
            return JSONResponse(await asyncio.to_thread(_read), headers=_NO_STORE)
        except ac_store.InvalidAliasCorrectionSetting as exc:
            return json_error(409, "invalid_stored_setting", detail=str(exc))

    async def settings_put(request: Request) -> Response:
        principal = _admin(request)
        if principal is None:
            return not_found()
        if not same_origin(request):
            return json_error(403, "forbidden")
        body = await read_json_body(request)
        if not isinstance(body, dict) or not body:
            return json_error(400, "invalid_request")
        # Check each value before a write: a request with one value out of its range changes nothing.
        for name, value in body.items():
            key = ac_store.SETTINGS_PREFIX + str(name)
            if name not in view.SETTING_NAMES:
                return json_error(400, "invalid_setting", field=name, detail="unknown setting")
            try:
                if value is None:
                    if key not in ac_store.THRESHOLD_KEYS and key not in ac_store.RUN_CAP_KEYS:
                        raise ac_store.InvalidAliasCorrectionSetting(f"{key} must have a value")
                else:
                    ac_store.parse_setting(key, value)
            except ac_store.InvalidAliasCorrectionSetting as exc:
                return json_error(400, "invalid_setting", field=name, detail=str(exc))

        def _write() -> dict[str, Any]:
            conn = open_db(ctx)
            try:
                for name, value in body.items():
                    ac_store.write_setting(conn, ac_store.SETTINGS_PREFIX + name, value, updated_by=principal.account_id)
                out = view.settings_view(conn)
            finally:
                conn.close()
            _audit(ctx, principal, AUDIT_SETTINGS, {"changed": sorted(body), "values": {k: out["settings"][k] for k in sorted(body)}})
            return out

        return JSONResponse(await asyncio.to_thread(_write), headers=_NO_STORE)

    async def sweep(request: Request) -> Response:
        principal = _admin(request)
        if principal is None:
            return not_found()
        if not same_origin(request):
            return json_error(403, "forbidden")
        body = await read_json_body(request)
        if not isinstance(body, dict) or set(body) != {"kb"}:
            return json_error(400, "invalid_request", fields=["kb"])

        def _prepare() -> Response | tuple[tuple[str, view.KbRow | None], Any, str, CreateFn | None]:
            # Off the event loop: the scope, the stored settings, and the live server settings. Each error goes to the page here, not to a log of the thread.
            conn = open_db(ctx, readonly=True)
            try:
                scope = _kb_scope(conn, body["kb"], principal.account_id)
                if scope is None:
                    return not_found()
                try:
                    ac_store.read_settings(conn)
                except ac_store.InvalidAliasCorrectionSetting as exc:
                    return json_error(409, "invalid_stored_setting", detail=str(exc))
            finally:
                conn.close()
            settings = _current_settings(ctx)
            api_key, create = sweep_engine(settings)
            return scope, settings, api_key, create

        prepared = await asyncio.to_thread(_prepare)
        if isinstance(prepared, Response):
            return prepared
        scope, settings, api_key, create = prepared
        kb_ids = None if scope[1] is None else [scope[1].id]
        # The lock is taken on the event loop (a non-blocking acquire): a cancel of the request between the reserve and the thread start cannot keep it.
        if not acs.reserve_sweep():
            return json_error(409, "sweep_running")
        try:
            await asyncio.to_thread(_audit, ctx, principal, AUDIT_SWEEP, {"kb": scope[0]})
            threading.Thread(target=_sweep_worker, args=(ctx, kb_ids, api_key, create, settings), name="alias-correction-sweep", daemon=True).start()
        except BaseException:
            acs.release_reserved_sweep()
            raise
        return JSONResponse({"started": True, "kb": scope[0], "no_key": not api_key}, status_code=202, headers=_NO_STORE)

    async def report(request: Request) -> Response:
        principal = _admin(request)
        if principal is None:
            return not_found()

        def _report() -> dict[str, Any]:
            conn = open_db(ctx, readonly=True)
            try:
                out = dict(acs.report(conn), running=acs.sweep_is_running())
                last = out.get("last_sweep")
                if isinstance(last, dict):
                    scope = _scope_view(conn, last.get("kb_scope"), principal.account_id)
                    out["last_sweep"] = dict(last, kb_scope="all" if scope["all"] else ",".join(k["kb"] for k in scope["knowledge_bases"]), scope=scope)
                return out
            finally:
                conn.close()

        try:
            return JSONResponse(await asyncio.to_thread(_report), headers=_NO_STORE)
        except ac_store.InvalidAliasCorrectionSetting as exc:
            return json_error(409, "invalid_stored_setting", detail=str(exc))

    async def cases(request: Request) -> Response:
        principal = _admin(request)
        if principal is None:
            return not_found()
        q = request.query_params
        status = q.get("status") or None
        case_class = q.get("class") or None
        proposal = q.get("proposal") or None
        if case_class is not None and case_class not in ac_store.CASE_CLASSES:
            return json_error(400, "invalid_request", field="class")
        if proposal is not None and proposal not in ac_store.PROPOSALS:
            return json_error(400, "invalid_request", field="proposal")
        raw_limit = q.get("limit", "50")
        if not raw_limit.isdigit() or not (1 <= int(raw_limit) <= CASES_LIMIT_MAX):
            return json_error(400, "invalid_request", field="limit")
        auto = q.get("auto") == "1"

        def _list() -> dict[str, Any] | None:
            conn = open_db(ctx, readonly=True)
            try:
                kbs = view.content_kbs(conn, principal.account_id)
                raw_kb = q.get("kb", "all")
                if raw_kb != "all":
                    scope = _kb_scope(conn, raw_kb, principal.account_id)
                    if scope is None or scope[1] is None:
                        return None
                    kbs = [scope[1]]
                items = view.case_list(conn, kbs, viewer_account_id=principal.account_id, status=status, case_class=case_class, proposal=proposal, auto=auto, limit=int(raw_limit))
                return {"cases": items, "knowledge_bases": [k.to_dict() for k in view.content_kbs(conn, principal.account_id)]}
            finally:
                conn.close()

        out = await asyncio.to_thread(_list)
        return not_found() if out is None else JSONResponse(out, headers=_NO_STORE)

    return [
        Route(OVERVIEW_API_PATH, overview, methods=["GET", "HEAD"]),
        Route(REFERENCES_API_PATH, references, methods=["GET", "HEAD"]),
        Route(CLEANUP_API_PATH, cleanup, methods=["POST"]),
        Route(SETTINGS_API_PATH, settings_get, methods=["GET", "HEAD"]),
        Route(SETTINGS_API_PATH, settings_put, methods=["PUT"]),
        Route(SWEEP_API_PATH, sweep, methods=["POST"]),
        Route(REPORT_API_PATH, report, methods=["GET", "HEAD"]),
        Route(CASES_API_PATH, cases, methods=["GET", "HEAD"]),
    ]


__all__ = ["admin_graph_body", "routes", "sweep_engine"]
