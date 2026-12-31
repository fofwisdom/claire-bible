"""Plugins of the server: the console section ``/admin/plugins`` and ``/api/admin/plugins`` (docs/implementation/INGESTION.md §2.2).

- ``GET /api/admin/plugins``: the list of the console as JSON.
- ``PUT /api/admin/plugins``: ``{"auto_enable_new": true|false, "agent_adapter_submission_policy": "members"|"admin_only"|"off", "auto_review_submitted_adapters": true|false, "auto_activate_reviewed_adapters": true|false}``.
- ``PUT /api/admin/plugins/{id}``: ``{"enabled": true, "digest": "sha256:…", "replace": [...]}`` or ``{"enabled": false}``. Needs only the administrator session (no step-up authentication).
- ``DELETE /api/admin/plugins/{id}``: removes the record of a ``removed`` plugin.
- ``GET /api/admin/plugin-submissions``: lists agent-submitted ingest adapter plugins (optional ``status`` filter).
- ``GET /api/admin/plugin-submissions/{id}``: returns one submission with extracted file contents, static findings, Gate D review report, and Gate E conformance report.
- ``POST /api/admin/plugin-submissions/{id}/review``: runs Gate D LLM security review and Gate E isolated conformance check.
- ``POST /api/admin/plugin-submissions/{id}/approve``: ``{"digest": "sha256:…"}``. Verifies digest and activates the submitted adapter.
- ``POST /api/admin/plugin-submissions/{id}/reject``: ``{"reason": "…"}``. Marks the submission rejected by an administrator.

All routes are for the administrator; other callers get 404 (``api.security.ROUTE_POLICY``). The checks, the store, and the audit are in ``plugin_host.service`` and ``plugin_host.submissions``.
"""

from __future__ import annotations

import asyncio
import json
import os
import tomllib
from html import escape
from pathlib import Path
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from ...core.config import ROOT
from ...i18n import get_locale, t
from ...plugin_host import STATES
from ...plugin_host import submissions as plugin_submissions
from ...plugin_host.service import (
    SWITCHABLE_ON,
    PluginServiceError,
    delete_record,
    list_plugins,
    set_auto_enable_new,
    snapshot,
    switch_plugin,
    update_submission_policies,
)
from ...store.plugins import SUBMISSION_POLICIES
from ..principal import request_principal
from ..security import read_json_body
from .admin import is_admin
from .common import AccountsContext, json_error, not_found, open_db, same_origin
from .console_syndication_panels import _antigravity_guide_url, _chatgpt_guide_url, _claude_guide_url, _resolve_agent_marketplace_repo
from .console_ui import console_actions, console_card, console_field, console_kv, console_notice, console_pill, console_result, console_tabs, console_toggle_row
from .server import server_ui_style_card, server_ui_style_state

ADMIN_PLUGINS_API_PATH = "/api/admin/plugins"
ADMIN_PLUGIN_API_PATH = "/api/admin/plugins/{id}"
ADMIN_PLUGIN_SUBMISSIONS_API_PATH = "/api/admin/plugin-submissions"
ADMIN_PLUGIN_SUBMISSION_API_PATH = "/api/admin/plugin-submissions/{id}"
ADMIN_PLUGIN_SUBMISSION_REVIEW_API_PATH = "/api/admin/plugin-submissions/{id}/review"
ADMIN_PLUGIN_SUBMISSION_APPROVE_API_PATH = "/api/admin/plugin-submissions/{id}/approve"
ADMIN_PLUGIN_SUBMISSION_REJECT_API_PATH = "/api/admin/plugin-submissions/{id}/reject"
PLUGIN_TYPE_TABS = ("ingest_adapter", "agent_plugin", "ui_style")
_AGENT_PLUGIN_SETUP_URL = "/account/mcp#pref-mcp-client-bundles"
_FALLBACK_AGENT_PLUGINS: tuple[dict[str, Any], ...] = (
    {"id": "claire-antigravity", "target": "antigravity", "name": "Claire Bible", "scopes": ("readonly", "write")},
    {"id": "claire-claude", "target": "claude", "name": "Claire Bible", "scopes": ("readonly", "write")},
    {"id": "claire-codex", "target": "codex", "name": "Claire Bible", "scopes": ("readonly", "write")},
)

_NO_STORE = {"Cache-Control": "no-store"}
_PUT_KEYS = {"enabled", "digest", "replace"}
_SETTINGS_PUT_KEYS = {
    "auto_enable_new",
    "agent_adapter_submission_policy",
    "auto_review_submitted_adapters",
    "auto_activate_reviewed_adapters",
}
_SUBMISSION_MANUAL_APPROVABLE = frozenset({
    plugin_submissions.STATUS_PENDING_REVIEW,
    plugin_submissions.STATUS_REVIEWED_APPROVE,
    plugin_submissions.STATUS_REVIEWED_NEEDS_HUMAN,
    plugin_submissions.STATUS_REVIEW_ERROR,
})
_SUBMISSION_REVIEWABLE = frozenset({
    plugin_submissions.STATUS_PENDING_REVIEW,
    plugin_submissions.STATUS_REVIEW_ERROR,
    plugin_submissions.STATUS_REVIEWED_APPROVE,
    plugin_submissions.STATUS_REVIEWED_NEEDS_HUMAN,
    plugin_submissions.STATUS_REVIEWED_REJECT,
})


def _settings(ctx: AccountsContext) -> Any:
    current = ctx.current_settings()
    if current is not None:
        return current
    from ...core.config import get_settings

    return get_settings()


def _state_class(state: str) -> str:
    if state == "enabled":
        return "badge-enabled"
    if state in ("invalid", "unlocked", "incompatible", "missing_requirement", "changed", "overlap", "failed", "removed"):
        return "badge-disabled"
    return ""


def _version(item: dict[str, Any]) -> str:
    if item.get("revision") is None:
        return "-"
    return f"r{item['revision']} @ {(item.get('core_commit') or '')[:8]}"


def _list_html(values: list[str]) -> str:
    if not values:
        return f'<span class="hint">{escape(t("console.admin.plugins.none"))}</span>'
    return ", ".join(f"<code>{escape(v)}</code>" for v in values)


