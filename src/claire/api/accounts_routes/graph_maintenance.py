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
import importlib
import json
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
from ...store import document_merge as dm_store
from .. import alias_correction_view as view
from ..principal import request_principal
from ..security import read_json_body
from ..v1.document_merge import build_proposal_item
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
DOC_MERGE_SETTINGS_API_PATH: Final = "/api/admin/graph/document-merge/settings"
DOC_MERGE_SWEEP_API_PATH: Final = "/api/admin/graph/document-merge/sweep"
DOC_MERGE_REPORT_API_PATH: Final = "/api/admin/graph/document-merge/report"
DOC_MERGE_PROPOSALS_API_PATH: Final = "/api/admin/graph/document-merge/proposals"
AUDIT_CLEANUP: Final = "graph_reference_cleanup"
AUDIT_SETTINGS: Final = "alias_correction_settings"
AUDIT_SWEEP: Final = "alias_correction_sweep"
AUDIT_DOC_MERGE_SETTINGS: Final = "document_merge_settings"
AUDIT_DOC_MERGE_SWEEP: Final = "document_merge_sweep"
CASES_LIMIT_MAX: Final = 200
_NO_STORE: Final = {"Cache-Control": "no-store"}

_DM_SETTINGS_PREFIX: Final = "document_merge."
_DM_DEFAULT_SETTINGS: Final[dict[str, Any]] = {
    "sweep_enabled": False,
    "sweep_interval_hours": 24,
    "max_calls_per_run": 50,
    "confidence_threshold": 0.8,
    "minhash_threshold": 0.8,
    "minhash_min_len": 100,
    "entity_jaccard_threshold": 0.5,
    "entity_min_shared": 2,
    "embed_cosine_threshold": 0.88,
    "embed_top_k": 5,
    "date_window_days": 7.0,
    "consecutive_window_seconds": 3600.0,
    "max_duplicate_cluster": 8,
    "max_compilation_cluster": 20,
}
_DM_SETTING_RANGES: Final[dict[str, tuple[float, float] | tuple[int, int] | list[str]]] = {
    "sweep_interval_hours": (1, 8760),
    "max_calls_per_run": (1, 10000),
    "confidence_threshold": (0.0, 1.0),
    "minhash_threshold": (0.0, 1.0),
    "minhash_min_len": (0, 100000),
    "entity_jaccard_threshold": (0.0, 1.0),
    "entity_min_shared": (1, 100),
    "embed_cosine_threshold": (0.0, 1.0),
    "embed_top_k": (1, 100),
    "date_window_days": (0.0, 365.0),
    "consecutive_window_seconds": (0.0, 2592000.0),
    "max_duplicate_cluster": (2, 100),
    "max_compilation_cluster": (2, 200),
}
_DM_BOOL_SETTINGS: Final[frozenset[str]] = frozenset({"sweep_enabled"})
_DM_INT_SETTINGS: Final[frozenset[str]] = frozenset({
    "sweep_interval_hours",
    "max_calls_per_run",
    "minhash_min_len",
    "entity_min_shared",
    "embed_top_k",
    "max_duplicate_cluster",
    "max_compilation_cluster",
})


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


def _dm_extract_module() -> Any | None:
    try:
        return importlib.import_module("claire.extract.document_merge")
    except ModuleNotFoundError as exc:
        if exc.name == "claire.extract.document_merge":
            return None
        raise


def _dm_sweep_module() -> Any | None:
    try:
        return importlib.import_module("claire.extract.document_merge_sweep")
    except ModuleNotFoundError as exc:
        if exc.name in ("claire.extract.document_merge_sweep", "claire.extract.document_merge"):
            return None
        raise


