"""서버 모드 설정·전환, 준비 검사 API (설계 §4.2, §8.6, §17.2, O6, O7).

- ``GET /admin/server``: 관리자 전용 HTML 페이지 (모드, G1-G9 준비 검사)
- ``GET /api/admin/server``: JSON API (현재 모드, readiness 검사 결과, network_mode_available)
- ``POST /api/admin/server/mode``: 모드 전환 API (단계 인증 필수)
- ``POST /api/admin/server/invites``: 비관리자 초대 코드 발급 허용 설정 API (단계 인증 필수)
- ``PUT /api/admin/server/languages``: 서버 기본 언어 저장 (ACCOUNT_PREFERRED_LANGUAGES_DESIGN.md P1, P3). ``admin_audit`` 기록
- ``PUT /api/admin/server/log-retention``: 로그 파일 보관 기간 저장 (TIME_AND_LOG_UNIFICATION_DESIGN.md Section 3.8 "Retention (TD13)"). 단계 인증, ``admin_audit`` 기록
- ``GET/HEAD/PUT /api/admin/server/crawling``: 공개 크롤링 및 사이트맵 설정 조회·저장 (단계 인증, ``admin_audit`` 기록)
- ``GET/HEAD/PUT /api/admin/server-tier``: 서버 등급 조회·저장 (설계 §10.3, P4 L4-c). PUT은 단계 인증, 검증 실패는 422, ``admin_audit`` 기록
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response
from starlette.routing import Route

from ...accounts import languages as languages_mod
from ...accounts import readiness
from ...accounts import server_tier
from ...accounts import ui_style_prefs
from ...accounts.provider_policy import TIER_FEATURES, ServerTier
from ...core.ports import get_web_ui_renderer
from ...i18n import t
from ...ops import log_retention
from ...store import accounts as accounts_store
from ...store import auth_db
from ...store import public_crawling
from ...store import usage_ledger
from ...store.knowledge_base import get_kb_manager
from ..principal import request_principal
from ..routes.public_site import public_sitemap_targets
from ..security import read_json_body
from .admin import is_admin
from .common import (
    AccountsContext,
    escape,
    json_error,
    kb_manager,
    not_found,
    open_auth_db,
    open_db,
    require_recent_auth,
    same_origin,
    t_code,
)
from .console import ADMIN_SPEC_BY_SLUG, _language_list_labels, _render_console_section
from .console_ui import (
    REAUTH_IDPS_SLOT_HTML,
    console_actions,
    console_card,
    console_disclosure,
    console_field,
    console_kv,
    console_language_list,
    console_notice,
    console_pill,
    console_result,
    console_table,
    console_toggle_row,
)

ADMIN_SERVER_PATH = "/admin/server"
ADMIN_SERVER_API_PATH = "/api/admin/server"
ADMIN_SERVER_MODE_PATH = "/api/admin/server/mode"
ADMIN_SERVER_INVITES_PATH = "/api/admin/server/invites"
ADMIN_SERVER_TIER_PATH = "/api/admin/server-tier"
ADMIN_SERVER_LANGUAGES_PATH = "/api/admin/server/languages"
ADMIN_SERVER_UI_STYLE_PATH = "/api/admin/server/ui-style"
ADMIN_SERVER_LOG_RETENTION_PATH = "/api/admin/server/log-retention"
ADMIN_SERVER_CRAWLING_PATH = "/api/admin/server/crawling"

_CRAWLING_ALLOWED_KEYS: frozenset[str] = frozenset({"robots_policy", "block_ai_crawlers", "sitemap_enabled", "sitemap_cache_ttl", "custom_rules"})
_CRAWLING_REQUIRED_KEYS: frozenset[str] = frozenset({"robots_policy", "block_ai_crawlers", "sitemap_enabled", "sitemap_cache_ttl"})

_LABELLED_FEATURES = ("expand", "stt", "vlm", "presentation", "synthesize")


def _feature_label(feature: str) -> str:
    """The name of a server tier feature in the active locale (catalog key ``console.admin.tier.feature.<feature>``)."""
    return t(f"console.admin.tier.feature.{feature}") if feature in _LABELLED_FEATURES else feature


def _server_tier_state(conn: Any) -> dict[str, Any]:
    """저장 상태: ``configured``(값 있음), ``valid``(``from_dict`` 통과), ``tier``(실행 중 집행에 쓰는 값, 깨졌으면 기본 none)."""
    raw = server_tier.read_stored_server_tier(conn)
    valid = False
    if raw is not None:
        try:
            server_tier.parse_server_tier(raw)
            valid = True
        except ValueError:
            valid = False
    return {
        "configured": raw is not None,
        "valid": valid,
        "tier": server_tier.load_server_tier(conn).to_dict(),
    }


def _usage_summary(conn: Any, auth_conn: Any) -> list[dict[str, Any]]:
    """이번 달(UTC) 계정별 사용량. 계정은 ``public_id``(문자열)로만 내보낸다."""
    snapshots = usage_ledger.list_usage(auth_conn)
    if not snapshots:
        return []
    public_ids = {int(r[0]): str(r[1]) for r in conn.execute("SELECT id, public_id FROM accounts")}
    return [
        {
            "public_id": public_ids.get(u.account_id),
            "tokens_in": u.tokens_in,
            "tokens_out": u.tokens_out,
            "ingests": u.ingests,
            "daily_ingests": u.daily_ingests,
        }
        for u in snapshots
    ]


def _render_server_tier_section(state: dict[str, Any]) -> str:
    tier = ServerTier.from_dict(state["tier"])
    if not state["configured"]:
        status = f'{console_pill(t("console.admin.tier.state.unset"), tone="danger")} {t_code("console.admin.tier.state.unset_hint", none="none")}'
    elif not state["valid"]:
        status = f'{console_pill(t("console.admin.tier.state.invalid"), tone="danger")} {t_code("console.admin.tier.state.invalid_hint", none="none")}'
    else:
        status = console_pill(t("console.admin.tier.state.set"), tone="ok")
    provider_labels = {"none": t("console.admin.tier.provider_none"), "gemini": "Google AI Studio (gemini)"}
    model_summary_text = (
        f'<code class="pref-mono">{escape(tier.model)}</code>'
        if tier.provider != "none" and tier.model
        else (escape(t("console.admin.tier.model_default")) if tier.provider != "none" else "-")
    )
    effort_summary_text = f'<code class="pref-mono">{escape(tier.max_effort)}</code>' if tier.provider != "none" else "-"
    model_summary = (
        '<div data-server-tier-model-summary>'
        + console_kv(
            [
                {"label": t("console.admin.tier.provider_field"), "value": provider_labels.get(tier.provider, tier.provider)},
                {"label": t("console.tier.model"), "value_html": model_summary_text},
                {"label": t("console.admin.tier.max_effort"), "value_html": effort_summary_text},
            ]
        )
        + f'<p class="hint">{escape(t("console.admin.tier.model_managed_hint"))} '
        + f'<a href="/admin/providers#prov-tier-model-form" data-server-tier-model-link>{escape(t("console.admin.tier.model_managed_link"))}</a></p>'
        + "</div>"
    )
    feature_boxes = "".join(
        f'<label class="check"><input type="checkbox" name="features" value="{escape(f)}"'
        f'{" checked" if f in tier.features else ""}> {escape(_feature_label(f))}</label>'
        for f in TIER_FEATURES
    )

    def num(name: str, label: str, value: int, minimum: int, hint: str = "") -> str:
        return console_field(
            label,
            f'<input type="number" name="{name}" class="pref-input" min="{minimum}" step="1" value="{value}" required>',
            hint_html=escape(hint) if hint else "",
        )

    # Provider, model, and max_effort are configured on /admin/providers#prov-tier-model-form; quotas and features remain here and save via PATCH /api/admin/server-tier.
    tier_form = (
        '<form class="tier-form" data-server-tier-form>'
        + f'<fieldset class="console-field"><legend>{escape(t("console.tier.features"))}</legend>{feature_boxes}</fieldset>'
        + num("monthly_tokens", t("console.admin.tier.monthly_tokens"), tier.monthly_tokens, 0, t("console.admin.tier.monthly_tokens_hint"))
        + num("daily_ingests", t("console.admin.tier.daily_ingests"), tier.daily_ingests, 0)
        + num("storage_mb", t("console.admin.accounts.userdb.quota_storage"), tier.storage_mb, 0)
        + num("max_documents", t("console.admin.tier.max_documents"), tier.max_documents, 0)
        + num("byok_max_concurrency", t("console.admin.tier.byok_concurrency"), tier.byok_max_concurrency, 1)
        + console_actions(f'<button type="submit" class="pref-btn pref-btn-accent">{escape(t("console.admin.tier.submit"))}</button>')
        + console_result(attrs={"data-server-tier-result": True})
        + "</form>"
    )
    reauth_form = (
        '<form class="tier-form" data-server-tier-reauth hidden>'
        + console_field(t("console.admin.tier.reauth"), '<input type="password" name="password" class="pref-input" autocomplete="current-password" required>', attrs={"data-reauth-password": True})
        + console_actions(f'<button type="submit" class="pref-btn pref-btn-accent" data-reauth-password>{escape(t("console.reauth.submit"))}</button>')
        + REAUTH_IDPS_SLOT_HTML
        + console_result(attrs={"data-server-tier-reauth-result": True})
        + "</form>"
    )
    body = (
        f'<p class="hint">{escape(t("console.common.status"))}: {status}</p>'
        + f'<p class="hint">{escape(t("console.admin.tier.hint"))}</p>'
        + model_summary
        + tier_form
        + reauth_form
    )
    return console_card(
        escape(t("console.admin.tier.title")),
        body,
        id="server-tier",
        icon="bolt",
        aria_label=t("console.admin.tier.label"),
    )


def _render_invites_policy_section(*, member_invites_enabled: bool) -> str:
    title = t("console.admin.server.invites.title")
    label = t("console.admin.server.invites.label")
    toggle_html = console_toggle_row(
        t("console.admin.server.invites.toggle_title"),
        "admin-member-invites-toggle",
        desc_html=escape(t("console.admin.server.invites.toggle_desc")),
        checked=member_invites_enabled,
        attrs={"aria-label": t("console.admin.server.invites.toggle_title")},
    )
    body = (
        toggle_html
        + console_result(id="server-invites-policy-result")
        + console_actions(f'<a class="pref-btn" href="/account/invites">{escape(t("console.admin.server.invites.manage_link"))}</a>')
    )
    return console_card(
        escape(title),
        body,
        id="server-invites-policy",
        icon="mail",
        hint_html=escape(t("console.admin.server.invites.hint")),
        aria_label=label,
    )


def _render_server_html(
    *,
    mode: str,
    readiness_report: readiness.ReadinessReport,
    network_mode_available: bool,
    tier_state: dict[str, Any],
    member_invites_enabled: bool = False,
) -> str:
    tier_section = _render_server_tier_section(tier_state)
    invites_policy_section = _render_invites_policy_section(member_invites_enabled=member_invites_enabled)
    mode_text = t("console.admin.server.mode_single") if mode == "single" else t("console.admin.server.mode_network")
    target_mode = "network" if mode == "single" else "single"

    if mode == "single":
        if not network_mode_available:
            mode_notice = console_notice(escape(t("console.admin.server.notice.limited")), tone="danger")
            can_switch = False
        elif not readiness_report.passed:
            failed_ids = [item.id for item in readiness_report.items if not item.passed]
            mode_notice = console_notice(escape(t("console.admin.server.notice.not_ready", items=", ".join(failed_ids))), tone="danger")
            can_switch = False
        else:
            mode_notice = console_notice(escape(t("console.admin.server.notice.ready")), tone="ok")
            can_switch = True

        mode_desc = (
            console_notice(
                f'<strong>{escape(t("console.admin.server.to_network.title"))}</strong>'
                "<ul>"
                f'<li>{t_code("console.admin.server.to_network.home", path="/@{admin_username}/")}</li>'
                f'<li>{t_code("console.admin.server.to_network.redirect", doc="/documents/…", theme="/entities/…")}</li>'
                "</ul>",
                tone="info",
            )
            + f'<label class="check"><input type="checkbox" name="confirm" required> {escape(t("console.admin.server.to_network.confirm"))}</label>'
        )
        btn_class = ' class="pref-btn pref-btn-accent"'
        btn_text = t("console.admin.server.switch_to_network")
    else:
        can_switch = True
        mode_notice = f'<p class="hint">{escape(t("console.admin.server.notice.network"))}</p>'
        mode_desc = (
            console_notice(
                f'<strong>{escape(t("console.admin.server.to_single.title"))}</strong>'
                "<ul>"
                f'<li>{escape(t("console.admin.server.to_single.members"))}</li>'
                f'<li>{escape(t("console.admin.server.to_single.username"))}</li>'
                f'<li>{t_code("console.admin.server.to_single.redirect", namespace="/@{admin}/…", root="/…")}</li>'
                "</ul>",
                tone="danger",
            )
            + f'<label class="check"><input type="checkbox" name="confirm" required> {escape(t("console.admin.server.to_single.confirm"))}</label>'
        )
        btn_class = ' class="pref-btn pref-btn-danger btn-danger"'
        btn_text = t("console.admin.server.switch_to_single")

    check_rows = []
    for item in readiness_report.items:
        status_tag = console_pill(t("console.readiness.passed"), tone="ok") if item.passed else console_pill(t("console.readiness.failed"), tone="danger")
        check_rows.append(f"<tr><td><code>{escape(item.id)}</code></td><td>{escape(item.name)}</td><td>{status_tag}</td><td>{escape(item.detail)}</td></tr>")
    checks_tbody = "".join(check_rows)

    readiness_summary = console_pill(t("console.admin.server.readiness_all"), tone="ok") if readiness_report.passed else console_pill(t("console.admin.server.readiness_not_passed"), tone="danger")
    mode_kv = console_kv(
        [
            {"label": t("console.admin.server.current_mode"), "value_html": f'<span class="badge">{escape(mode_text)}</span>'},
            {"label": t("console.admin.server.network_availability"), "value_html": f'<strong>{escape(t("console.admin.server.network_available") if network_mode_available else t("console.admin.server.network_limited"))}</strong>'},
            {"label": t("console.admin.server.readiness"), "value_html": readiness_summary},
        ]
    )
    mode_switch_form = (
        '<form class="mode-form" data-mode-switch-form>'
        + f'<input type="hidden" name="target_mode" value="{target_mode}">'
        + mode_desc
        + f'<button type="submit"{btn_class}{"" if can_switch else " disabled"}>{escape(btn_text)}</button>'
        + console_result(attrs={"data-mode-switch-result": True})
        + "</form>"
    )
    mode_reauth_form = (
        '<form class="mode-form" data-mode-switch-reauth hidden>'
        + f'<p class="hint">{escape(t("console.admin.server.reauth_hint"))}</p>'
        + console_field(t("console.settings.account.password"), '<input type="password" name="password" class="pref-input" autocomplete="current-password" required>', attrs={"data-reauth-password": True})
        + f'<button type="submit" class="pref-btn pref-btn-accent" data-reauth-password>{escape(t("console.admin.server.reauth_submit"))}</button>'
        + REAUTH_IDPS_SLOT_HTML
        + console_result(attrs={"data-mode-switch-reauth-result": True})
        + "</form>"
    )
    # Keep exact opening tag of #server-mode for tests checking '<section class="card" aria-label="Server mode" id="server-mode">'.
    mode_section = (
        f'<section class="card" aria-label="{escape(t("console.mode.title"))}" id="server-mode">'
        f'<h2><span data-icon="server"></span> {escape(t("console.mode.title"))}</h2>'
        f"{mode_kv}{mode_notice}{mode_switch_form}{mode_reauth_form}"
        "</section>"
    )
    readiness_section = console_card(
        escape(t("console.admin.server.readiness_title")),
        console_table(
            [
                t("console.readiness.col_item"),
                t("console.readiness.col_name"),
                t("console.common.status"),
                t("console.readiness.col_detail"),
            ],
            checks_tbody,
        ),
        icon="check-circle",
        aria_label=t("console.admin.server.readiness_label"),
    )
    return f"{mode_section}{readiness_section}{tier_section}{invites_policy_section}"


def _db_lock_health_snapshot(settings: Any) -> dict[str, Any]:
    """Collect SQLite write-lock contention metrics and live job queue counts."""
    from ...ingest import active as active_ingest
    from ...store import db as dbm
    from ...store import rendition_jobs as rj_store
    from ...store import telemetry

    summary = telemetry.summarize_db_lock_health(settings.data_dir)
    active_slots = 0
    try:
        active_slots = sum(1 for job in active_ingest.get_active_jobs(settings.data_dir) if job.get("active"))
    except Exception:  # noqa: BLE001
        active_slots = 0

    queued_inbox = 0
    queued_renditions = 0
    waiting_parent_renditions = 0
    db_file = Path(settings.db_file)
    if db_file.is_file():
        conn = None
        try:
            conn = dbm.connect_existing(db_file, readonly=True)
            row = conn.execute("SELECT COUNT(*) FROM raw_inbox WHERE status = 'queued'").fetchone()
            queued_inbox = int(row[0] or 0) if row else 0
            if rj_store._table_exists(conn):
                rj_rows = conn.execute(
                    "SELECT status, COUNT(*) AS cnt FROM rendition_jobs WHERE status IN ('queued', 'waiting_parent') GROUP BY status"
                ).fetchall()
                for r in rj_rows:
                    if r["status"] == "queued":
                        queued_renditions = int(r["cnt"] or 0)
                    elif r["status"] == "waiting_parent":
                        waiting_parent_renditions = int(r["cnt"] or 0)
        except Exception:  # noqa: BLE001
            pass
        finally:
            if conn is not None:
                conn.close()

    return {
        **summary,
        "live_queue": {
            "active_slots": active_slots,
            "max_slots": active_ingest._MAX_EXPENSIVE_JOBS,
            "queued_inbox": queued_inbox,
            "queued_renditions": queued_renditions,
            "waiting_parent_renditions": waiting_parent_renditions,
        },
    }


def _render_db_health_section(health: dict[str, Any]) -> str:
    """Render the Admin Server SQLite write-lock monitoring card using console_ui builders."""
    from .console_ui import time_html

    status = str(health.get("status") or "healthy")
    if status not in {"healthy", "watch", "action_recommended"}:
        status = "healthy"
    metrics = health.get("metrics") or {}
    thresholds = health.get("thresholds") or {}
    live_queue = health.get("live_queue") or {}
    recent_events = health.get("recent_events") or []

    status_tone_map = {"healthy": "ok", "watch": "warn", "action_recommended": "danger"}
    notice_tone_map = {"healthy": "info", "watch": "warn", "action_recommended": "danger"}
    status_pill = console_pill(
        t(f"console.admin.server.db_health.status.{status}"),
        tone=status_tone_map[status],
        attrs={"data-db-lock-status": status},
    )
    notice_html = console_notice(
        escape(
            t(
                f"console.admin.server.db_health.guidance.{status}",
                watch_retries=thresholds.get("watch_retries_24h", 3),
                watch_slow=thresholds.get("watch_slow_waits_24h", 5),
                action_retries=thresholds.get("action_retries_24h", 15),
                action_p95=thresholds.get("action_p95_wait_ms_24h", 1500),
            )
        ),
        tone=notice_tone_map[status],
        attrs={"data-db-lock-guidance": status},
    )

    kv_html = console_kv(
        [
            {
                "label": t("console.admin.server.db_health.kv.active_slots"),
                "value": f'{int(live_queue.get("active_slots", 0))} / {int(live_queue.get("max_slots", 4))}',
                "attrs": {"data-db-lock-metric": "active_slots"},
            },
            {
                "label": t("console.admin.server.db_health.kv.queued"),
                "value": t(
                    "console.admin.server.db_health.kv.queued_fmt",
                    inbox=int(live_queue.get("queued_inbox", 0)),
                    renditions=int(live_queue.get("queued_renditions", 0)),
                    waiting=int(live_queue.get("waiting_parent_renditions", 0)),
                ),
                "attrs": {"data-db-lock-metric": "queued"},
            },
            {
                "label": t("console.admin.server.db_health.kv.retries"),
                "value": f'{int(metrics.get("retries_24h", 0))} / {int(metrics.get("retries_7d", 0))}',
                "attrs": {"data-db-lock-metric": "retries"},
            },
            {
                "label": t("console.admin.server.db_health.kv.failures"),
                "value": f'{int(metrics.get("failures_24h", 0))} / {int(metrics.get("failures_7d", 0))}',
                "attrs": {"data-db-lock-metric": "failures"},
            },
            {
                "label": t("console.admin.server.db_health.kv.slow_waits"),
                "value": str(int(metrics.get("slow_waits_24h", 0))),
                "attrs": {"data-db-lock-metric": "slow_waits"},
            },
            {
                "label": t("console.admin.server.db_health.kv.latency"),
                "value": f'{int(metrics.get("p95_wait_ms_24h", 0))} ms / {int(metrics.get("max_wait_ms_24h", 0))} ms',
                "attrs": {"data-db-lock-metric": "latency"},
            },
        ]
    )

    outcome_tones = {"lock_failed": "danger", "retried_ok": "warn", "slow_wait": "neutral"}
    if recent_events:
        row_parts: list[str] = []
        for ev in recent_events:
            ts_val = float(ev.get("timestamp") or 0)
            ts_html = time_html(ts_val) if ts_val else "-"
            outcome = str(ev.get("outcome") or "slow_wait")
            outcome_label = t(f"console.admin.server.db_health.outcome.{outcome}") if outcome in outcome_tones else outcome
            outcome_pill = console_pill(outcome_label, tone=outcome_tones.get(outcome, "neutral"))
            db_op = f'{ev.get("db_name") or "claire.db"} · {ev.get("operation") or "-"}'
            wait_attempts = f'{int(ev.get("wait_ms") or 0)} ms ({int(ev.get("attempts") or 1)}x)'
            err_text = str(ev.get("error_message") or "-")
            row_parts.append(
                "<tr>"
                f'<td class="pref-mono">{ts_html}</td>'
                f"<td><code class=\"pref-mono\">{escape(db_op)}</code></td>"
                f"<td>{outcome_pill}</td>"
                f'<td class="pref-mono">{escape(wait_attempts)}</td>'
                f"<td>{escape(err_text)}</td>"
                "</tr>"
            )
        rows_html = "".join(row_parts)
    else:
        rows_html = f'<tr><td colspan="5" style="color:var(--muted);text-align:center;">{escape(t("console.admin.server.db_health.events_empty"))}</td></tr>'

    table_html = console_table(
        [
            t("console.admin.server.db_health.col.time"),
            t("console.admin.server.db_health.col.operation"),
            t("console.admin.server.db_health.col.outcome"),
            t("console.admin.server.db_health.col.wait"),
            t("console.admin.server.db_health.col.error"),
        ],
        rows_html,
        tbody_id="server-db-lock-events-tbody",
    )

    return console_card(
        escape(t("console.admin.server.db_health.title")),
        notice_html + kv_html + table_html,
        id="server-db-health",
        icon="pulse",
        badge_html=status_pill,
        hint_html=escape(t("console.admin.server.db_health.hint")),
        aria_label=t("console.admin.server.db_health.label"),
    )


def _server_languages_state(conn: Any) -> dict[str, Any]:
    """The server default language and the number of accounts that follow it or have an own list."""
    follow, own = conn.execute("SELECT SUM(preferred_languages IS NULL), SUM(preferred_languages IS NOT NULL) FROM accounts").fetchone()
    return {"languages": languages_mod.server_languages(conn), "follow": int(follow or 0), "own": int(own or 0)}


def _server_languages_card(state: dict[str, Any]) -> str:
    """The card "Server default language" ``#server-languages`` (ACCOUNT_PREFERRED_LANGUAGES_DESIGN.md P1, P3): selected or not, the accounts that follow it, and its editor. ``console_languages.js`` saves it with ``PUT /api/admin/server/languages`` (null: not selected)."""
    selected = bool(state["languages"])
    pill = console_pill(t("console.admin.server.languages.state_selected" if selected else "console.admin.server.languages.state_none"), tone="ok" if selected else "neutral", attrs={"data-server-languages-state": "selected" if selected else "none"})
    counts = f'<p class="hint" data-server-languages-counts>{escape(t("console.admin.server.languages.counts", follow=state["follow"], own=state["own"]))}</p>'
    none_hint = "" if selected else f'<p class="hint">{escape(t("console.admin.server.languages.none_hint"))}</p>'
    form = console_language_list(
        state["languages"] or (languages_mod.ALWAYS_LANGUAGE,),
        list_id="server-languages-list",
        endpoint=ADMIN_SERVER_LANGUAGES_PATH,
        method="PUT",
        field="languages",
        labels=_language_list_labels("console.admin.server.languages"),
        follow=selected,
        reload_on_save=True,
    )
    return console_card(escape(t("console.admin.server.languages.title")), counts + none_hint + form, id="server-languages", icon="globe", badge_html=pill, hint_html=escape(t("console.admin.server.languages.hint")), split=False, aria_label=t("console.admin.server.languages.title"))