def _row_html(item: dict[str, Any], reports: dict[str, Any]) -> str:
    plugin_id = item["id"]
    state = item["state"]
    record = item.get("record") or {}
    record_on = bool(record.get("enabled"))
    can_switch = record_on or state in SWITCHABLE_ON
    name = item.get("name") or plugin_id
    reason_id = f"plugin-reason-{plugin_id.replace('.', '-')}"
    provides = item.get("provides") or []
    permissions = item.get("permissions") or {}
    requires = item.get("requires") or {}
    any_host = any("*" in p.get("hosts", []) for p in provides) or "*" in (permissions.get("network") or [])
    badges = []
    if any_host:
        badges.append(f'<span class="badge pref-pill-warn" data-plugin-badge="any-host">{escape(t("console.admin.plugins.badge_any_host"))}</span>')
    if permissions.get("network_modules"):
        badges.append(f'<span class="badge pref-pill-warn" data-plugin-badge="direct-network">{escape(t("console.admin.plugins.badge_direct_network"))}</span>')
    overlap_enabled = [o["id"] for o in item.get("overlap") or [] if o.get("enabled")]
    overlap_html = "".join(
        f'<li>{escape(t("console.admin.plugins.overlap", id=o["id"], hosts=", ".join(o.get("hosts") or [])))}</li>' for o in item.get("overlap") or []
    )
    provides_html = "".join(
        f"<li><code>{escape(p['kind'])}</code> <code>{escape(p['name'])}</code> ({escape(str(p['priority']))}): {_list_html(p.get('hosts') or [])}</li>" for p in provides
    )
    process_lines = []
    for process, report in sorted(reports.items()):
        for entry in report.get("plugins") or []:
            if entry.get("id") == plugin_id:
                restart = plugin_id in (report.get("restart_needed") or [])
                text = f"{process}: {entry.get('state')}" + (f" · {t('console.admin.plugins.restart_needed_short')}" if restart else "")
                process_lines.append(f"<li>{escape(text)}</li>")
    reason = item.get("reason")
    dialog_body = (
        f'<p>{escape(t("console.admin.plugins.dialog.intro"))}</p>'
        f'<dl class="plugin-dialog-facts">'
        f'<dt>{escape(t("console.admin.plugins.network"))}</dt><dd>{_list_html(permissions.get("network") or [])}</dd>'
        f'<dt>{escape(t("console.admin.plugins.network_modules"))}</dt><dd>{_list_html(permissions.get("network_modules") or [])}</dd>'
        f'<dt>{escape(t("console.admin.plugins.executables"))}</dt><dd>{_list_html(permissions.get("executables") or [])}</dd>'
        f'<dt>{escape(t("console.admin.plugins.providers"))}</dt><dd>{_list_html(permissions.get("providers") or [])}</dd>'
        f'<dt>{escape(t("console.admin.plugins.provides"))}</dt><dd><ul>{provides_html}</ul></dd>'
        f'<dt>{escape(t("console.admin.plugins.digest"))}</dt><dd><code>{escape(item.get("digest") or "-")}</code></dd>'
        "</dl>"
        + (f'<p class="plugin-dialog-replace" data-plugin-replace="{escape(json.dumps(overlap_enabled))}">{escape(t("console.admin.plugins.dialog.replace", ids=", ".join(overlap_enabled)))}</p>' if overlap_enabled else "")
    )
    confirm_text = (
        t("console.admin.plugins.dialog.confirm_replace", others=", ".join(overlap_enabled), name=name)
        if overlap_enabled
        else t("console.admin.plugins.dialog.confirm")
    )
    return (
        f'<tr data-plugin-id="{escape(plugin_id)}" data-plugin-state="{escape(state)}">'
        f'<td data-label="{escape(t("console.admin.plugins.col_name"))}"><strong>{escape(name)}</strong><br/><code class="pref-mono">{escape(plugin_id)}</code> {"".join(badges)}</td>'
        f'<td data-label="{escape(t("console.admin.plugins.col_version"))}"><code class="pref-mono" title="{escape(item.get("core_commit") or "")}">{escape(_version(item))}</code></td>'
        f'<td data-label="{escape(t("console.admin.plugins.col_origin"))}">{escape(t("console.admin.plugins.origin." + (item.get("origin") or "none")))}</td>'
        f'<td data-label="{escape(t("console.admin.plugins.col_maturity"))}">{escape(t("console.admin.plugins.maturity." + item["maturity"]) if item.get("maturity") else "-")}</td>'
        f'<td data-label="{escape(t("console.admin.plugins.col_state"))}"><span class="badge {_state_class(state)}" data-plugin-state-badge="{escape(state)}">{escape(t("console.admin.plugins.state." + state))}</span>'
        + (f'<br/><span class="hint" id="{reason_id}">{escape(reason)}</span>' if reason else "")
        + "</td>"
        f'<td data-label="{escape(t("console.admin.plugins.col_switch"))}">'
        f'<input type="checkbox" switch data-plugin-switch="{escape(plugin_id)}" data-plugin-digest="{escape(item.get("digest") or "")}"'
        f' data-plugin-name="{escape(name)}" data-plugin-confirm="{escape(confirm_text)}"'
        f' aria-label="{escape(t("console.admin.plugins.switch_label", name=name))}"'
        + (" checked" if record_on else "")
        + ("" if can_switch else f' disabled aria-describedby="{reason_id}"')
        + "/>"
        f'<template data-plugin-dialog-body="{escape(plugin_id)}">{dialog_body}</template>'
        "</td>"
        "</tr>"
        f'<tr class="plugin-details-row" data-plugin-details="{escape(plugin_id)}"><td colspan="6"><details><summary>{escape(t("console.admin.plugins.details"))}</summary>'
        f'<dl class="plugin-details">'
        f'<dt>{escape(t("console.admin.plugins.description"))}</dt><dd>{escape(item.get("description") or "-")}</dd>'
        f'<dt>{escape(t("console.admin.plugins.provides"))}</dt><dd><ul>{provides_html}</ul></dd>'
        f'<dt>{escape(t("console.admin.plugins.network"))}</dt><dd>{_list_html(permissions.get("network") or [])}</dd>'
        f'<dt>{escape(t("console.admin.plugins.private_network"))}</dt><dd>{escape(t("console.admin.plugins.yes") if permissions.get("private_network") else t("console.admin.plugins.no"))}</dd>'
        f'<dt>{escape(t("console.admin.plugins.network_modules"))}</dt><dd>{_list_html(permissions.get("network_modules") or [])}</dd>'
        f'<dt>{escape(t("console.admin.plugins.executables"))}</dt><dd>{_list_html(permissions.get("executables") or [])}</dd>'
        f'<dt>{escape(t("console.admin.plugins.providers"))}</dt><dd>{_list_html(permissions.get("providers") or [])}</dd>'
        f'<dt>{escape(t("console.admin.plugins.distributions"))}</dt><dd>{_list_html(requires.get("distributions") or [])}</dd>'
        f'<dt>{escape(t("console.admin.plugins.core_commit_full"))}</dt><dd><code>{escape(item.get("core_commit") or "-")}</code></dd>'
        f'<dt>{escape(t("console.admin.plugins.digest"))}</dt><dd><code>{escape(item.get("digest") or "-")}</code></dd>'
        f'<dt>{escape(t("console.admin.plugins.approved_digest"))}</dt><dd><code>{escape(record.get("approved_digest") or "-")}</code></dd>'
        f'<dt>{escape(t("console.admin.plugins.license"))}</dt><dd>{escape(item.get("license") or "-")}</dd>'
        f'<dt>{escape(t("console.admin.plugins.maintainers"))}</dt><dd>{_list_html(item.get("maintainers") or [])}</dd>'
        + (f'<dt>{escape(t("console.admin.plugins.overlap_title"))}</dt><dd><ul>{overlap_html}</ul></dd>' if overlap_html else "")
        + f'<dt>{escape(t("console.admin.plugins.reports"))}</dt><dd><ul>{"".join(process_lines) or escape(t("console.admin.plugins.none"))}</ul></dd>'
        "</dl></details></td></tr>"
    )


