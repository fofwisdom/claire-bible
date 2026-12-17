"""Federation state of one account and the console section bodies for ``/account/federation`` and ``/admin/federation`` (Fedify sidecar design Sections 9.2 and 11, unit FP2-4).

This module does not import ``console``. Thus ``console`` (the settings section) and ``federation`` (the API routes and the admin section) can use it.

- ``account_federation_status`` gives the data of ``GET /api/federation/status``.
- The section bodies show server data only. ``console_account.js`` and ``console_admin.js`` do the changes through the API.
- All dynamic text goes through ``escape``.
"""

from __future__ import annotations

import sqlite3
from typing import Any, Literal

from ...i18n import t
from ...store import accounts as accounts_store
from ...store import federation as federation_store
from ...store import federation_client as federation_client_store
from .common import AccountsContext, escape, open_db, t_code
from .console_ui import (
    console_actions,
    console_card,
    console_field,
    console_host,
    console_kv,
    console_notice,
    console_result,
    console_table,
    console_tabs,
    console_toggle_row,
)

__all__ = [
    "ACTOR_STATES",
    "ActorState",
    "account_federation_status",
    "actor_state",
    "admin_federation_body",
    "settings_federation_body",
]

ActorState = Literal["active", "account_not_active", "no_username"]

# The text of each actor state is the catalog key ``console.federation.actor_state.<state>``. ``console_account.js`` reads the same keys.
ACTOR_STATES = ("active", "account_not_active", "no_username")


def actor_state(account: accounts_store.Account) -> ActorState:
    """Return ``active`` when the account is a federation actor. If not, return the first condition of the actor rule that fails. The rule is the same in the two server modes (KNOWLEDGE_FEDERATION_DESIGN.md Section 15 rule 5).

    The sequence is: account status, USERNAME. Federation has no server switch, and ``profile_public`` controls only directory listing, ActivityPub ``discoverable``, and search indexing (FEDERATION_GO_LIVE_DESIGN.md decisions GD4, GD5, and GD8).
    """
    if account.status != "active":
        return "account_not_active"
    if not account.username:
        return "no_username"
    return "active"


def _followers(ctx: AccountsContext, conn: sqlite3.Connection, account_id: int) -> dict[str, int]:
    """The followers of the status: their number, and the numbers of their servers and of the Claire servers among them (PUBLISH_VIEW_AND_PREVIEW_DESIGN.md PV3)."""
    from ..federation_routes import SOFTWARE_NAME

    servers, claire_servers = federation_store.follower_servers(conn, account_id, own_host=federation_store.iri_host(ctx.config.public_origin), software_name=SOFTWARE_NAME)
    return {"total": federation_store.count_followers(conn, account_id), "servers": servers, "claire_servers": claire_servers}


def account_federation_status(ctx: AccountsContext, conn: sqlite3.Connection, account_id: int) -> dict[str, Any]:
    """Return the federation state of one account.

    ``handle`` and ``actor_id`` are ``None`` when the account has no USERNAME. They are the future addresses when the account is not an actor now.
    """
    store = accounts_store.AccountStore(conn)
    account = store.get(account_id)
    state = actor_state(account)
    return {
        "handle": f"@{account.username}@{ctx.config.handle_host}" if account.username else None,
        "actor_id": f"{ctx.config.public_origin}/ap/actors/{account.public_id}" if account.username else None,
        "is_actor": state == "active",
        "actor_state": state,
        "discoverable": bool(account.profile_public),
        "followers": _followers(ctx, conn, account.id),
        # Outbox tasks that the sidecar did not take or did not acknowledge.
        "pending_tasks": federation_store.count_pending_tasks(conn, account.id),
    }


# --- /account/federation -------------------------------------------------------