def _server_ui_style_state(conn: Any) -> dict[str, Any]:
    """The server default UI style and the number of accounts that follow it or have an own style."""
    follow, own = conn.execute("SELECT SUM(ui_style IS NULL), SUM(ui_style IS NOT NULL) FROM accounts").fetchone()
    return {
        "ui_style": ui_style_prefs.server_ui_style(conn),
        "follow": int(follow or 0),
        "own": int(own or 0),
        "styles": ui_style_prefs.available_ui_styles(),
    }


def _server_ui_style_card(state: dict[str, Any]) -> str:
    """The card "Default UI style" ``#server-ui-style`` on ``/admin/server``. ``console_ui_style.js`` saves it with ``PUT /api/admin/server/ui-style``."""
    active_id = str(state["ui_style"])
    styles: list[dict[str, str]] = list(state["styles"])
    by_id = {item["id"]: item for item in styles}
    active_name = by_id.get(active_id, {}).get("name") or active_id
    active_desc = by_id.get(active_id, {}).get("description") or ""
    pill = console_pill(
        t("console.admin.server.ui_style.state_active", style=active_name),
        tone="ok",
        attrs={"data-ui-style-pill": True},
    )
    counts = f'<p class="hint" data-ui-style-counts>{escape(t("console.admin.server.ui_style.counts", follow=state["follow"], own=state["own"]))}</p>'
    renderer = get_web_ui_renderer()
    options = "".join(
        f'<option value="{escape(item["id"])}" data-name="{escape(item.get("name") or item["id"])}"'
        f' data-desc="{escape(item.get("description") or "")}"'
        f' data-href="{escape(renderer.style_override_href(item["id"]) or "")}"'
        f'{" selected" if item["id"] == active_id else ""}>'
        f'{escape(item.get("name") or item["id"])}</option>'
        for item in styles
    )
    form = (
        f'<form data-ui-style-form data-endpoint="{escape(ADMIN_SERVER_UI_STYLE_PATH)}" novalidate>'
        + console_field(
            t("console.admin.server.ui_style.select_label"),
            f'<select id="server-ui-style-select" name="ui_style" class="pref-select" data-ui-style-select>{options}</select>',
            for_id="server-ui-style-select",
            hint_html=f'<span data-ui-style-desc>{escape(active_desc)}</span>',
        )
        + console_actions(
            f'<button type="submit" class="pref-btn pref-btn-accent" data-ui-style-save>{escape(t("console.admin.server.ui_style.save"))}</button>'
        )
        + console_result(attrs={"data-ui-style-result": True})
        + "</form>"
    )
    return console_card(
        escape(t("console.admin.server.ui_style.title")),
        counts + form,
        id="server-ui-style",
        icon="sun",
        badge_html=pill,
        hint_html=escape(t("console.admin.server.ui_style.hint")),
        aria_label=t("console.admin.server.ui_style.title"),
        attrs={"data-ui-style-mode": "server", "data-ui-style-endpoint": ADMIN_SERVER_UI_STYLE_PATH},
    )