def _agent_guide_url(repo: str, target: str) -> str:
    if target == "antigravity":
        return _antigravity_guide_url(repo)
    if target == "claude":
        return _claude_guide_url(repo)
    if target == "codex":
        return _chatgpt_guide_url(repo)
    return f"https://github.com/{repo}"


def _agent_target_label(target: str) -> str:
    if target in ("antigravity", "claude", "codex"):
        return t(f"console.admin.plugins.agent.target.{target}")
    return target


def _agent_desc_fallback(target: str) -> str:
    if target in ("antigravity", "claude", "codex"):
        return t(f"console.admin.plugins.agent.desc.{target}")
    return ""


def _read_toml_file(path: Path) -> dict[str, Any] | None:
    try:
        with path.open("rb") as fh:
            data = tomllib.load(fh)
        return data if isinstance(data, dict) else None
    except (OSError, tomllib.TOMLDecodeError):
        return None


def _agent_plugins_catalog(ctx: AccountsContext) -> dict[str, Any]:
    """Build the catalog of ``agent_plugin`` plugins from ``agent_plugins/`` or a built-in fallback when absent (for example in Docker containers)."""
    repo = _resolve_agent_marketplace_repo(ctx, _settings(ctx))
    base_dir = Path(ROOT) / "agent_plugins"
    marketplace = _read_toml_file(base_dir / "marketplace.toml")
    version = str((marketplace or {}).get("version") or "").strip()

    items: list[dict[str, Any]] = []
    clients_dir = base_dir / "clients"
    if clients_dir.is_dir():
        for client_dir in sorted(clients_dir.iterdir()):
            manifest = _read_toml_file(client_dir / "client.toml")
            if manifest is None:
                continue
            target = str(manifest.get("target") or client_dir.name).strip()
            plugin_id = str(manifest.get("id") or f"claire-{target}").strip()
            name = str(manifest.get("display_name") or manifest.get("name") or plugin_id).strip()
            item_version = str(manifest.get("version") or version).strip()
            raw_scopes = manifest.get("required_scopes")
            scopes = [str(s) for s in raw_scopes] if isinstance(raw_scopes, list) else ["readonly", "write"]
            description = str(manifest.get("description") or "").strip() or _agent_desc_fallback(target)
            items.append(
                {
                    "id": plugin_id,
                    "target": target,
                    "name": name,
                    "version": item_version,
                    "scopes": scopes,
                    "description": description,
                    "guide_url": _agent_guide_url(repo, target),
                    "setup_url": _AGENT_PLUGIN_SETUP_URL,
                }
            )
    if not items:
        for entry in _FALLBACK_AGENT_PLUGINS:
            target = str(entry["target"])
            items.append(
                {
                    "id": str(entry["id"]),
                    "target": target,
                    "name": str(entry["name"]),
                    "version": version,
                    "scopes": list(entry["scopes"]),
                    "description": _agent_desc_fallback(target),
                    "guide_url": _agent_guide_url(repo, target),
                    "setup_url": _AGENT_PLUGIN_SETUP_URL,
                }
            )
    return {
        "repo": repo,
        "version": version,
        "repo_url": f"https://github.com/{repo}",
        "releases_url": f"https://github.com/{repo}/releases",
        "items": items,
    }


def _ui_style_plugins_state(ctx: AccountsContext) -> dict[str, Any]:
    conn = open_db(ctx)
    try:
        return server_ui_style_state(conn)
    finally:
        conn.close()


def _agent_plugins_tab_html(catalog: dict[str, Any]) -> str:
    kv_rows: list[tuple[str, str] | dict[str, Any]] = [
        {"label": t("console.admin.plugins.agent.marketplace_repo"), "value_html": f'<code class="pref-mono">{escape(catalog["repo"])}</code>'},
    ]
    if catalog.get("version"):
        kv_rows.append({"label": t("console.admin.plugins.agent.marketplace_version"), "value_html": f'<code class="pref-mono">v{escape(catalog["version"])}</code>'})
    marketplace_card = console_card(
        escape(t("console.admin.plugins.agent.marketplace_title")),
        console_kv(kv_rows)
        + console_actions(
            f'<a class="pref-btn pref-btn-accent" href="{escape(_AGENT_PLUGIN_SETUP_URL)}">{escape(t("console.admin.plugins.agent.open_mcp_setup"))}</a>'
            f'<a class="pref-btn" href="{escape(catalog["repo_url"])}" target="_blank" rel="noopener noreferrer">{escape(t("console.admin.plugins.agent.open_repo"))}</a>'
            f'<a class="pref-btn" href="{escape(catalog["releases_url"])}" target="_blank" rel="noopener noreferrer">{escape(t("console.admin.plugins.agent.open_releases"))}</a>'
        ),
        id="admin-plugins-agent-marketplace",
        icon="bolt",
        hint_html=escape(t("console.admin.plugins.agent.marketplace_desc")),
        aria_label=t("console.admin.plugins.agent.marketplace_title"),
    )
    rows_html = []
    for item in catalog["items"]:
        scopes_html = _list_html(list(item.get("scopes") or []))
        version_text = f"v{item['version']}" if item.get("version") else "-"
        desc = str(item.get("description") or "").strip()
        desc_html = f'<div class="hint">{escape(desc)}</div>' if desc else ""
        rows_html.append(
            f'<tr data-agent-plugin-id="{escape(item["id"])}">'
            f'<td data-label="{escape(t("console.admin.plugins.agent.col_plugin"))}"><strong>{escape(item["name"])}</strong><br/><code class="pref-mono">{escape(item["id"])}</code>{desc_html}</td>'
            f'<td data-label="{escape(t("console.admin.plugins.agent.col_target"))}">{escape(_agent_target_label(item["target"]))}</td>'
            f'<td data-label="{escape(t("console.admin.plugins.agent.col_version"))}"><code class="pref-mono">{escape(version_text)}</code></td>'
            f'<td data-label="{escape(t("console.admin.plugins.agent.col_scopes"))}">{scopes_html}</td>'
            f'<td data-label="{escape(t("console.admin.plugins.agent.col_actions"))}">'
            f'<div class="console-actions">'
            f'<a class="pref-btn" href="{escape(item["guide_url"])}" target="_blank" rel="noopener noreferrer">{escape(t("console.admin.plugins.agent.guide"))}</a>'
            f'<a class="pref-btn pref-btn-accent" href="{escape(item["setup_url"])}">{escape(t("console.admin.plugins.agent.setup"))}</a>'
            f"</div></td>"
            "</tr>"
        )
    table_html = (
        '<div class="pref-table-wrap">'
        '<table class="pref-table claire-table" id="admin-plugins-agent-table">'
        f'<thead><tr><th scope="col">{escape(t("console.admin.plugins.agent.col_plugin"))}</th>'
        f'<th scope="col">{escape(t("console.admin.plugins.agent.col_target"))}</th>'
        f'<th scope="col">{escape(t("console.admin.plugins.agent.col_version"))}</th>'
        f'<th scope="col">{escape(t("console.admin.plugins.agent.col_scopes"))}</th>'
        f'<th scope="col">{escape(t("console.admin.plugins.agent.col_actions"))}</th></tr></thead>'
        f'<tbody>{"".join(rows_html)}</tbody>'
        "</table></div>"
    )
    list_card = console_card(
        escape(t("console.admin.plugins.agent.table_title")),
        table_html,
        id="admin-plugins-agent-card",
        icon="puzzle",
        aria_label=t("console.admin.plugins.agent.table_title"),
    )
    return marketplace_card + list_card