def settings_federation_body(ctx: AccountsContext, *, account: accounts_store.Account) -> tuple[str, dict[str, Any]]:
    """Return the body and the bootstrap data of ``/account/federation``. The body is the same in the two server modes (KNOWLEDGE_FEDERATION_DESIGN.md Section 15 rule 5)."""
    conn = open_db(ctx)
    try:
        status = account_federation_status(ctx, conn, account.id)
    finally:
        conn.close()
    state = status["actor_state"]
    rows = (
        ("handle", t("console.federation.actor.handle"), status["handle"] or t("console.federation.actor.handle_unset")),
        ("actor_id", t("console.federation.actor.id"), status["actor_id"] or "-"),
        ("actor_state", t("console.federation.actor.state"), t(f"console.federation.actor_state.{state}")),
        ("discoverable", t("console.federation.actor.discoverable"), t("console.federation.discoverable.on" if status["discoverable"] else "console.federation.discoverable.off")),
        ("followers_total", t("console.federation.actor.followers"), f"{status['followers']['total']:,}"),
    )
    info_html = console_kv([{"label": label, "value": value, "attrs": {"data-federation-field": key}} for key, label, value in rows])
    hide_collections_html = (
        '<div data-federation-hide-collections>'
        + console_toggle_row(
            t("console.federation.hide_collections.label"),
            "pref-federation-hide-collections",
            desc_html=escape(t("console.federation.hide_collections.hint")),
            checked=bool(getattr(account, "hide_collections", False)),
            attrs={"data-settings-toggle": "hide-collections", "aria-label": t("console.federation.hide_collections.label")},
        )
        + console_result(attrs={"data-settings-result": True})
        + "</div>"
    )
    status_card = console_card(
        escape(t("console.federation.actor.title")),
        f'<p class="hint">{escape(t("console.federation.actor.hint"))} <a href="/account/profile">{escape(t("console.federation.actor.hint_link"))}</a></p>' + info_html + hide_collections_html,
        id="settings-federation-status",
        icon="globe",
        aria_label=t("console.federation.actor.label"),
        attrs={"data-actor-state": state},
    )
    followers_table = (
        '<div class="pref-table-wrap"><table class="pref-table">'
        f"<thead><tr><th>{escape(t('console.federation.followers.col_actor'))}</th><th>{escape(t('console.federation.followers.col_time'))}</th><th></th></tr></thead>"
        f'<tbody data-followers-tbody><tr><td colspan="3" style="color:var(--muted);text-align:center;">{escape(t("console.federation.followers.loading"))}</td></tr></tbody>'
        "</table></div>"
    )
    followers_card = console_card(
        escape(t("console.federation.followers.title")),
        followers_table
        + console_actions(f'<button type="button" class="pref-btn" data-followers-more hidden>{escape(t("console.common.more"))}</button>')
        + console_result(attrs={"data-settings-result": True}),
        id="settings-federation-followers",
        icon="users",
        hint_html=t_code("console.federation.followers.hint", reject="Reject"),
        aria_label=t("console.federation.followers.title"),
        attrs={"data-federation-followers": True},
    )
    blocks_form = (
        '<form class="console-form-row" data-blocks-form style="margin-bottom:12px">'
        + console_field(
            t("console.federation.blocks.target_label"),
            '<input id="settings-federation-block-target" name="target" type="text" class="pref-input" maxlength="2048" autocomplete="off" spellcheck="false" placeholder="@user@example.com" required/>',
            for_id="settings-federation-block-target",
        )
        + f'<button type="submit" class="pref-btn pref-btn-accent" data-blocks-submit>{escape(t("console.federation.blocks.add_btn"))}</button>'
        + "</form>"
    )
    blocks_table = (
        '<div class="pref-table-wrap"><table class="pref-table">'
        f"<thead><tr><th>{escape(t('console.federation.blocks.col_actor'))}</th><th>{escape(t('console.federation.blocks.col_time'))}</th><th></th></tr></thead>"
        f'<tbody data-blocks-tbody><tr><td colspan="3" style="color:var(--muted);text-align:center;">{escape(t("console.federation.blocks.loading"))}</td></tr></tbody>'
        "</table></div>"
    )
    blocks_card = console_card(
        escape(t("console.federation.blocks.title")),
        blocks_form
        + blocks_table
        + console_actions(f'<button type="button" class="pref-btn" data-blocks-more hidden>{escape(t("console.common.more"))}</button>')
        + console_result(attrs={"data-settings-result": True}),
        id="settings-federation-blocks",
        icon="block",
        hint_html=escape(t("console.federation.blocks.hint")),
        aria_label=t("console.federation.blocks.title"),
        attrs={"data-federation-blocks": True},
    )
    portable_kv = console_kv(
        [
            {
                "label": t("console.federation.portable.did_label"),
                "value_html": (
                    '<span class="console-portable-kv-val">'
                    '<code data-portable-field="portable_did">-</code>'
                    f'<button type="button" class="pref-btn" data-portable-copy="portable_did" hidden>{escape(t("console.federation.portable.copy"))}</button>'
                    "</span>"
                ),
            },
            {
                "label": t("console.federation.portable.compatible_id_label"),
                "value_html": (
                    '<span class="console-portable-kv-val">'
                    '<code data-portable-field="compatible_id">-</code>'
                    f'<button type="button" class="pref-btn" data-portable-copy="compatible_id" hidden>{escape(t("console.federation.portable.copy"))}</button>'
                    "</span>"
                ),
            },
            {"label": t("console.federation.portable.actor_path_label"), "value": "-", "attrs": {"data-portable-field": "actor_path"}},
            {"label": t("console.federation.portable.moved_to_label"), "value": "-", "attrs": {"data-portable-field": "moved_to"}},
            {
                "label": t("console.federation.portable.moved_locked_label"),
                "value": t("console.federation.portable.moved_locked_on" if getattr(account, "moved_locked", False) else "console.federation.portable.moved_locked_off"),
                "attrs": {"data-portable-field": "moved_locked"},
            },
        ]
    )
    meta_section = (
        '<form class="console-portable-section" data-portable-meta-form>'
        f"<h3>{escape(t('console.federation.portable.meta_title'))}</h3>"
        + console_field(
            t("console.federation.portable.gateways_label"),
            '<textarea id="pref-portable-gateways" name="gateways" class="pref-input" rows="2" autocomplete="off" spellcheck="false" placeholder="https://backup.example"></textarea>',
            for_id="pref-portable-gateways",
            hint_html=escape(t("console.federation.portable.gateways_hint")),
        )
        + console_field(
            t("console.federation.portable.aliases_label"),
            '<textarea id="pref-portable-aliases" name="aliases" class="pref-input" rows="2" autocomplete="off" spellcheck="false" placeholder="https://old.example/users/alice"></textarea>',
            for_id="pref-portable-aliases",
            hint_html=escape(t("console.federation.portable.aliases_hint")),
        )
        + console_actions(f'<button type="submit" class="pref-btn pref-btn-accent" data-portable-meta-save>{escape(t("console.federation.portable.meta_save"))}</button>')
        + "</form>"
    )
    export_section = (
        '<form class="console-portable-section" data-portable-export-form>'
        f"<h3>{escape(t('console.federation.portable.export_title'))}</h3>"
        f'<p class="hint">{escape(t("console.federation.portable.export_hint"))}</p>'
        + console_field(
            t("console.federation.portable.export_passphrase_label"),
            '<input id="pref-portable-export-pass" name="passphrase" type="password" class="pref-input" minlength="12" autocomplete="new-password" required/>',
            for_id="pref-portable-export-pass",
        )
        + console_toggle_row(
            t("console.federation.portable.export_include_media_label"),
            "pref-portable-export-media",
            desc_html=escape(t("console.federation.portable.export_include_media_hint")),
            checked=True,
            attrs={"name": "include_media", "data-portable-export-include-media": True},
        )
        + console_actions(f'<button type="submit" class="pref-btn pref-btn-accent" data-portable-export-btn>{escape(t("console.federation.portable.export_btn"))}</button>')
        + "</form>"
    )
    import_section = (
        '<form class="console-portable-section" data-portable-import-form>'
        f"<h3>{escape(t('console.federation.portable.import_title'))}</h3>"
        f'<p class="hint">{escape(t("console.federation.portable.import_hint"))}</p>'
        + console_field(
            t("console.federation.portable.import_mode_label"),
            '<select id="pref-portable-import-mode" name="mode" class="pref-input" data-portable-import-mode>'
            f'<option value="bundle">{escape(t("console.federation.portable.import_mode_bundle"))}</option>'
            f'<option value="raw">{escape(t("console.federation.portable.import_mode_raw"))}</option>'
            "</select>",
            for_id="pref-portable-import-mode",
        )
        + '<div class="console-portable-group" data-portable-import-group="bundle">'
        + console_field(
            t("console.federation.portable.import_file_label"),
            '<input id="pref-portable-import-file" name="bundle_file" type="file" class="pref-input" accept="application/json,.json" data-portable-import-file/>',
            for_id="pref-portable-import-file",
        )
        + console_field(
            t("console.federation.portable.import_bundle_label"),
            '<textarea id="pref-portable-import-bundle" name="bundle_json" class="pref-input" rows="3" autocomplete="off" spellcheck="false" data-portable-import-bundle placeholder=\'{"format":"claire-portable-v1",...}\'></textarea>',
            for_id="pref-portable-import-bundle",
        )
        + console_field(
            t("console.federation.portable.import_passphrase_label"),
            '<input id="pref-portable-import-pass" name="passphrase" type="password" class="pref-input" autocomplete="current-password" data-portable-import-pass/>',
            for_id="pref-portable-import-pass",
        )
        + "</div>"
        + '<div class="console-portable-group" data-portable-import-group="raw" hidden>'
        + console_field(
            t("console.federation.portable.raw_did_label"),
            '<input id="pref-portable-raw-did" name="portable_did" type="text" class="pref-input" autocomplete="off" spellcheck="false" placeholder="did:key:z6Mk..."/>',
            for_id="pref-portable-raw-did",
        )
        + console_field(
            t("console.federation.portable.raw_key_label"),
            '<textarea id="pref-portable-raw-key" name="private_key" class="pref-input" rows="2" autocomplete="off" spellcheck="false" placeholder=\'{"kty":"OKP","crv":"Ed25519",...}\'></textarea>',
            for_id="pref-portable-raw-key",
        )
        + console_field(
            t("console.federation.portable.raw_path_label"),
            '<input id="pref-portable-raw-path" name="actor_path" type="text" class="pref-input" autocomplete="off" spellcheck="false" placeholder="/users/alice"/>',
            for_id="pref-portable-raw-path",
        )
        + console_field(
            t("console.federation.portable.raw_gateways_label"),
            '<input id="pref-portable-raw-gateways" name="previous_gateways" type="text" class="pref-input" autocomplete="off" spellcheck="false" placeholder="https://old-gateway.example"/>',
            for_id="pref-portable-raw-gateways",
        )
        + console_field(
            t("console.federation.portable.raw_prev_actor_label"),
            '<input id="pref-portable-raw-prev-actor" name="previous_actor_iri" type="url" class="pref-input" autocomplete="off" spellcheck="false" placeholder="https://old.example/users/alice"/>',
            for_id="pref-portable-raw-prev-actor",
        )
        + "</div>"
        + console_actions(f'<button type="submit" class="pref-btn pref-btn-accent" data-portable-import-btn>{escape(t("console.federation.portable.import_btn"))}</button>')
        + "</form>"
    )
    move_section = (
        '<form class="console-portable-section" data-portable-move-form>'
        f"<h3>{escape(t('console.federation.portable.move_title'))}</h3>"
        + console_notice(escape(t("console.federation.portable.move_warning")), tone="warn")
        + console_field(
            t("console.federation.portable.move_target_label"),
            '<input id="pref-portable-move-target" name="target_actor_iri" type="url" class="pref-input" maxlength="2048" autocomplete="off" spellcheck="false" placeholder="https://new-server.example/ap/actors/42" required/>',
            for_id="pref-portable-move-target",
        )
        + console_toggle_row(
            t("console.federation.portable.move_lock_label"),
            "pref-portable-move-lock",
            desc_html=escape(t("console.federation.portable.move_lock_hint")),
            checked=True,
            attrs={"name": "lock_after_move", "data-portable-move-lock": True},
        )
        + console_actions(
            f'<button type="button" class="pref-btn pref-btn-danger" data-portable-move-arm>{escape(t("console.federation.portable.move_btn"))}</button>'
            + '<span class="console-actions" data-portable-move-confirm-wrap hidden>'
            + f'<button type="submit" class="pref-btn pref-btn-danger" data-portable-move-submit>{escape(t("console.federation.portable.move_confirm"))}</button>'
            + f'<button type="button" class="pref-btn" data-portable-move-cancel>{escape(t("common.action.cancel"))}</button>'
            + "</span>"
        )
        + '<div class="console-portable-unlock" data-portable-unlock-wrap'
        + ("" if getattr(account, "moved_locked", False) else " hidden")
        + ">"
        + console_notice(escape(t("console.federation.portable.moved_locked_notice")), tone="warn")
        + console_actions(
            f'<button type="button" class="pref-btn pref-btn-danger" data-portable-unlock-btn>{escape(t("console.federation.portable.unlock_btn"))}</button>'
        )
        + "</div>"
        + "</form>"
    )
    portable_card = console_card(
        escape(t("console.federation.portable.title")),
        portable_kv + meta_section + export_section + import_section + move_section + console_result(attrs={"data-settings-result": True}),
        id="settings-federation-portable",
        icon="key",
        split=False,
        hint_html=escape(t("console.federation.portable.hint")),
        aria_label=t("console.federation.portable.title"),
        attrs={"data-federation-portable": True},
    )
    return status_card + followers_card + blocks_card + portable_card, {"federation_status": status}