def _dm_parse_setting(name: str, value: Any) -> Any:
    if name not in _DM_DEFAULT_SETTINGS:
        raise ValueError(f"unknown document merge setting: {name}")
    if name in _DM_BOOL_SETTINGS:
        if isinstance(value, bool):
            return value
        if isinstance(value, str) and value.strip().lower() in ("true", "false", "1", "0"):
            return value.strip().lower() in ("true", "1")
        raise ValueError(f"{name} must be a boolean")
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a number, not boolean")
    bounds = _DM_SETTING_RANGES[name]
    low, high = float(bounds[0]), float(bounds[1])
    if name in _DM_INT_SETTINGS:
        if isinstance(value, float) and not value.is_integer():
            raise ValueError(f"{name} must be an integer")
        try:
            num_i = int(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{name} must be an integer") from exc
        if not (int(low) <= num_i <= int(high)):
            raise ValueError(f"{name} must be between {int(low)} and {int(high)}")
        return num_i
    try:
        num_f = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be a number") from exc
    if not (low <= num_f <= high):
        raise ValueError(f"{name} must be between {low} and {high}")
    return num_f


def _dm_read_settings_fallback(conn: Any) -> dict[str, Any]:
    out = dict(_DM_DEFAULT_SETTINGS)
    rows = conn.execute("SELECT key, value FROM server_settings WHERE key LIKE ?", (_DM_SETTINGS_PREFIX + "%",)).fetchall()
    for row in rows:
        name = str(row["key"]).removeprefix(_DM_SETTINGS_PREFIX)
        if name not in out:
            continue
        raw = row["value"]
        try:
            parsed = json.loads(raw) if isinstance(raw, str) else raw
        except (TypeError, ValueError):
            parsed = raw
        out[name] = _dm_parse_setting(name, parsed)
    return out


def _dm_ranges_from_module(mod: Any | None) -> dict[str, list[Any]]:
    merged: dict[str, tuple[Any, Any] | list[Any]] = dict(_DM_SETTING_RANGES)
    if mod is not None:
        for attr in ("SETTING_RANGES", "INT_RANGES", "FLOAT_RANGES"):
            raw = getattr(mod, attr, None)
            if isinstance(raw, dict):
                for k, v in raw.items():
                    short = str(k).removeprefix(_DM_SETTINGS_PREFIX)
                    if isinstance(v, (tuple, list)) and len(v) == 2:
                        merged[short] = (v[0], v[1])
    return {k: [v[0], v[1]] for k, v in merged.items() if isinstance(v, (tuple, list)) and len(v) == 2}


def _dm_settings_view(conn: Any) -> dict[str, Any]:
    mod = _dm_extract_module()
    if mod is not None and hasattr(mod, "read_settings"):
        raw = mod.read_settings(conn)
        settings = {str(k).removeprefix(_DM_SETTINGS_PREFIX): v for k, v in raw.items()}
    else:
        settings = _dm_read_settings_fallback(conn)
    return {
        "settings": settings,
        "ranges": _dm_ranges_from_module(mod),
    }


def _dm_kb_counts(conn: Any, kb_ids: list[int]) -> dict[str, int]:
    if not kb_ids:
        return {"open_candidates": 0, "open_proposals": 0, "open_merges": 0, "split_merges": 0}
    marks = ",".join("?" for _ in kb_ids)
    open_candidates = int(conn.execute(f"SELECT COUNT(*) FROM document_merge_candidates WHERE kb_id IN ({marks}) AND status='open'", kb_ids).fetchone()[0])
    open_proposals = int(conn.execute(f"SELECT COUNT(*) FROM document_merge_proposals WHERE kb_id IN ({marks}) AND status='open'", kb_ids).fetchone()[0])
    open_merges = int(conn.execute(f"SELECT COUNT(*) FROM document_merges WHERE kb_id IN ({marks}) AND split_at IS NULL", kb_ids).fetchone()[0])
    split_merges = int(conn.execute(f"SELECT COUNT(*) FROM document_merges WHERE kb_id IN ({marks}) AND split_at IS NOT NULL", kb_ids).fetchone()[0])
    return {
        "open_candidates": open_candidates,
        "open_proposals": open_proposals,
        "open_merges": open_merges,
        "split_merges": split_merges,
    }


def _dm_labels_report(conn: Any, kb_ids: list[int]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    if not kb_ids:
        for kind in dm_store.MERGE_KINDS:
            out[kind] = {"correct": 0, "wrong": 0, "rejected_proposals": 0, "split_merges": 0, "precision": None}
        return out
    marks = ",".join("?" for _ in kb_ids)
    for kind in dm_store.MERGE_KINDS:
        applied_open = int(conn.execute(f"SELECT COUNT(*) FROM document_merges WHERE kb_id IN ({marks}) AND kind=? AND split_at IS NULL", (*kb_ids, kind)).fetchone()[0])
        rejected = int(conn.execute(f"SELECT COUNT(*) FROM document_merge_proposals WHERE kb_id IN ({marks}) AND kind=? AND status='rejected'", (*kb_ids, kind)).fetchone()[0])
        split_wrong = int(
            conn.execute(
                f"SELECT COUNT(*) FROM document_merges WHERE kb_id IN ({marks}) AND kind=? AND split_at IS NOT NULL AND split_reason IN ('person', 'proposal')",
                (*kb_ids, kind),
            ).fetchone()[0]
        )
        correct = applied_open
        wrong = rejected + split_wrong
        total = correct + wrong
        out[kind] = {
            "correct": correct,
            "wrong": wrong,
            "rejected_proposals": rejected,
            "split_merges": split_wrong,
            "precision": round(correct / total, 4) if total > 0 else None,
        }
    return out


def _doc_merge_sweep_worker(ctx: AccountsContext, kb_ids: list[int] | None, settings: Any, sweep_mod: Any) -> None:
    try:
        conn = dbm.connect_existing(ctx.db_file)
    except Exception:  # noqa: BLE001
        if hasattr(sweep_mod, "release_reserved_sweep"):
            sweep_mod.release_reserved_sweep()
        log.exception("document merge: sweep failed to open database")
        return
    try:
        from ...extract.provider import get_provider

        provider = get_provider(settings) if settings is not None else None
        sweep_mod.run_sweep(
            conn,
            trigger="admin",
            kb_ids=kb_ids,
            provider=provider,
            data_dir=getattr(settings, "data_dir", None) or ctx.data_dir,
            reserved=True,
        )
    except Exception:  # noqa: BLE001
        log.exception("document merge: sweep from console failed")
    finally:
        conn.close()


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
            assert principal is not None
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

    async def doc_merge_settings_get(request: Request) -> Response:
        if _admin(request) is None:
            return not_found()

        def _read() -> dict[str, Any]:
            conn = open_db(ctx, readonly=True)
            try:
                return _dm_settings_view(conn)
            finally:
                conn.close()

        try:
            return JSONResponse(await asyncio.to_thread(_read), headers=_NO_STORE)
        except Exception as exc:
            if type(exc).__name__ in ("InvalidDocumentMergeSetting", "ValueError"):
                return json_error(409, "invalid_stored_setting", detail=str(exc))
            raise

    async def doc_merge_settings_put(request: Request) -> Response:
        principal = _admin(request)
        if principal is None:
            return not_found()
        if not same_origin(request):
            return json_error(403, "forbidden")
        body = await read_json_body(request)
        if not isinstance(body, dict) or not body:
            return json_error(400, "invalid_request")
        mod = _dm_extract_module()
        raw_updates = {str(name): value for name, value in body.items()}
        if mod is not None and hasattr(mod, "parse_setting"):
            parsed_updates: dict[str, Any] = {}
            for short_name, value in raw_updates.items():
                key = _DM_SETTINGS_PREFIX + short_name
                if hasattr(mod, "SETTING_KEYS") and key not in mod.SETTING_KEYS:
                    return json_error(400, "invalid_setting", field=short_name, detail="unknown setting")
                try:
                    parsed_updates[short_name] = mod.parse_setting(key, value)
                except Exception as exc:
                    if type(exc).__name__ in ("InvalidDocumentMergeSetting", "ValueError"):
                        return json_error(400, "invalid_setting", field=short_name, detail=str(exc))
                    raise
        elif mod is not None and hasattr(mod, "update_settings"):
            parsed_updates = raw_updates
        else:
            parsed_updates = {}
            for short_name, value in raw_updates.items():
                try:
                    parsed_updates[short_name] = _dm_parse_setting(short_name, value)
                except ValueError as exc:
                    return json_error(400, "invalid_setting", field=short_name, detail=str(exc))

        def _write() -> dict[str, Any]:
            conn = open_db(ctx)
            try:
                if mod is not None and hasattr(mod, "update_settings"):
                    mod.update_settings(conn, parsed_updates, updated_by=principal.account_id)
                else:
                    import time

                    now = time.time()
                    for short_name, val in parsed_updates.items():
                        conn.execute(
                            "INSERT INTO server_settings (key, value, updated_at, updated_by) VALUES (?, ?, ?, ?) "
                            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at, updated_by=excluded.updated_by",
                            (_DM_SETTINGS_PREFIX + short_name, json.dumps(val), now, principal.account_id),
                        )
                    conn.commit()
                out = _dm_settings_view(conn)
            finally:
                conn.close()
            _audit(ctx, principal, AUDIT_DOC_MERGE_SETTINGS, {"changed": sorted(parsed_updates), "values": {k: out["settings"][k] for k in sorted(parsed_updates)}})
            return out

        try:
            return JSONResponse(await asyncio.to_thread(_write), headers=_NO_STORE)
        except Exception as exc:
            if type(exc).__name__ in ("InvalidDocumentMergeSetting", "ValueError"):
                return json_error(400, "invalid_setting", detail=str(exc))
            raise

    async def doc_merge_sweep(request: Request) -> Response:
        principal = _admin(request)
        if principal is None:
            return not_found()
        if not same_origin(request):
            return json_error(403, "forbidden")
        body = await read_json_body(request)
        if not isinstance(body, dict) or set(body) != {"kb"}:
            return json_error(400, "invalid_request", fields=["kb"])
        sweep_mod = _dm_sweep_module()

        def _prepare() -> Response | tuple[tuple[str, view.KbRow | None], Any, bool]:
            conn = open_db(ctx, readonly=True)
            try:
                scope = _kb_scope(conn, body["kb"], principal.account_id)
                if scope is None:
                    return not_found()
                if sweep_mod is None:
                    return json_error(503, "sweep_unavailable")
                try:
                    _dm_settings_view(conn)
                except Exception as exc:
                    if type(exc).__name__ in ("InvalidDocumentMergeSetting", "ValueError"):
                        return json_error(409, "invalid_stored_setting", detail=str(exc))
                    raise
            finally:
                conn.close()
            settings = _current_settings(ctx)
            has_key = bool(str(getattr(settings, "gemini_api_key", "") or "").strip())
            return scope, settings, has_key

        prepared = await asyncio.to_thread(_prepare)
        if isinstance(prepared, Response):
            return prepared
        assert sweep_mod is not None
        scope, settings, has_key = prepared
        kb_ids = None if scope[1] is None else [scope[1].id]
        if not sweep_mod.reserve_sweep():
            return json_error(409, "sweep_running")
        try:
            await asyncio.to_thread(_audit, ctx, principal, AUDIT_DOC_MERGE_SWEEP, {"kb": scope[0]})
            threading.Thread(target=_doc_merge_sweep_worker, args=(ctx, kb_ids, settings, sweep_mod), name="document-merge-sweep", daemon=True).start()
        except BaseException:
            sweep_mod.release_reserved_sweep()
            raise
        return JSONResponse({"started": True, "kb": scope[0], "no_key": not has_key}, status_code=202, headers=_NO_STORE)

    async def doc_merge_report(request: Request) -> Response:
        principal = _admin(request)
        if principal is None:
            return not_found()

        def _report() -> dict[str, Any]:
            conn = open_db(ctx, readonly=True)
            try:
                kbs = view.content_kbs(conn, principal.account_id)
                others = view.other_personal_kb_ids(conn, principal.account_id)
                sweep_mod = _dm_sweep_module()
                base: dict[str, Any] = {}
                if sweep_mod is not None and hasattr(sweep_mod, "report"):
                    base = dict(sweep_mod.report(conn))
                running = bool(sweep_mod.sweep_is_running()) if sweep_mod is not None and hasattr(sweep_mod, "sweep_is_running") else False
                last = base.pop("last_sweep", None)
                last_run_raw = base.pop("last_run", None)
                if not isinstance(last, dict) and isinstance(last_run_raw, dict):
                    last = dict(last_run_raw)
                if not isinstance(last, dict):
                    latest = dm_store.latest_run(conn)
                    if latest is not None:
                        last = dict(latest)
                if isinstance(last, dict):
                    scope = _scope_view(conn, last.get("kb_scope"), principal.account_id)
                    last = dict(last, kb_scope="all" if scope["all"] else ",".join(k["kb"] for k in scope["knowledge_bases"]), scope=scope)
                kb_rows = [dict(k.to_dict(), **_dm_kb_counts(conn, [k.id])) for k in kbs]
                other_counts = dict(_dm_kb_counts(conn, others), knowledge_bases=len(others))
                return {
                    **base,
                    "running": running,
                    "last_sweep": last,
                    "labels": _dm_labels_report(conn, [k.id for k in kbs] + others),
                    "knowledge_bases": kb_rows,
                    "other_personal": other_counts,
                }
            finally:
                conn.close()

        return JSONResponse(await asyncio.to_thread(_report), headers=_NO_STORE)

    async def doc_merge_proposals(request: Request) -> Response:
        principal = _admin(request)
        if principal is None:
            return not_found()
        q = request.query_params
        status = q.get("status") or None
        kind = q.get("kind") or None
        if status is not None and status not in dm_store.PROPOSAL_STATUSES:
            return json_error(400, "invalid_request", field="status")
        if kind is not None and kind not in dm_store.PROPOSAL_KINDS:
            return json_error(400, "invalid_request", field="kind")
        raw_limit = q.get("limit", "50")
        if not raw_limit.isascii() or not raw_limit.isdigit() or not (1 <= int(raw_limit) <= CASES_LIMIT_MAX):
            return json_error(400, "invalid_request", field="limit")

        def _list() -> dict[str, Any] | None:
            assert principal is not None
            conn = open_db(ctx, readonly=True)
            try:
                all_content = view.content_kbs(conn, principal.account_id)
                raw_kb = q.get("kb", "all")
                selected = all_content
                if raw_kb != "all":
                    scope = _kb_scope(conn, raw_kb, principal.account_id)
                    if scope is None or scope[1] is None:
                        return None
                    selected = [scope[1]]
                by_id = {k.id: k for k in selected}
                rows: list[dict[str, Any]] = []
                for k in selected:
                    rows.extend(dm_store.list_proposals(conn, kb_id=k.id, status=status, kind=kind, limit=int(raw_limit)))
                rows.sort(key=lambda r: (float(r["created_at"]), int(r["id"])), reverse=True)
                items = [
                    build_proposal_item(conn, r, kb_number=by_id[int(r["kb_id"])].number, viewer_account_id=principal.account_id).model_dump()
                    for r in rows[: int(raw_limit)]
                ]
                others = view.other_personal_kb_ids(conn, principal.account_id)
                return {
                    "proposals": items,
                    "knowledge_bases": [k.to_dict() for k in all_content],
                    "other_personal": dict(_dm_kb_counts(conn, others), knowledge_bases=len(others)),
                }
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
        Route(DOC_MERGE_SETTINGS_API_PATH, doc_merge_settings_get, methods=["GET", "HEAD"]),
        Route(DOC_MERGE_SETTINGS_API_PATH, doc_merge_settings_put, methods=["PUT"]),
        Route(DOC_MERGE_SWEEP_API_PATH, doc_merge_sweep, methods=["POST"]),
        Route(DOC_MERGE_REPORT_API_PATH, doc_merge_report, methods=["GET", "HEAD"]),
        Route(DOC_MERGE_PROPOSALS_API_PATH, doc_merge_proposals, methods=["GET", "HEAD"]),
    ]


__all__ = ["admin_graph_body", "routes", "sweep_engine"]