def _ui_styles_tab_html(ui_state: dict[str, Any]) -> str:
    active_id = str(ui_state["ui_style"])
    active_label = t("console.admin.plugins.ui_styles.state_active")
    installed_label = t("console.admin.plugins.ui_styles.state_installed")
    rows_html = []
    for item in ui_state["styles"]:
        style_id = str(item["id"])
        is_active = style_id == active_id
        pill = console_pill(
            active_label if is_active else installed_label,
            tone="ok" if is_active else "neutral",
            attrs={"data-ui-style-row-state": True},
        )
        rows_html.append(
            f'<tr data-ui-style-row="{escape(style_id)}">'
            f'<td data-label="{escape(t("console.admin.plugins.ui_styles.col_style"))}"><strong>{escape(item.get("name") or style_id)}</strong><br/><code class="pref-mono">{escape(style_id)}</code></td>'
            f'<td data-label="{escape(t("console.admin.plugins.ui_styles.col_version"))}"><code class="pref-mono">{escape(item.get("version") or "-")}</code></td>'
            f'<td data-label="{escape(t("console.admin.plugins.ui_styles.col_author"))}">{escape(item.get("author") or "-")}</td>'
            f'<td data-label="{escape(t("console.admin.plugins.ui_styles.col_description"))}">{escape(item.get("description") or "-")}</td>'
            f'<td data-label="{escape(t("console.admin.plugins.ui_styles.col_state"))}">{pill}</td>'
            "</tr>"
        )
    table_html = (
        '<div class="pref-table-wrap">'
        '<table class="pref-table claire-table" id="admin-plugins-ui-styles-table"'
        f' data-ui-style-table data-label-active="{escape(active_label)}" data-label-installed="{escape(installed_label)}">'
        f'<thead><tr><th scope="col">{escape(t("console.admin.plugins.ui_styles.col_style"))}</th>'
        f'<th scope="col">{escape(t("console.admin.plugins.ui_styles.col_version"))}</th>'
        f'<th scope="col">{escape(t("console.admin.plugins.ui_styles.col_author"))}</th>'
        f'<th scope="col">{escape(t("console.admin.plugins.ui_styles.col_description"))}</th>'
        f'<th scope="col">{escape(t("console.admin.plugins.ui_styles.col_state"))}</th></tr></thead>'
        f'<tbody>{"".join(rows_html)}</tbody>'
        "</table></div>"
    )
    list_card = console_card(
        escape(t("console.admin.plugins.ui_styles.table_title")),
        table_html,
        id="admin-plugins-ui-styles-card",
        icon="sun",
        hint_html=escape(t("console.admin.plugins.ui_styles.hint", path="src/bible/static/css/styles/")),
        actions_html=(
            f'<div class="console-actions">'
            f'<a class="pref-btn" href="/admin/server#server-ui-style">{escape(t("console.admin.plugins.ui_styles.open_server"))}</a>'
            f'<a class="pref-btn" href="/account/profile#settings-ui-style">{escape(t("console.admin.plugins.ui_styles.open_profile"))}</a>'
            f"</div>"
        ),
        aria_label=t("console.admin.plugins.ui_styles.table_title"),
    )
    return server_ui_style_card(ui_state) + list_card


def _submission_status_tone(status: str) -> str:
    if status in (plugin_submissions.STATUS_APPROVED_ACTIVE, plugin_submissions.STATUS_REVIEWED_APPROVE):
        return "ok"
    if status in (
        plugin_submissions.STATUS_REVIEWED_NEEDS_HUMAN,
        plugin_submissions.STATUS_REVIEW_ERROR,
        plugin_submissions.STATUS_PENDING_REVIEW,
        plugin_submissions.STATUS_REVIEWING,
    ):
        return "warn"
    if status in (
        plugin_submissions.STATUS_REJECTED_STATIC,
        plugin_submissions.STATUS_REVIEWED_REJECT,
        plugin_submissions.STATUS_REJECTED_ADMIN,
        plugin_submissions.STATUS_REVOKED,
    ):
        return "danger"
    return "neutral"


def _submission_verdict_tone(verdict: str | None) -> str:
    if verdict == "approve":
        return "ok"
    if verdict == "needs_human":
        return "warn"
    if verdict == "reject":
        return "danger"
    return "neutral"