# --- /admin/federation ----------------------------------------------------------


# The settings whose stored unit is bytes. The form shows them in MiB.
_READING_BYTE_KEYS = ("media_image_max_bytes", "media_av_max_bytes")
_MIB = 1024 * 1024


def _reading_settings_html(values: dict[str, Any]) -> str:
    """The form of the reading settings of the server (FEDERATION_REMOTE_READING_DESIGN.md Section 10, console fields of unit FP4-5). ``console_admin.js`` sends the changed values to ``PUT /api/admin/federation/reading``."""
    fields = []
    for key in federation_client_store.READING_DEFAULTS:
        label = t(f"console.federation.reading.{key}")
        if key == "context_fetch":
            options = "".join(f'<option value="{value}"{" selected" if values[key] == value else ""}>{escape(t(f"console.federation.reading.context_fetch_{value}"))}</option>' for value in ("on", "off"))
            fields.append(console_field(label, f'<select name="{key}" class="pref-input" data-reading-initial="{escape(str(values[key]))}">{options}</select>'))
            continue
        low, high = federation_client_store.READING_RANGES[key]
        scale = _MIB if key in _READING_BYTE_KEYS else 1
        shown, low, high = int(values[key]) // scale, low // scale, high // scale
        fields.append(
            console_field(
                label,
                f'<input type="number" name="{key}" class="pref-input" value="{shown}" min="{low}" max="{high}" step="1" required inputmode="numeric" autocomplete="off" data-reading-scale="{scale}" data-reading-initial="{shown}"/>',
                hint_html=escape(t("console.federation.reading.range", low=f"{low:,}", high=f"{high:,}")),
            )
        )
    form_html = (
        f'<form id="admin-federation-reading-form" data-msg-saved="{escape(t("console.federation.reading.saved"))}" data-msg-nochange="{escape(t("console.federation.reading.nochange"))}" data-msg-failed="{escape(t("console.federation.reading.failed"))}">'
        f'<div class="console-form-grid" style="margin-bottom:12px">{"".join(fields)}</div>'
        + console_actions(f'<button type="submit" class="pref-btn pref-btn-accent">{escape(t("common.action.save"))}</button>')
        + "</form>"
        + console_result(id="admin-federation-reading-result")
    )
    return console_card(
        escape(t("console.federation.reading.title")),
        form_html,
        id="admin-federation-reading",
        icon="inbox",
        hint_html=escape(t("console.federation.reading.hint")),
        aria_label=t("console.federation.reading.title"),
    )