server_ui_style_state = _server_ui_style_state
server_ui_style_card = _server_ui_style_card


def _server_log_retention_state(conn: Any, settings: Any) -> dict[str, Any]:
    """The stored retention of the log files (``None`` when absent or not valid) and whether this process has a log directory."""
    try:
        days = log_retention.read_log_retention_days(conn)
        valid = True
    except log_retention.InvalidLogRetentionDays:
        days, valid = None, False
    return {"days": days, "valid": valid, "log_dir_set": getattr(settings, "log_dir", None) is not None}


def _server_log_retention_card(state: dict[str, Any]) -> str:
    """The card "Log retention" ``#server-log-retention`` (TIME_AND_LOG_UNIFICATION_DESIGN.md Section 3.8 "Retention (TD13)"): a number field, the text "0: no limit", the note that a smaller value removes older files at the next run, and the save button. ``server_log_retention.js`` saves it with ``PUT /api/admin/server/log-retention``."""
    days = state["days"]
    value_attr = "" if days is None else f' value="{int(days)}"'
    notices = ""
    if not state["valid"] or days is None:
        notices += console_notice(escape(t("console.admin.server.log_retention.unset")), tone="danger", attrs={"data-log-retention-unset": True})
    if not state["log_dir_set"]:
        notices += console_notice(t_code("console.admin.server.log_retention.no_log_dir", name="CLAIRE_LOG_DIR"), tone="warn", attrs={"data-log-retention-no-dir": True})
    form = (
        f'<form class="tier-form" data-log-retention-form data-endpoint="{escape(ADMIN_SERVER_LOG_RETENTION_PATH)}" novalidate>'
        + console_field(
            t("console.admin.server.log_retention.field"),
            f'<input type="number" name="log_retention_days" class="pref-input" min="0" step="1" inputmode="numeric"{value_attr} required>',
            hint_html=escape(t("console.admin.server.log_retention.no_limit")),
        )
        + console_notice(escape(t("console.admin.server.log_retention.smaller_note")), tone="warn")
        + console_actions(f'<button type="submit" class="pref-btn pref-btn-accent">{escape(t("console.admin.server.log_retention.save"))}</button>')
        + console_result(attrs={"data-log-retention-result": True})
        + "</form>"
    )
    return console_card(
        escape(t("console.admin.server.log_retention.title")),
        notices + form,
        id="server-log-retention",
        icon="clock",
        hint_html=escape(t("console.admin.server.log_retention.hint")),
        aria_label=t("console.admin.server.log_retention.title"),
    )