def _submission_row_html(item: dict[str, Any]) -> str:
    submission_id = str(item["submission_id"])
    plugin_id = str(item["plugin_id"])
    revision = item.get("revision")
    rev_text = f"r{revision}" if revision is not None else "-"
    failed_host = str(item.get("failed_host") or "-")
    status = str(item.get("status") or "")
    digest = str(item.get("digest") or "")
    static_findings = item.get("static_findings") or []
    verdict = item.get("review_verdict")
    risk_level = item.get("review_risk_level")

    status_pill = console_pill(
        t(f"console.admin.plugins.submissions.status.{status}"),
        tone=_submission_status_tone(status),
        attrs={"data-submission-status": status},
    )
    if verdict:
        verdict_label = t(f"console.admin.plugins.submissions.verdict.{verdict}")
        if risk_level:
            verdict_label = f"{verdict_label} · {t(f'console.admin.plugins.submissions.risk.{risk_level}')}"
        review_html = console_pill(
            verdict_label,
            tone=_submission_verdict_tone(verdict),
            attrs={"data-submission-verdict": verdict, "data-submission-risk": str(risk_level or "")},
        )
    else:
        review_html = '<span class="hint">-</span>'

    can_review = (status in _SUBMISSION_REVIEWABLE) and (len(static_findings) == 0)
    can_approve = (status in _SUBMISSION_MANUAL_APPROVABLE) and bool(digest)
    can_reject = status not in (plugin_submissions.STATUS_APPROVED_ACTIVE, plugin_submissions.STATUS_REVOKED)

    actions_html = (
        '<div class="console-actions">'
        f'<button type="button" class="pref-btn" data-submission-action="inspect" data-submission-id="{escape(submission_id)}">{escape(t("console.admin.plugins.submissions.action.inspect"))}</button>'
        f'<button type="button" class="pref-btn" data-submission-action="review" data-submission-id="{escape(submission_id)}"{"" if can_review else " disabled"}>{escape(t("console.admin.plugins.submissions.action.review"))}</button>'
        f'<button type="button" class="pref-btn pref-btn-accent" data-submission-action="approve" data-submission-id="{escape(submission_id)}" data-submission-digest="{escape(digest)}"{"" if can_approve else " disabled"}>{escape(t("console.admin.plugins.submissions.action.approve"))}</button>'
        f'<button type="button" class="pref-btn pref-btn-danger" data-submission-action="reject" data-submission-id="{escape(submission_id)}"{"" if can_reject else " disabled"}>{escape(t("console.admin.plugins.submissions.action.reject"))}</button>'
        "</div>"
    )
    return (
        f'<tr data-submission-row="{escape(submission_id)}" data-submission-state="{escape(status)}" data-plugin-id="{escape(plugin_id)}">'
        f'<td data-label="{escape(t("console.admin.plugins.submissions.col_submission"))}"><code class="pref-mono">{escape(submission_id)}</code><br/><strong>{escape(plugin_id)}</strong> <code class="pref-mono">{escape(rev_text)}</code></td>'
        f'<td data-label="{escape(t("console.admin.plugins.submissions.col_host"))}"><code class="pref-mono">{escape(failed_host)}</code></td>'
        f'<td data-label="{escape(t("console.admin.plugins.submissions.col_status"))}">{status_pill}</td>'
        f'<td data-label="{escape(t("console.admin.plugins.submissions.col_review"))}">{review_html}</td>'
        f'<td data-label="{escape(t("console.admin.plugins.submissions.col_actions"))}">{actions_html}</td>'
        "</tr>"
    )


def _submissions_queue_card_html(submissions: list[dict[str, Any]]) -> str:
    rows_html = "".join(_submission_row_html(item) for item in submissions)
    if not rows_html:
        rows_html = f'<tr data-submissions-empty><td colspan="5" class="hint">{escape(t("console.admin.plugins.submissions.empty"))}</td></tr>'
    table_html = (
        '<div class="pref-table-wrap">'
        '<table class="pref-table claire-table" id="admin-plugin-submissions-table">'
        f'<caption>{escape(t("console.admin.plugins.submissions.caption"))}</caption>'
        f'<thead><tr><th scope="col">{escape(t("console.admin.plugins.submissions.col_submission"))}</th>'
        f'<th scope="col">{escape(t("console.admin.plugins.submissions.col_host"))}</th>'
        f'<th scope="col">{escape(t("console.admin.plugins.submissions.col_status"))}</th>'
        f'<th scope="col">{escape(t("console.admin.plugins.submissions.col_review"))}</th>'
        f'<th scope="col">{escape(t("console.admin.plugins.submissions.col_actions"))}</th></tr></thead>'
        f"<tbody>{rows_html}</tbody>"
        "</table></div>"
    )
    msg_attrs = {
        "data-msg-review-done": t("console.admin.plugins.submissions.msg.review_done"),
        "data-msg-approved": t("console.admin.plugins.submissions.msg.approved"),
        "data-msg-rejected": t("console.admin.plugins.submissions.msg.rejected"),
        "data-msg-failed": t("console.admin.plugins.submissions.msg.failed"),
        "data-msg-network": t("console.admin.plugins.submissions.msg.network"),
        "data-label-metadata": t("console.admin.plugins.submissions.dialog.metadata"),
        "data-label-summary": t("console.admin.plugins.submissions.dialog.summary"),
        "data-label-failed-url": t("console.admin.plugins.submissions.dialog.failed_url"),
        "data-label-digest": t("console.admin.plugins.submissions.dialog.digest"),
        "data-label-static": t("console.admin.plugins.submissions.dialog.static_findings"),
        "data-label-review": t("console.admin.plugins.submissions.dialog.review_report"),
        "data-label-conformance": t("console.admin.plugins.submissions.dialog.conformance_report"),
        "data-label-files": t("console.admin.plugins.submissions.dialog.files"),
        "data-label-none": t("console.admin.plugins.submissions.dialog.none"),
    }
    return console_card(
        escape(t("console.admin.plugins.submissions.title")),
        table_html + console_result(id="admin-plugin-submissions-result"),
        id="admin-plugin-submissions-card",
        icon="shield",
        hint_html=escape(t("console.admin.plugins.submissions.hint")),
        aria_label=t("console.admin.plugins.submissions.title"),
        attrs=msg_attrs,
    )


