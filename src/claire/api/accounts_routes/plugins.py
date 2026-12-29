"""Plugins of the server: the console section ``/admin/plugins`` and ``/api/admin/plugins`` (docs/implementation/INGESTION.md §2.2).

- ``GET /api/admin/plugins``: the list of the console as JSON.
- ``PUT /api/admin/plugins``: ``{"auto_enable_new": true|false}``. Turns automatic activation of new non-overlapping ingest plugins on or off.
- ``PUT /api/admin/plugins/{id}``: ``{"enabled": true, "digest": "sha256:…", "replace": [...]}`` or ``{"enabled": false}``. Needs only the administrator session (no step-up authentication).
- ``DELETE /api/admin/plugins/{id}``: removes the record of a ``removed`` plugin.

All routes are for the administrator; other callers get 404 (``api.security.ROUTE_POLICY``). The checks, the store, and the audit are in ``plugin_host.service`` (the same as ``claire plugin``).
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
from ...plugin_host.service import SWITCHABLE_ON, PluginServiceError, delete_record, list_plugins, set_auto_enable_new, switch_plugin
from ..principal import request_principal
from ..security import read_json_body
from .admin import is_admin
from .common import AccountsContext, json_error, not_found, open_db, same_origin
from .console_syndication_panels import _antigravity_guide_url, _chatgpt_guide_url, _claude_guide_url, _resolve_agent_marketplace_repo
from .console_ui import console_actions, console_card, console_kv, console_notice, console_pill, console_result, console_tabs, console_toggle_row
from .server import server_ui_style_card, server_ui_style_state

ADMIN_PLUGINS_API_PATH = "/api/admin/plugins"
ADMIN_PLUGIN_API_PATH = "/api/admin/plugins/{id}"
PLUGIN_TYPE_TABS = ("ingest_adapter", "agent_client", "ui_style")
_AGENT_CLIENT_SETUP_URL = "/account/mcp#pref-mcp-client-bundles"
_FALLBACK_AGENT_CLIENTS: tuple[dict[str, Any], ...] = (
    {"id": "claire-antigravity", "target": "antigravity", "name": "Claire Bible", "scopes": ("readonly", "write")},
    {"id": "claire-claude", "target": "claude", "name": "Claire Bible", "scopes": ("readonly", "write")},
    {"id": "claire-codex", "target": "codex", "name": "Claire Bible", "scopes": ("readonly", "write")},
)

_NO_STORE = {"Cache-Control": "no-store"}
_PUT_KEYS = {"enabled", "digest", "replace"}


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


def _agent_client_plugins_catalog(ctx: AccountsContext) -> dict[str, Any]:
    """Build the catalog of ``agent_client`` plugins from ``agent_clients/`` or a built-in fallback when absent (for example in Docker containers)."""
    repo = _resolve_agent_marketplace_repo(ctx, _settings(ctx))
    base_dir = Path(ROOT) / "agent_clients"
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
                    "setup_url": _AGENT_CLIENT_SETUP_URL,
                }
            )
    if not items:
        for entry in _FALLBACK_AGENT_CLIENTS:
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
                    "setup_url": _AGENT_CLIENT_SETUP_URL,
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


def _agent_clients_tab_html(catalog: dict[str, Any]) -> str:
    kv_rows: list[tuple[str, str] | dict[str, Any]] = [
        {"label": t("console.admin.plugins.agent.marketplace_repo"), "value_html": f'<code class="pref-mono">{escape(catalog["repo"])}</code>'},
    ]
    if catalog.get("version"):
        kv_rows.append({"label": t("console.admin.plugins.agent.marketplace_version"), "value_html": f'<code class="pref-mono">v{escape(catalog["version"])}</code>'})
    marketplace_card = console_card(
        escape(t("console.admin.plugins.agent.marketplace_title")),
        console_kv(kv_rows)
        + console_actions(
            f'<a class="pref-btn pref-btn-accent" href="{escape(_AGENT_CLIENT_SETUP_URL)}">{escape(t("console.admin.plugins.agent.open_mcp_setup"))}</a>'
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
            f'<tr data-agent-client-id="{escape(item["id"])}">'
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


def admin_plugins_body(ctx: AccountsContext) -> tuple[str, dict[str, Any]]:
    """The body of ``/admin/plugins``: plugin-type tabs (``ingest_adapter``, ``agent_client``, ``ui_style``) and the confirmation dialog."""
    data = list_plugins(_settings(ctx), locale=get_locale())
    agent_catalog = _agent_client_plugins_catalog(ctx)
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
    policy_card = console_card(
        escape(t("console.admin.plugins.policy_title")),
        console_toggle_row(
            t("console.admin.plugins.auto_enable_label"),
            "admin-plugins-auto-enable",
            desc_html=escape(t("console.admin.plugins.auto_enable_desc")),
            checked=bool(data.get("auto_enable_new")),
            disabled=not bool(data.get("initialized")),
            attrs={"data-plugin-auto-enable": True, "aria-label": t("console.admin.plugins.auto_enable_label")},
        )
        + console_result(id="admin-plugins-policy-result"),
        id="admin-plugins-policy",
        icon="bolt",
        aria_label=t("console.admin.plugins.policy_title"),
        attrs={
            "data-msg-saved-on": t("console.admin.plugins.auto_enable_saved_on"),
            "data-msg-saved-off": t("console.admin.plugins.auto_enable_saved_off"),
            "data-msg-failed": t("console.admin.plugins.msg.failed"),
            "data-msg-network": t("console.admin.plugins.msg.network"),
        },
    )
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
            {"id": "ingest_adapter", "label": t("console.admin.plugins.tab.ingest_adapter"), "icon": "puzzle", "html": folders_card + policy_card + plugins_card},
            {"id": "agent_client", "label": t("console.admin.plugins.tab.agent_client"), "icon": "bolt", "html": _agent_clients_tab_html(agent_catalog)},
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
    return tabs_html + dialog_html, {"title_template": t("console.admin.plugins.dialog.title", name="{name}")}


def _validate_settings_put(body: Any) -> bool:
    if not isinstance(body, dict) or set(body) != {"auto_enable_new"}:
        raise ValueError("body must be {auto_enable_new}")
    auto_enable_new = body["auto_enable_new"]
    if not isinstance(auto_enable_new, bool):
        raise ValueError("auto_enable_new must be true or false")
    return auto_enable_new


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
        agent_clients = await asyncio.to_thread(_agent_client_plugins_catalog, ctx)
        ui_state = await asyncio.to_thread(_ui_style_plugins_state, ctx)
        payload = {
            **data,
            "plugin_types": list(PLUGIN_TYPE_TABS),
            "agent_clients": agent_clients,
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
            auto_enable_new = _validate_settings_put(body)
        except ValueError as exc:
            return json_error(400, "invalid_request", detail=str(exc))
        try:
            result = await asyncio.to_thread(
                set_auto_enable_new, auto_enable_new, actor=principal.account_id, via="console", settings=_settings(ctx)
            )
        except PluginServiceError as exc:
            return json_error(exc.status, exc.code, detail=str(exc), **exc.detail)
        return JSONResponse(
            {"auto_enable_new": result.auto_enable_new, "enabled_plugins": list(result.enabled_plugins)},
            headers=_NO_STORE,
        )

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
    ]


__all__ = ["ADMIN_PLUGINS_API_PATH", "ADMIN_PLUGIN_API_PATH", "STATES", "admin_plugins_body", "routes"]