def _crawling_settings(request: Request, ctx: AccountsContext) -> Any:
    settings = getattr(request.app.state, "settings", None) or ctx.current_settings()
    if settings is not None:
        return settings
    data_dir = ctx.data_dir if ctx.data_dir is not None else ctx.db_file.parent
    return SimpleNamespace(
        db_file=ctx.db_file,
        db_path=str(ctx.db_file),
        data_dir=data_dir,
        fqdn=getattr(ctx.config, "expected_authority", ""),
    )


def _crawling_sitemap_url(request: Request, ctx: AccountsContext, settings: Any) -> str:
    host_header = request.headers.get("host") or ""
    proto = request.headers.get("x-forwarded-proto") or request.url.scheme or "https"
    authority = host_header or getattr(settings, "fqdn", "") or getattr(ctx.config, "expected_authority", "") or "localhost"
    return f"{proto}://{authority}/sitemap.xml"


def _server_crawling_state(conn: Any, ctx: AccountsContext, settings: Any, *, sitemap_url: str) -> dict[str, Any]:
    try:
        config = public_crawling.read_stored_config(conn)
    except public_crawling.InvalidPublicCrawlingConfig:
        config = None
    valid = config is not None
    theme_mgr = get_kb_manager(settings) if hasattr(settings, "db_file") else kb_manager(ctx)
    has_public_targets = bool(public_sitemap_targets(settings, theme_mgr))
    robots_txt_preview = public_crawling.render_robots_txt(
        config,
        has_public_targets=has_public_targets,
        sitemap_url=sitemap_url,
    )
    return {
        "config": config.to_dict() if config is not None else None,
        "valid": valid,
        "has_public_targets": has_public_targets,
        "robots_txt_preview": robots_txt_preview,
    }