def admin_plugins_body(ctx: AccountsContext) -> tuple[str, dict[str, Any]]:
    """The body of ``/admin/plugins``: plugin-type tabs (``ingest_adapter``, ``agent_plugin``, ``ui_style``) and the confirmation dialogs."""
    s = _settings(ctx)
    data = list_plugins(s, locale=get_locale())
    submissions = plugin_submissions.list_submissions(limit=100, settings=s)
    agent_catalog = _agent_plugins_catalog(ctx)
    ui_state = _ui_style_plugins_state(ctx)
    reports = data.get("process_reports") or {}
    notices: list[str] = []
    if not data.get("initialized"):
        notices.append(t("console.admin.plugins.store_not_started"))
    for folder in data.get("unknown_folders") or []:
        notices.append(t("console.admin.plugins.unknown_folder", path=folder))
    restart = sorted({process for process, report in reports.items() if report.get("restart_needed")})
    if restart:
        notices.append(t("console.admin.plugins.restart_needed", processes=", ".join(restart)))
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        notices.append(t("console.admin.plugins.root_warning"))
    rows = "".join(_row_html(item, reports) for item in data["plugins"])
    if not rows:
        rows = f'<tr><td colspan="6" class="hint">{escape(t("console.admin.plugins.empty"))}</td></tr>'
    messages = {
        "failed": t("console.admin.plugins.msg.failed"),
        "plugin_changed": t("console.admin.plugins.msg.plugin_changed"),
        "plugin_overlap": t("console.admin.plugins.msg.plugin_overlap"),
        "plugin_not_loadable": t("console.admin.plugins.msg.plugin_not_loadable"),
        "network": t("console.admin.plugins.msg.network"),
    }
    msg_attrs = {f"data-msg-{k.replace('_', '-')}": v for k, v in messages.items()}
    notices_html = "".join(console_notice(escape(n), tone="warn", attrs={"data-plugin-notice": True}) for n in notices)
    folders_card = console_card(
        escape(t("console.admin.plugins.folder_title")),
        f'<p>{escape(t("console.admin.plugins.folder_text", container=data["plugin_folder"], host="CB_PLUGINS_DIR"))}</p>'
        f'<p class="hint">{escape(t("console.admin.plugins.project_text", path=data["project_plugin_folder"]))}</p>'
        f'<p class="hint">{escape(t("console.admin.plugins.core_commit", commit=data.get("core_commit") or "-"))}</p>'
        + notices_html,
        id="admin-plugins-folders",
        icon="folder",
        aria_label=t("console.admin.plugins.folder_title"),
    )
    initialized = bool(data.get("initialized"))
    current_sub_policy = str(data.get("agent_adapter_submission_policy") or "members")
    sub_policy_options = "".join(
        f'<option value="{escape(opt)}"{" selected" if opt == current_sub_policy else ""}>{escape(t(f"console.admin.plugins.submission_policy.{opt}"))}</option>'
        for opt in SUBMISSION_POLICIES
    )
    sub_policy_select = (
        f'<select class="pref-input" id="admin-plugins-submission-policy" data-plugin-submission-policy'
        f' aria-label="{escape(t("console.admin.plugins.submission_policy_label"))}"{"" if initialized else " disabled"}>'
        f"{sub_policy_options}</select>"
    )
    policy_card = console_card(
        escape(t("console.admin.plugins.policy_title")),
        console_toggle_row(
            t("console.admin.plugins.auto_enable_label"),
            "admin-plugins-auto-enable",
            desc_html=escape(t("console.admin.plugins.auto_enable_desc")),
            checked=bool(data.get("auto_enable_new")),
            disabled=not initialized,
            attrs={"data-plugin-auto-enable": True, "aria-label": t("console.admin.plugins.auto_enable_label")},
        )
        + console_field(
            t("console.admin.plugins.submission_policy_label"),
            sub_policy_select,
            for_id="admin-plugins-submission-policy",
            hint_html=escape(t("console.admin.plugins.submission_policy_desc")),
        )
        + console_toggle_row(
            t("console.admin.plugins.auto_review_label"),
            "admin-plugins-auto-review",
            desc_html=escape(t("console.admin.plugins.auto_review_desc")),
            checked=bool(data.get("auto_review_submitted_adapters")),
            disabled=not initialized,
            attrs={"data-plugin-auto-review": True, "aria-label": t("console.admin.plugins.auto_review_label")},
        )
        + console_toggle_row(
            t("console.admin.plugins.auto_activate_label"),
            "admin-plugins-auto-activate",
            desc_html=escape(t("console.admin.plugins.auto_activate_desc")),
            checked=bool(data.get("auto_activate_reviewed_adapters")),
            disabled=not initialized,
            attrs={"data-plugin-auto-activate": True, "aria-label": t("console.admin.plugins.auto_activate_label")},
        )
        + console_result(id="admin-plugins-policy-result"),
        id="admin-plugins-policy",
        icon="bolt",
        aria_label=t("console.admin.plugins.policy_title"),
        attrs={
            "data-msg-saved-on": t("console.admin.plugins.auto_enable_saved_on"),
            "data-msg-saved-off": t("console.admin.plugins.auto_enable_saved_off"),
            "data-msg-policy-saved": t("console.admin.plugins.policy_saved"),
            "data-msg-failed": t("console.admin.plugins.msg.failed"),
            "data-msg-network": t("console.admin.plugins.msg.network"),
        },
    )
    submissions_card = _submissions_queue_card_html(submissions)
    plugins_table = (
        '<div class="pref-table-wrap">'
        '<table class="pref-table claire-table" id="admin-plugins-table">'
        f'<caption>{escape(t("console.admin.plugins.caption"))}</caption>'
        f'<thead><tr><th scope="col">{escape(t("console.admin.plugins.col_name"))}</th><th scope="col">{escape(t("console.admin.plugins.col_version"))}</th>'
        f'<th scope="col">{escape(t("console.admin.plugins.col_origin"))}</th><th scope="col">{escape(t("console.admin.plugins.col_maturity"))}</th>'
        f'<th scope="col">{escape(t("console.admin.plugins.col_state"))}</th><th scope="col">{escape(t("console.admin.plugins.col_switch"))}</th></tr></thead>'
        f"<tbody>{rows}</tbody>"
        "</table></div>"
    )
    plugins_card = console_card(
        escape(t("console.admin.plugins.label")),
        plugins_table + console_result(id="admin-plugins-result"),
        id="admin-plugins-card",
        icon="puzzle",
        aria_label=t("console.admin.plugins.label"),
        attrs=msg_attrs,
    )
    tabs_html = console_tabs(
        [
            {"id": "ingest_adapter", "label": t("console.admin.plugins.tab.ingest_adapter"), "icon": "puzzle", "html": folders_card + policy_card + submissions_card + plugins_card},
            {"id": "agent_plugin", "label": t("console.admin.plugins.tab.agent_plugin"), "icon": "bolt", "html": _agent_plugins_tab_html(agent_catalog)},
            {"id": "ui_style", "label": t("console.admin.plugins.tab.ui_style"), "icon": "sun", "html": _ui_styles_tab_html(ui_state)},
        ],
        id="admin-plugins-tabs",
        aria_label=t("console.admin.plugins.tabs_label"),
    )
    dialog_actions = console_actions(
        f'<button type="submit" value="cancel" class="pref-btn" autofocus>{escape(t("console.admin.plugins.dialog.cancel"))}</button>'
        '<button type="submit" value="confirm" class="pref-btn pref-btn-accent" id="admin-plugin-dialog-confirm"></button>',
        extra_class="console-actions-end",
    )
    dialog_html = (
        f'<dialog id="admin-plugin-dialog" aria-labelledby="admin-plugin-dialog-title" data-title-template="{escape(t("console.admin.plugins.dialog.title", name="{name}"))}" style="max-width:40rem;border:1px solid var(--border);border-radius:0.75rem;padding:1rem;background:var(--bg);color:var(--fg)">'
        '<form method="dialog" style="display:flex;flex-direction:column;gap:10px">'
        '<h2 id="admin-plugin-dialog-title" style="margin:0;font-size:15px"></h2>'
        '<div id="admin-plugin-dialog-body"></div>'
        f"{dialog_actions}"
        "</form></dialog>"
    )
    sub_dialog_actions = console_actions(
        f'<button type="submit" value="close" class="pref-btn" autofocus>{escape(t("console.admin.plugins.submissions.dialog.close"))}</button>',
        extra_class="console-actions-end",
    )
    sub_dialog_html = (
        f'<dialog id="admin-plugin-submission-dialog" aria-labelledby="admin-plugin-submission-dialog-title" data-title-template="{escape(t("console.admin.plugins.submissions.dialog.title", id="{id}"))}" style="max-width:56rem;width:min(56rem,94vw);max-height:85vh;border:1px solid var(--border);border-radius:0.75rem;padding:1rem;background:var(--bg);color:var(--fg)">'
        '<form method="dialog" style="display:flex;flex-direction:column;gap:10px">'
        '<h2 id="admin-plugin-submission-dialog-title" style="margin:0;font-size:15px"></h2>'
        '<div id="admin-plugin-submission-dialog-body" style="overflow:auto;max-height:65vh;display:flex;flex-direction:column;gap:12px"></div>'
        f"{sub_dialog_actions}"
        "</form></dialog>"
    )
    reject_dialog_actions = console_actions(
        f'<button type="submit" value="cancel" class="pref-btn" autofocus>{escape(t("console.admin.plugins.submissions.reject_dialog.cancel"))}</button>'
        f'<button type="submit" value="confirm" class="pref-btn pref-btn-danger" id="admin-plugin-submission-reject-confirm">{escape(t("console.admin.plugins.submissions.reject_dialog.confirm"))}</button>',
        extra_class="console-actions-end",
    )
    reject_dialog_html = (
        f'<dialog id="admin-plugin-submission-reject-dialog" aria-labelledby="admin-plugin-submission-reject-title" data-title-template="{escape(t("console.admin.plugins.submissions.reject_dialog.title", id="{id}"))}" style="max-width:36rem;width:min(36rem,94vw);border:1px solid var(--border);border-radius:0.75rem;padding:1rem;background:var(--bg);color:var(--fg)">'
        '<form method="dialog" style="display:flex;flex-direction:column;gap:10px">'
        '<h2 id="admin-plugin-submission-reject-title" style="margin:0;font-size:15px"></h2>'
        + console_field(
            t("console.admin.plugins.submissions.reject_dialog.reason_label"),
            '<textarea class="pref-input" id="admin-plugin-submission-reject-reason" rows="3"></textarea>',
            for_id="admin-plugin-submission-reject-reason",
        )
        + f"{reject_dialog_actions}"
        "</form></dialog>"
    )
    return tabs_html + dialog_html + sub_dialog_html + reject_dialog_html, {"title_template": t("console.admin.plugins.dialog.title", name="{name}")}