def admin_federation_body(ctx: AccountsContext) -> str:
    """Return the body of ``/admin/federation``: the five tabs "Switches and state", "Known servers", "Inbox journal", "Reports", and "Private networks" (FEDERATED_SERVER_MANAGEMENT_DESIGN.md Section 11, FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md unit FNU2b, PRIVATE_NETWORK_FEDERATION_DESIGN.md Section 9.1).

    The body has the state cards and the hosts of the tabs that ``console_admin.js`` fills. Federation has no switch (FEDERATION_GO_LIVE_DESIGN.md decision GD4). The body does not do the readiness checks: ``console_admin.js`` gets them from ``GET /api/admin/federation``, because check GF7 sends a network request.
    """
    conn = open_db(ctx)
    try:
        store = accounts_store.AccountStore(conn)
        mode = store.server_mode()
        reading = federation_client_store.get_reading_settings(conn)
    finally:
        conn.close()
    reading_html = _reading_settings_html(reading)
    switch_kv = console_kv(
        [
            {"label": t("console.federation.switch.state"), "value_html": f'<span class="badge badge-enabled" data-federation-field="federation">{escape(t("console.federation.switch.always_on"))}</span>'},
            {"label": t("console.mode.title"), "value": t("console.mode.network") if mode == "network" else t("console.mode.single"), "attrs": {"data-federation-field": "mode"}},
        ]
    )
    auto_contrib_row = (
        '<div id="admin-federation-auto-contrib">'
        + console_toggle_row(
            t("console.admin.federation.auto_contrib_title"),
            "admin-fed-auto-contrib-toggle",
            desc_html=escape(t("console.admin.federation.auto_contrib_desc")),
            attrs={"data-fed-auto-contrib": True},
        )
        + "</div>"
    )
    signed_get_row = (
        '<div class="pref-row" id="admin-federation-signed-get">'
        '<div class="pref-row-label">'
        f'<strong>{escape(t("console.admin.federation.signed_get_title"))}</strong>'
        f'<span>{escape(t("console.admin.federation.signed_get_desc"))}</span>'
        "</div>"
        f'<span class="claire-tag ok">{escape(t("console.admin.federation.signed_get_badge"))}</span>'
        "</div>"
    )
    switch_card = console_card(
        escape(t("console.federation.switch.title")),
        switch_kv
        + f'<p class="hint">{escape(t("console.federation.switch.hint"))}</p>'
        + auto_contrib_row
        + signed_get_row,
        id="admin-federation-switch",
        icon="globe",
        attrs={"aria-label": t("console.federation.switch.title")},
    )
    readiness_card = console_card(
        escape(t("console.federation.readiness.title")),
        console_result(id="admin-federation-readiness-result")
        + console_table(
            [
                t("console.readiness.col_item"),
                t("console.readiness.col_name"),
                t("console.readiness.col_level"),
                t("console.common.status"),
                t("console.readiness.col_detail"),
            ],
            f'<tr><td colspan="5" style="color:var(--muted);text-align:center;">{escape(t("console.federation.readiness.loading"))}</td></tr>',
            tbody_id="admin-federation-readiness-tbody",
        ),
        id="admin-federation-readiness",
        icon="check-circle",
        actions_html=f'<button type="button" class="pref-btn" id="admin-federation-refresh">{escape(t("console.federation.readiness.refresh"))}</button>',
        aria_label=t("console.federation.readiness.label"),
    )
    sidecar_card = console_card(
        escape(t("console.federation.sidecar.title")),
        console_kv([(t("console.federation.sidecar.heartbeat"), t("console.common.loading"))], attrs={"id": "admin-federation-heartbeat"}),
        id="admin-federation-sidecar",
        icon="pulse",
        hint_html=escape(t("console.federation.sidecar.hint")),
        aria_label=t("console.federation.sidecar.label"),
    )
    sw_panel = switch_card + readiness_card + sidecar_card + reading_html
    body = console_tabs(
        [
            {"id": "sw", "label": t("console.admin.federation.tab_switches"), "icon": "globe", "html": sw_panel},
            {"id": "known", "label": t("console.admin.federation.tab_known"), "icon": "server", "html": console_host("admin-federation-known-host")},
            {"id": "journal", "label": t("console.admin.federation.tab_journal"), "icon": "list", "html": console_host("admin-federation-journal-host")},
            {"id": "reports", "label": t("console.admin.federation.tab_reports"), "icon": "flag", "html": console_host("admin-federation-reports-host")},
            {"id": "private", "label": t("console.admin.federation.tab_private"), "icon": "lock", "html": console_host("admin-federation-private-host")},
        ],
        id="admin-federation-tabs",
        aria_label="Federation",
    )
    return body