def _server_crawling_card(state: dict[str, Any]) -> str:
    """Render the public crawling and sitemap settings card ``#server-crawling`` using ``console_ui`` builders."""
    raw_config = state["config"]
    valid = bool(state.get("valid")) and raw_config is not None
    config = raw_config if valid else {
        "robots_policy": "disallow_all",
        "block_ai_crawlers": True,
        "sitemap_enabled": False,
        "sitemap_cache_ttl": 900,
        "custom_rules": "",
    }
    has_public_targets = bool(state["has_public_targets"])
    robots_txt_preview = str(state["robots_txt_preview"])

    notices = ""
    if not valid:
        notices += console_notice(
            escape(t("console.admin.server.crawling.unset_notice")),
            tone="danger",
            attrs={"data-crawling-unset": True},
        )
    if not has_public_targets:
        notices += console_notice(
            escape(t("console.admin.server.crawling.no_public_notice")),
            tone="warn",
            attrs={"data-crawling-no-public": True},
        )

    policy_options = "".join(
        f'<option value="{escape(val)}"{" selected" if config["robots_policy"] == val else ""}>{escape(t(f"console.admin.server.crawling.policy_{val}"))}</option>'
        for val in ("public", "disallow_all")
    )
    policy_field = console_field(
        t("console.admin.server.crawling.policy_field"),
        f'<select id="crawling-robots-policy" name="robots_policy" class="pref-select">{policy_options}</select>',
        for_id="crawling-robots-policy",
        hint_html=escape(t("console.admin.server.crawling.policy_hint")),
    )
    block_ai_row = console_toggle_row(
        t("console.admin.server.crawling.block_ai_label"),
        "crawling-block-ai",
        desc_html=escape(t("console.admin.server.crawling.block_ai_desc")),
        checked=bool(config["block_ai_crawlers"]),
        attrs={"name": "block_ai_crawlers"},
    )
    sitemap_enabled_row = console_toggle_row(
        t("console.admin.server.crawling.sitemap_enabled_label"),
        "crawling-sitemap-enabled",
        desc_html=escape(t("console.admin.server.crawling.sitemap_enabled_desc")),
        checked=bool(config["sitemap_enabled"]),
        attrs={"name": "sitemap_enabled"},
    )
    ttl_field = console_field(
        t("console.admin.server.crawling.sitemap_ttl_field"),
        f'<input id="crawling-sitemap-ttl" type="number" name="sitemap_cache_ttl" class="pref-input" min="{public_crawling.MIN_SITEMAP_CACHE_TTL}" max="{public_crawling.MAX_SITEMAP_CACHE_TTL}" step="1" inputmode="numeric" value="{int(config["sitemap_cache_ttl"])}" required>',
        for_id="crawling-sitemap-ttl",
        hint_html=escape(t("console.admin.server.crawling.sitemap_ttl_hint")),
    )
    custom_rules_field = console_field(
        t("console.admin.server.crawling.custom_rules_field"),
        f'<textarea id="crawling-custom-rules" name="custom_rules" class="console-textarea pref-mono" rows="5" maxlength="{public_crawling.MAX_CUSTOM_RULES_CHARS}" spellcheck="false">{escape(config["custom_rules"])}</textarea>',
        for_id="crawling-custom-rules",
        hint_html=escape(t("console.admin.server.crawling.custom_rules_hint")),
    )
    actions_html = console_actions(
        f'<button type="submit" class="pref-btn pref-btn-accent" data-crawling-save>{escape(t("console.admin.server.crawling.save"))}</button>'
        f'<a class="pref-btn" href="/robots.txt" target="_blank" rel="noopener">{escape(t("console.admin.server.crawling.open_robots"))}</a>'
    )
    form_html = (
        f'<form class="console-lab-form" data-crawling-form data-endpoint="{escape(ADMIN_SERVER_CRAWLING_PATH)}" novalidate>'
        + policy_field
        + block_ai_row
        + sitemap_enabled_row
        + ttl_field
        + custom_rules_field
        + actions_html
        + console_result(attrs={"data-crawling-result": True})
        + "</form>"
    )
    preview_html = console_disclosure(
        escape(t("console.admin.server.crawling.preview_title")),
        f'<pre class="pref-code" data-crawling-preview>{escape(robots_txt_preview)}</pre>',
        id="server-crawling-preview",
        open=True,
    )
    return console_card(
        escape(t("console.admin.server.crawling.title")),
        notices + form_html + preview_html,
        id="server-crawling",
        icon="bot",
        hint_html=escape(t("console.admin.server.crawling.hint")),
        aria_label=t("console.admin.server.crawling.title"),
    )