def _validate_settings_put(body: Any) -> dict[str, Any]:
    if not isinstance(body, dict) or not body or set(body) - _SETTINGS_PUT_KEYS:
        raise ValueError("body must contain one or more of {auto_enable_new, agent_adapter_submission_policy, auto_review_submitted_adapters, auto_activate_reviewed_adapters}")
    parsed: dict[str, Any] = {}
    if "auto_enable_new" in body:
        val = body["auto_enable_new"]
        if not isinstance(val, bool):
            raise ValueError("auto_enable_new must be true or false")
        parsed["auto_enable_new"] = val
    if "agent_adapter_submission_policy" in body:
        val = body["agent_adapter_submission_policy"]
        if not isinstance(val, str) or val not in SUBMISSION_POLICIES:
            raise ValueError(f"agent_adapter_submission_policy must be one of {list(SUBMISSION_POLICIES)}")
        parsed["agent_adapter_submission_policy"] = val
    for key in ("auto_review_submitted_adapters", "auto_activate_reviewed_adapters"):
        if key in body:
            val = body[key]
            if not isinstance(val, bool):
                raise ValueError(f"{key} must be true or false")
            parsed[key] = val
    return parsed


def _validate_put(body: Any) -> tuple[bool, str | None, list[str]]:
    if not isinstance(body, dict) or set(body) - _PUT_KEYS or "enabled" not in body:
        raise ValueError("body must be {enabled, digest?, replace?}")
    enabled = body["enabled"]
    if not isinstance(enabled, bool):
        raise ValueError("enabled must be true or false")
    digest = body.get("digest")
    if digest is not None and not isinstance(digest, str):
        raise ValueError("digest must be a text")
    replace = body.get("replace", [])
    if not isinstance(replace, list) or not all(isinstance(x, str) for x in replace):
        raise ValueError("replace must be a list of plugin ids")
    return enabled, digest, replace


def routes(ctx: AccountsContext) -> list[Route]:
    async def plugins_get(request: Request) -> Response:
        if not is_admin(request_principal(request)):
            return not_found()
        data = await asyncio.to_thread(list_plugins, _settings(ctx), locale=get_locale())
        agent_plugins = await asyncio.to_thread(_agent_plugins_catalog, ctx)
        ui_state = await asyncio.to_thread(_ui_style_plugins_state, ctx)
        payload = {
            **data,
            "plugin_types": list(PLUGIN_TYPE_TABS),
            "agent_plugins": agent_plugins,
            "ui_styles": {
                "server_default": ui_state["ui_style"],
                "follow": ui_state["follow"],
                "own": ui_state["own"],
                "items": ui_state["styles"],
            },
        }
        return JSONResponse(payload, headers=_NO_STORE)

    async def plugins_settings_put(request: Request) -> Response:
        principal = request_principal(request)
        if not is_admin(principal):
            return not_found()
        if not same_origin(request):
            return json_error(403, "forbidden")
        body = await read_json_body(request)
        try:
            parsed = _validate_settings_put(body)
        except ValueError as exc:
            return json_error(400, "invalid_request", detail=str(exc))
        s = _settings(ctx)
        has_auto_enable = "auto_enable_new" in parsed
        has_submission_policy = any(
            k in parsed
            for k in (
                "agent_adapter_submission_policy",
                "auto_review_submitted_adapters",
                "auto_activate_reviewed_adapters",
            )
        )
        try:
            auto_result = None
            policy_result = None
            snap = None
            if has_submission_policy:
                snap = await asyncio.to_thread(snapshot, s, fresh=False)
            if has_auto_enable:
                auto_result = await asyncio.to_thread(
                    set_auto_enable_new,
                    parsed["auto_enable_new"],
                    actor=principal.account_id,
                    via="console",
                    settings=s,
                )
            if has_submission_policy:
                policy_result = await asyncio.to_thread(
                    update_submission_policies,
                    agent_adapter_submission_policy=parsed.get("agent_adapter_submission_policy"),
                    auto_review_submitted_adapters=parsed.get("auto_review_submitted_adapters"),
                    auto_activate_reviewed_adapters=parsed.get("auto_activate_reviewed_adapters"),
                    actor=principal.account_id,
                    via="console",
                    settings=s,
                )
        except PluginServiceError as exc:
            return json_error(exc.status, exc.code, detail=str(exc), **exc.detail)

        if has_auto_enable and not has_submission_policy and auto_result is not None:
            return JSONResponse(
                {"auto_enable_new": auto_result.auto_enable_new, "enabled_plugins": list(auto_result.enabled_plugins)},
                headers=_NO_STORE,
            )

        assert policy_result is not None
        if auto_result is not None:
            auto_enable_val = auto_result.auto_enable_new
            enabled_list = list(auto_result.enabled_plugins)
        else:
            auto_enable_val = bool(snap.auto_enable_new) if snap is not None else False
            enabled_list = []
        return JSONResponse(
            {
                "auto_enable_new": auto_enable_val,
                "enabled_plugins": enabled_list,
                **policy_result.to_dict(),
            },
            headers=_NO_STORE,
        )

    async def plugin_submissions_get(request: Request) -> Response:
        if not is_admin(request_principal(request)):
            return not_found()
        raw_status = (request.query_params.get("status") or "").strip()
        status_filter: str | None = None
        if raw_status:
            if raw_status not in plugin_submissions.SUBMISSION_STATUSES:
                return json_error(400, "invalid_request", detail=f"status must be one of {list(plugin_submissions.SUBMISSION_STATUSES)}")
            status_filter = raw_status
        items = await asyncio.to_thread(
            plugin_submissions.list_submissions,
            status=status_filter,
            limit=100,
            settings=_settings(ctx),
        )
        return JSONResponse({"submissions": items}, headers=_NO_STORE)

    async def plugin_submission_get(request: Request) -> Response:
        if not is_admin(request_principal(request)):
            return not_found()
        submission_id = request.path_params["id"]
        try:
            item = await asyncio.to_thread(
                plugin_submissions.get_submission,
                submission_id,
                include_files=True,
                viewer_is_admin=True,
                settings=_settings(ctx),
            )
        except plugin_submissions.SubmissionError as exc:
            return json_error(exc.status, exc.code, detail=exc.message, **exc.detail)
        return JSONResponse(item, headers=_NO_STORE)

    async def plugin_submission_review_post(request: Request) -> Response:
        principal = request_principal(request)
        if not is_admin(principal):
            return not_found()
        if not same_origin(request):
            return json_error(403, "forbidden")
        submission_id = request.path_params["id"]
        try:
            item = await asyncio.to_thread(
                plugin_submissions.review_submission,
                submission_id,
                actor_account_id=principal.account_id,
                via="admin",
                settings=_settings(ctx),
            )
        except plugin_submissions.SubmissionError as exc:
            return json_error(exc.status, exc.code, detail=exc.message, **exc.detail)
        return JSONResponse(item, headers=_NO_STORE)

    async def plugin_submission_approve_post(request: Request) -> Response:
        principal = request_principal(request)
        if not is_admin(principal):
            return not_found()
        if not same_origin(request):
            return json_error(403, "forbidden")
        body = await read_json_body(request)
        if not isinstance(body, dict) or set(body) != {"digest"} or not isinstance(body.get("digest"), str) or not body["digest"].strip():
            return json_error(400, "invalid_request", detail="body must be {digest}")
        submission_id = request.path_params["id"]
        try:
            item = await asyncio.to_thread(
                plugin_submissions.approve_submission,
                submission_id,
                expected_digest=body["digest"].strip(),
                actor_account_id=principal.account_id,
                via="admin",
                settings=_settings(ctx),
            )
        except plugin_submissions.SubmissionError as exc:
            return json_error(exc.status, exc.code, detail=exc.message, **exc.detail)
        return JSONResponse(item, headers=_NO_STORE)

    async def plugin_submission_reject_post(request: Request) -> Response:
        principal = request_principal(request)
        if not is_admin(principal):
            return not_found()
        if not same_origin(request):
            return json_error(403, "forbidden")
        body = await read_json_body(request)
        if not isinstance(body, dict) or set(body) - {"reason"} or ("reason" in body and not isinstance(body["reason"], str)):
            return json_error(400, "invalid_request", detail="body must be {reason?}")
        submission_id = request.path_params["id"]
        try:
            item = await asyncio.to_thread(
                plugin_submissions.reject_submission,
                submission_id,
                reason=str(body.get("reason") or ""),
                actor_account_id=principal.account_id,
                via="admin",
                settings=_settings(ctx),
            )
        except plugin_submissions.SubmissionError as exc:
            return json_error(exc.status, exc.code, detail=exc.message, **exc.detail)
        return JSONResponse(item, headers=_NO_STORE)

    async def plugin_put(request: Request) -> Response:
        principal = request_principal(request)
        if not is_admin(principal):
            return not_found()
        if not same_origin(request):
            return json_error(403, "forbidden")
        body = await read_json_body(request)
        try:
            enabled, digest, replace = _validate_put(body)
        except ValueError as exc:
            return json_error(400, "invalid_request", detail=str(exc))
        plugin_id = request.path_params["id"]
        try:
            result = await asyncio.to_thread(
                switch_plugin, plugin_id, enabled=enabled, digest=digest, replace=replace, actor=principal.account_id, via="console", settings=_settings(ctx)
            )
        except PluginServiceError as exc:
            return json_error(exc.status, exc.code, detail=str(exc), **exc.detail)
        return JSONResponse({"id": result.plugin_id, "enabled": result.enabled, "replaced": list(result.replaced)}, headers=_NO_STORE)

    async def plugin_delete(request: Request) -> Response:
        principal = request_principal(request)
        if not is_admin(principal):
            return not_found()
        if not same_origin(request):
            return json_error(403, "forbidden")
        plugin_id = request.path_params["id"]
        try:
            await asyncio.to_thread(delete_record, plugin_id, actor=principal.account_id, via="console", settings=_settings(ctx))
        except PluginServiceError as exc:
            return json_error(exc.status, exc.code, detail=str(exc), **exc.detail)
        return JSONResponse({"id": plugin_id, "deleted": True}, headers=_NO_STORE)

    return [
        Route(ADMIN_PLUGINS_API_PATH, plugins_get, methods=["GET"]),
        Route(ADMIN_PLUGINS_API_PATH, plugins_settings_put, methods=["PUT"]),
        Route(ADMIN_PLUGIN_API_PATH, plugin_put, methods=["PUT"]),
        Route(ADMIN_PLUGIN_API_PATH, plugin_delete, methods=["DELETE"]),
        Route(ADMIN_PLUGIN_SUBMISSIONS_API_PATH, plugin_submissions_get, methods=["GET"]),
        Route(ADMIN_PLUGIN_SUBMISSION_API_PATH, plugin_submission_get, methods=["GET"]),
        Route(ADMIN_PLUGIN_SUBMISSION_REVIEW_API_PATH, plugin_submission_review_post, methods=["POST"]),
        Route(ADMIN_PLUGIN_SUBMISSION_APPROVE_API_PATH, plugin_submission_approve_post, methods=["POST"]),
        Route(ADMIN_PLUGIN_SUBMISSION_REJECT_API_PATH, plugin_submission_reject_post, methods=["POST"]),
    ]


__all__ = [
    "ADMIN_PLUGINS_API_PATH",
    "ADMIN_PLUGIN_API_PATH",
    "ADMIN_PLUGIN_SUBMISSIONS_API_PATH",
    "ADMIN_PLUGIN_SUBMISSION_API_PATH",
    "ADMIN_PLUGIN_SUBMISSION_APPROVE_API_PATH",
    "ADMIN_PLUGIN_SUBMISSION_REJECT_API_PATH",
    "ADMIN_PLUGIN_SUBMISSION_REVIEW_API_PATH",
    "STATES",
    "admin_plugins_body",
    "routes",
]