def routes(ctx: AccountsContext) -> list[Route]:
    async def admin_server_page(request: Request) -> Response:
        principal = request_principal(request)
        if not is_admin(principal):
            return not_found()

        settings = getattr(request.app.state, "settings", None) or ctx.config
        crawling_settings = _crawling_settings(request, ctx)
        crawling_sitemap_url = _crawling_sitemap_url(request, ctx, crawling_settings)
        raw_theme = request.query_params.get("kb") if "kb" in request.query_params else None

        def _render() -> Response:
            conn = open_db(ctx)
            try:
                store = accounts_store.AccountStore(conn)
                mode = store.server_mode()
                member_invites_enabled = store.member_invites_enabled()
                report = readiness.check_readiness(conn, settings)
                tier_state = _server_tier_state(conn)
                languages_state = _server_languages_state(conn)
                ui_style_state = _server_ui_style_state(conn)
                log_retention_state = _server_log_retention_state(conn, settings)
                crawling_state = _server_crawling_state(conn, ctx, crawling_settings, sitemap_url=crawling_sitemap_url)
            finally:
                conn.close()

            body_html = _render_server_html(
                mode=mode,
                readiness_report=report,
                network_mode_available=readiness.NETWORK_MODE_AVAILABLE,
                tier_state=tier_state,
                member_invites_enabled=member_invites_enabled,
            )
            # The server default language comes after the server mode: it applies to each account that has no own list.
            mode_end = body_html.index("</section>") + len("</section>")
            db_health = _db_lock_health_snapshot(settings)
            body_html = body_html[:mode_end] + _server_languages_card(languages_state) + _server_ui_style_card(ui_style_state) + _render_db_health_section(db_health) + body_html[mode_end:]
            body_html += _server_log_retention_card(log_retention_state)
            body_html += _server_crawling_card(crawling_state)
            extra_scripts = (
                '<script src="/static/js/server_mode.js" defer></script>\n'
                '<script src="/static/js/server_tier.js" defer></script>\n'
                '<script src="/static/js/console_languages.js" defer></script>\n'
                '<script src="/static/js/console_ui_style.js" defer></script>\n'
                '<script src="/static/js/server_log_retention.js" defer></script>\n'
                '<script src="/static/js/server_crawling.js" defer></script>'
            )
            return _render_console_section(
                ctx,
                spec=ADMIN_SPEC_BY_SLUG["server"],
                principal=principal,
                raw_theme=raw_theme,
                custom_body_html=body_html,
                extra_scripts_html=extra_scripts,
            )

        return await asyncio.to_thread(_render)

    async def admin_server_api(request: Request) -> Response:
        principal = request_principal(request)
        if not is_admin(principal):
            return not_found()

        settings = getattr(request.app.state, "settings", None) or ctx.config

        def _fetch_api_data() -> dict[str, Any]:
            conn = open_db(ctx)
            try:
                store = accounts_store.AccountStore(conn)
                mode = store.server_mode()
                report = readiness.check_readiness(conn, settings)
                return {
                    "mode": mode,
                    "readiness": report.to_dict(),
                    "network_mode_available": readiness.NETWORK_MODE_AVAILABLE,
                    "member_invites_enabled": store.member_invites_enabled(),
                    "ui_style": ui_style_prefs.server_ui_style(conn),
                    "ui_styles": ui_style_prefs.available_ui_styles(),
                    "db_lock_health": _db_lock_health_snapshot(settings),
                }
            finally:
                conn.close()

        data = await asyncio.to_thread(_fetch_api_data)
        return JSONResponse(data)

    async def admin_server_mode_api(request: Request) -> Response:
        principal = request_principal(request)
        if not is_admin(principal):
            return not_found()
        if not same_origin(request):
            return json_error(403, "forbidden")
        denied = require_recent_auth(principal)
        if denied is not None:
            return denied

        body = await read_json_body(request)
        target_mode = body.get("mode")
        if target_mode not in accounts_store.SERVER_MODES:
            return json_error(400, "invalid_mode", detail=f"mode must be one of {sorted(accounts_store.SERVER_MODES)}")

        settings = getattr(request.app.state, "settings", None) or ctx.config

        def _execute_mode_change() -> tuple[int, dict[str, Any]]:
            conn = open_db(ctx)
            try:
                store = accounts_store.AccountStore(conn)
                current_mode = store.server_mode()
                if target_mode == current_mode:
                    return 200, {"mode": target_mode, "changed": False}

                if target_mode == "network":
                    if not readiness.NETWORK_MODE_AVAILABLE:
                        return 400, {
                            "error": "network_mode_not_available",
                            "detail": "Network mode is not available in this release (NETWORK_MODE_AVAILABLE=False)",
                        }
                    report = readiness.check_readiness(conn, settings)
                    if not report.passed:
                        return 400, {
                            "error": "readiness_failed",
                            "detail": "Server readiness checks did not pass",
                            "failures": [item.to_dict() for item in report.items if not item.passed],
                        }

                    store.set_setting("mode", "network", updated_by=principal.account_id)
                    return 200, {"mode": "network", "changed": True}

                # network -> single:
                # The switch ``federation`` is no condition: the server actor and the federation of shared knowledge work in single mode (KNOWLEDGE_FEDERATION_DESIGN.md Section 15 rules 5 and 6). A change to single mode still needs no members.
                # invited/active/suspended 상태의 멤버가 없어야 한다
                rows = conn.execute(
                    "SELECT id, username, status, role FROM accounts WHERE role != 'admin' AND status IN ('invited', 'active', 'suspended')"
                ).fetchall()
                if rows:
                    return 400, {
                        "error": "members_exist",
                        "detail": "Cannot switch to single mode while non-admin members exist",
                        "members": [{"id": r[0], "username": r[1], "status": r[2], "role": r[3]} for r in rows],
                    }

                store.set_setting("mode", "single", updated_by=principal.account_id)
                # The USERNAME of the admin stays public: single mode serves ``/@{username}/`` (KNOWLEDGE_FEDERATION_DESIGN.md Section 15). The old marker ``admin_username_published`` (O15) is withdrawn with rule S9; a stored row stays and has no effect.
                return 200, {"mode": "single", "changed": True}
            finally:
                conn.close()

        status_code, resp_data = await asyncio.to_thread(_execute_mode_change)
        return JSONResponse(resp_data, status_code=status_code)

    async def admin_server_tier_get(request: Request) -> Response:
        principal = request_principal(request)
        if not is_admin(principal):
            return not_found()

        def _fetch() -> dict[str, Any]:
            conn = open_db(ctx)
            try:
                auth_conn = open_auth_db(ctx)
                try:
                    usage = _usage_summary(conn, auth_conn)
                finally:
                    auth_conn.close()
                return {
                    **_server_tier_state(conn),
                    "period": usage_ledger.utc_period(),
                    "day": usage_ledger.utc_day(),
                    "usage": usage,
                }
            finally:
                conn.close()

        data = await asyncio.to_thread(_fetch)
        return JSONResponse(data, headers={"Cache-Control": "no-store"})

    async def admin_server_tier_put(request: Request) -> Response:
        principal = request_principal(request)
        if not is_admin(principal):
            return not_found()
        if not same_origin(request):
            return json_error(403, "forbidden")
        denied = require_recent_auth(principal)
        if denied is not None:
            return denied

        body = await read_json_body(request)
        payload = body.get("tier") if set(body) == {"tier"} else body
        try:
            tier = ServerTier.from_dict(payload)
        except ValueError as exc:
            return json_error(422, "invalid_server_tier", detail=str(exc))

        def _save() -> dict[str, Any]:
            conn = open_db(ctx)
            try:
                auth_conn = open_auth_db(ctx)
                try:
                    server_tier.save_server_tier(conn, tier, updated_by=principal.account_id)
                    auth_db.record_admin_audit(
                        auth_conn,
                        actor_account_id=principal.account_id,
                        action="server_tier.update",
                        detail={"tier": tier.to_dict()},
                    )
                finally:
                    auth_conn.close()
                return {"ok": True, **_server_tier_state(conn)}
            finally:
                conn.close()

        data = await asyncio.to_thread(_save)
        return JSONResponse(data, headers={"Cache-Control": "no-store"})

    async def admin_server_tier_patch(request: Request) -> Response:
        principal = request_principal(request)
        if not is_admin(principal):
            return not_found()
        if not same_origin(request):
            return json_error(403, "forbidden")
        denied = require_recent_auth(principal)
        if denied is not None:
            return denied
        assert principal.account_id is not None
        actor_account_id = int(principal.account_id)

        body = await read_json_body(request)
        payload = body.get("tier") if set(body) == {"tier"} else body
        if not isinstance(payload, dict):
            return json_error(422, "invalid_server_tier", detail="server tier must be an object")

        def _save_patch() -> tuple[int, dict[str, Any]]:
            conn = open_db(ctx)
            try:
                raw = server_tier.read_stored_server_tier(conn)
                if raw is not None:
                    try:
                        base = server_tier.parse_server_tier(raw).to_dict()
                    except ValueError:
                        base = ServerTier().to_dict()
                else:
                    base = ServerTier().to_dict()
                merged = dict(base)
                for key, value in payload.items():
                    if key == "byok_caps" and isinstance(value, dict) and isinstance(base.get("byok_caps"), dict):
                        merged["byok_caps"] = {**base["byok_caps"], **value}
                    else:
                        merged[key] = value
                if str(merged.get("provider", "none")).strip().lower() == "none":
                    merged["model"] = ""
                try:
                    tier = ServerTier.from_dict(merged)
                except ValueError as exc:
                    return 422, {"error": "invalid_server_tier", "detail": str(exc)}
                auth_conn = open_auth_db(ctx)
                try:
                    server_tier.save_server_tier(conn, tier, updated_by=actor_account_id)
                    auth_db.record_admin_audit(
                        auth_conn,
                        actor_account_id=actor_account_id,
                        action="server_tier.update",
                        detail={"tier": tier.to_dict()},
                    )
                finally:
                    auth_conn.close()
                return 200, {"ok": True, **_server_tier_state(conn)}
            finally:
                conn.close()

        status_code, data = await asyncio.to_thread(_save_patch)
        return JSONResponse(data, status_code=status_code, headers={"Cache-Control": "no-store"})

    async def admin_server_invites_api(request: Request) -> Response:
        principal = request_principal(request)
        if not is_admin(principal):
            return not_found()
        if not same_origin(request):
            return json_error(403, "forbidden")
        denied = require_recent_auth(principal)
        if denied is not None:
            return denied

        body = await read_json_body(request)
        unknown = sorted(set(body) - {"member_invites_enabled"})
        if unknown:
            return JSONResponse(
                {"error": "invalid_request", "detail": f"Unsupported fields: {', '.join(unknown)}"},
                status_code=400,
                headers={"Cache-Control": "no-store"},
            )
        enabled = body.get("member_invites_enabled")
        if not isinstance(enabled, bool):
            return JSONResponse(
                {"error": "invalid_member_invites_enabled", "detail": "member_invites_enabled must be a boolean"},
                status_code=400,
                headers={"Cache-Control": "no-store"},
            )

        def _save_invites_policy() -> dict[str, Any]:
            conn = open_db(ctx)
            try:
                store = accounts_store.AccountStore(conn)
                store.set_member_invites_enabled(enabled, updated_by=principal.account_id)
                auth_conn = open_auth_db(ctx)
                try:
                    auth_db.record_admin_audit(
                        auth_conn,
                        actor_account_id=principal.account_id,
                        action="server.invites.update",
                        detail={"member_invites_enabled": enabled},
                    )
                finally:
                    auth_conn.close()
                return {"member_invites_enabled": store.member_invites_enabled()}
            finally:
                conn.close()

        resp_data = await asyncio.to_thread(_save_invites_policy)
        return JSONResponse(resp_data, status_code=200, headers={"Cache-Control": "no-store"})

    async def admin_server_languages_put(request: Request) -> Response:
        principal = request_principal(request)
        if not is_admin(principal):
            return not_found()
        if not same_origin(request):
            return json_error(403, "forbidden")
        body = await read_json_body(request)
        raw = body.get("languages") if isinstance(body, dict) else None
        # null: the server default language is not selected (P1).
        if set(body or {}) != {"languages"} or not (raw is None or (isinstance(raw, list) and all(isinstance(item, str) for item in raw))):
            return json_error(400, "invalid_request", fields=["languages"])
        if raw is not None:
            try:
                languages_mod.normalize_languages(raw)
            except languages_mod.InvalidLanguages:
                return json_error(400, "invalid_languages")

        def _save() -> dict[str, Any]:
            conn = open_db(ctx)
            try:
                saved = languages_mod.set_server_languages(conn, raw, updated_by=principal.account_id)
                auth_conn = open_auth_db(ctx)
                try:
                    auth_db.record_admin_audit(auth_conn, actor_account_id=principal.account_id, action="server.languages.update", detail={"languages": list(saved)})
                finally:
                    auth_conn.close()
                return {"languages": list(saved)}
            finally:
                conn.close()

        return JSONResponse(await asyncio.to_thread(_save), headers={"Cache-Control": "no-store"})

    async def admin_server_ui_style_put(request: Request) -> Response:
        principal = request_principal(request)
        if not is_admin(principal):
            return not_found()
        if not same_origin(request):
            return json_error(403, "forbidden")
        body = await read_json_body(request)
        if not isinstance(body, dict) or set(body) != {"ui_style"}:
            return json_error(400, "invalid_request", fields=["ui_style"])
        raw = body.get("ui_style")
        try:
            normalized = ui_style_prefs.normalize_ui_style_id(raw, allow_none=False)
        except ui_style_prefs.InvalidUIStyle:
            return json_error(400, "invalid_ui_style")
        if normalized is None:
            return json_error(400, "invalid_ui_style")

        def _save() -> dict[str, Any]:
            assert principal.account_id is not None
            conn = open_db(ctx)
            try:
                old = ui_style_prefs.server_ui_style(conn)
                saved = ui_style_prefs.set_server_ui_style(conn, normalized, updated_by=principal.account_id)
                auth_conn = open_auth_db(ctx)
                try:
                    auth_db.record_admin_audit(
                        auth_conn,
                        actor_account_id=principal.account_id,
                        action="server.ui_style.update",
                        detail={"old": old, "new": saved},
                    )
                finally:
                    auth_conn.close()
                return {
                    "ui_style": saved,
                    "styles": ui_style_prefs.available_ui_styles(),
                    "href": get_web_ui_renderer().style_override_href(saved),
                }
            finally:
                conn.close()

        try:
            data = await asyncio.to_thread(_save)
        except ui_style_prefs.InvalidUIStyle:
            return json_error(400, "invalid_ui_style")
        return JSONResponse(data, headers={"Cache-Control": "no-store"})

    async def admin_server_log_retention_put(request: Request) -> Response:
        principal = request_principal(request)
        actor_id = principal.account_id
        if not is_admin(principal) or actor_id is None:
            return not_found()
        if not same_origin(request):
            return json_error(403, "forbidden")
        # A smaller value removes old log files: the change needs a recent sign-in, as the other protective settings of this page.
        denied = require_recent_auth(principal)
        if denied is not None:
            return denied
        body = await read_json_body(request)
        if set(body or {}) != {"log_retention_days"}:
            return json_error(400, "invalid_request", fields=["log_retention_days"])
        try:
            days = log_retention.parse_log_retention_days(body["log_retention_days"])
        except log_retention.InvalidLogRetentionDays:
            return json_error(400, "invalid_log_retention_days")

        def _save() -> dict[str, Any]:
            conn = open_db(ctx)
            try:
                try:
                    old = log_retention.read_log_retention_days(conn)
                except log_retention.InvalidLogRetentionDays:
                    old = None
                saved = log_retention.write_log_retention_days(conn, days, updated_by=actor_id)
                auth_conn = open_auth_db(ctx)
                try:
                    auth_db.record_admin_audit(auth_conn, actor_account_id=actor_id, action="server.log_retention.update", detail={"old": old, "new": saved})
                finally:
                    auth_conn.close()
                return {"log_retention_days": saved}
            finally:
                conn.close()

        return JSONResponse(await asyncio.to_thread(_save), headers={"Cache-Control": "no-store"})

    async def admin_server_crawling_get(request: Request) -> Response:
        principal = request_principal(request)
        if not is_admin(principal):
            return not_found()
        settings = _crawling_settings(request, ctx)
        sitemap_url = _crawling_sitemap_url(request, ctx, settings)

        def _fetch() -> dict[str, Any]:
            conn = open_db(ctx)
            try:
                return _server_crawling_state(conn, ctx, settings, sitemap_url=sitemap_url)
            finally:
                conn.close()

        return JSONResponse(await asyncio.to_thread(_fetch), headers={"Cache-Control": "no-store"})

    async def admin_server_crawling_put(request: Request) -> Response:
        principal = request_principal(request)
        actor_id = principal.account_id
        if not is_admin(principal) or actor_id is None:
            return not_found()
        if not same_origin(request):
            return json_error(403, "forbidden")
        denied = require_recent_auth(principal)
        if denied is not None:
            return denied

        body = await read_json_body(request)
        if not isinstance(body, dict):
            return json_error(400, "invalid_request")
        unknown = sorted(set(body) - _CRAWLING_ALLOWED_KEYS)
        missing = sorted(_CRAWLING_REQUIRED_KEYS - set(body))
        if unknown or missing:
            return json_error(400, "invalid_request")
        try:
            config = public_crawling.parse_public_crawling_config(body)
        except public_crawling.InvalidPublicCrawlingConfig as exc:
            return json_error(400, exc.code, detail=str(exc))

        settings = _crawling_settings(request, ctx)
        sitemap_url = _crawling_sitemap_url(request, ctx, settings)

        def _save() -> dict[str, Any]:
            from .. import server as _server

            conn = open_db(ctx)
            try:
                try:
                    old_cfg = public_crawling.read_stored_config(conn)
                    old_detail = old_cfg.to_dict() if old_cfg is not None else None
                except public_crawling.InvalidPublicCrawlingConfig:
                    old_detail = None
                saved = public_crawling.save_public_crawling_config(conn, config, updated_by=actor_id)
                auth_conn = open_auth_db(ctx)
                try:
                    auth_db.record_admin_audit(
                        auth_conn,
                        actor_account_id=actor_id,
                        action="server.crawling.update",
                        detail={"old": old_detail, "new": saved.to_dict()},
                    )
                finally:
                    auth_conn.close()
                _server._sitemap_cache.clear()
                return _server_crawling_state(conn, ctx, settings, sitemap_url=sitemap_url)
            finally:
                conn.close()

        return JSONResponse(await asyncio.to_thread(_save), headers={"Cache-Control": "no-store"})

    return [
        Route(ADMIN_SERVER_LANGUAGES_PATH, admin_server_languages_put, methods=["PUT"]),
        Route(ADMIN_SERVER_UI_STYLE_PATH, admin_server_ui_style_put, methods=["PUT"]),
        Route(ADMIN_SERVER_LOG_RETENTION_PATH, admin_server_log_retention_put, methods=["PUT"]),
        Route(ADMIN_SERVER_CRAWLING_PATH, admin_server_crawling_get, methods=["GET"]),
        Route(ADMIN_SERVER_CRAWLING_PATH, admin_server_crawling_put, methods=["PUT"]),
        Route(ADMIN_SERVER_TIER_PATH, admin_server_tier_get, methods=["GET"]),
        Route(ADMIN_SERVER_TIER_PATH, admin_server_tier_put, methods=["PUT"]),
        Route(ADMIN_SERVER_TIER_PATH, admin_server_tier_patch, methods=["PATCH"]),
        Route(ADMIN_SERVER_PATH, admin_server_page, methods=["GET"]),
        Route(ADMIN_SERVER_API_PATH, admin_server_api, methods=["GET"]),
        Route(ADMIN_SERVER_MODE_PATH, admin_server_mode_api, methods=["POST"]),
        Route(ADMIN_SERVER_INVITES_PATH, admin_server_invites_api, methods=["POST"]),
    ]
