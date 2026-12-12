"""Unified console routes: ``/admin``, ``/admin/*``, ``/account``, ``/account/*``, ``/settings``, ``/settings/*``, ``/moderation``, ``/moderation/*``, ``/support/bundles``, and ``/api/admin/mcp/telemetry``.

- ``/admin``, ``/admin/*``, ``/moderation/oversight``, and ``/moderation/themes`` are for administrators only (``server_role == "admin"``, ``scope == "owner"``); other callers get 404.
- ``/account``, ``/account/*``, ``/settings``, ``/settings/*``, ``/moderation``, ``/moderation/kb``, and ``/support/bundles`` are ``_system("owner")`` surfaces for account owners (``scope == "owner"``). ``/account/*`` has the pages of the account of the caller; ``/settings/*`` has the pages of a knowledge base (shared knowledge, syndication).
- Legacy routes (the old ``/settings/*`` paths of the ``/account/*`` pages, ``/account/bundles``, ``/settings/kb/manage``, ``/settings/kb/{number}``, ``/settings/themes``, ``/admin/kb``, ``/admin/themes``) return 308 redirects after stealth authorization checks.
- Non-admin HTML responses never contain ``/admin/*`` links, ``/moderation/oversight``, ``/moderation/themes``, or administrator script bundles.
"""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlencode

from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from ...core import ids
from ...core.ports import get_web_ui_renderer
from ...core.timefmt import parse_instant
from ...i18n import SUPPORTED_LOCALES, get_locale, interpolate, t
from ...ontology.label_language import ENTITY_LANGUAGES
from ...store.provider_keys import DECRYPTION_AUDIT_DAYS
from ...store import accounts as accounts_store
from ...store.telemetry import query_mcp_telemetry
from ...store.knowledge_base import KnowledgeBaseInfo, KnowledgeBaseManager, KnowledgeBaseNotFound
from ..principal import Principal, request_principal
from .admin import is_admin
from .common import (
    AccountsContext,
    FORM_PAGE_REFERRER_POLICY,
    escape,
    format_ts_html,
    json_error,
    not_found,
    open_db,
    prototype_badge,
    prototype_note,
    t_code,
    render_template,
    selectable_kb_nav_items,
)
from .console_federation_panels import settings_federation_body
from .console_syndication_panels import SYNDICATION_SECTION_SLUGS, SettingsSectionRender, build_syndication_section
from .console_ui import (
    REAUTH_IDPS_SLOT_HTML,
    console_actions,
    console_card,
    console_field,
    console_form_card,
    console_host,
    console_kv,
    console_language_list,
    console_notice,
    console_pill,
    console_result,
    console_stat_row,
    console_table,
    console_toggle_row,
    time_html,
)

# P3-a: Group 1 (내 계정 · 워크스페이스) 섹션이 쓰는 모듈.
from ...accounts import server_tier as server_tier_mod
from ...accounts.languages import ALWAYS_LANGUAGE
from ...accounts.provider_policy import MEMBER_KEY_PROVIDERS, ServerTier
from ...store import auth_db
from ...store import usage_ledger
from . import features as feature_routes
from . import notifications as notification_routes
from . import keys as keys_routes
from .admin import account_role_text, account_status_text
from .common import icon_html, kb_manager, open_auth_db, open_client_db, reauth_options

# 유저 단위 기능 화면(api.accounts_routes.features가 본문을 그리고 console_features.js가 동작을 맡는다).
FEATURE_SETTINGS_SLUGS: frozenset[str] = frozenset({"telegram", "bundles", "backups"})  # "bundles" is the page /support/bundles


ADMIN_INDEX_PATH = "/admin"
ACCOUNT_INDEX_PATH = "/account"
SETTINGS_INDEX_PATH = "/settings"
MODERATION_INDEX_PATH = "/moderation"
ADMIN_MCP_TELEMETRY_API_PATH = "/api/admin/mcp/telemetry"


@dataclass(frozen=True, slots=True)
class ConsoleSectionSpec:
    """One section of the console. The text comes from the catalogs (static/locales/{en,ko}.json): the keys ``console.section.<area>.<slug>.{nav,title,badge,desc}`` and ``console.group.<group_id>``. The properties give the text of the active locale."""

    slug: str
    path: str
    area: str  # "account" | "settings" | "admin" | "moderation" | "support" | "laboratory"
    group_id: str
    theme_scoped: bool = False
    # Name of a line icon in static/js/icons.js (HD4 of HOME_OVERVIEW_AND_CONTEXT_PANEL_DESIGN.md).
    icon: str = ""

    def _text(self, field: str) -> str:
        return t(f"console.section.{self.area}.{self.slug}.{field}")

    @property
    def group_label(self) -> str:
        return t(f"console.group.{self.group_id}")

    @property
    def nav_label(self) -> str:
        return self._text("nav")

    @property
    def title(self) -> str:
        return self._text("title")

    @property
    def badge(self) -> str:
        return self._text("badge")

    @property
    def description(self) -> str:
        return self._text("desc")


# The account area (/account/*): the pages of the account of the caller. /settings/* has the pages of a knowledge base (shared knowledge, syndication).
ACCOUNT_WORKSPACE_SPECS: tuple[ConsoleSectionSpec, ...] = (
    ConsoleSectionSpec(
        slug="profile",
        path="/account/profile",
        area="account",
        group_id="workspace",
        icon="user",
    ),
    ConsoleSectionSpec(
        slug="security",
        path="/account/security",
        area="account",
        group_id="workspace",
        icon="lock",
    ),
    ConsoleSectionSpec(
        slug="invites",
        path="/account/invites",
        area="account",
        group_id="workspace",
        icon="mail",
    ),
    ConsoleSectionSpec(
        slug="federation",
        path="/account/federation",
        area="account",
        group_id="workspace",
        icon="globe",
    ),
    ConsoleSectionSpec(
        slug="telegram",
        path="/account/telegram",
        area="account",
        group_id="workspace",
        icon="bot",
    ),
    ConsoleSectionSpec(
        slug="notifications",
        path="/account/notifications",
        area="account",
        group_id="workspace",
        icon="bell",
    ),
    ConsoleSectionSpec(
        slug="backups",
        path="/account/backups",
        area="account",
        group_id="workspace",
        icon="save",
    ),
)

# The support area (/support/*): one page for the bundles of each account (support bundles of the account and data bundles of its knowledge bases) and, for the administrator, the support bundles of the server. A support bundle can track a note or a document from its link.
SUPPORT_BUNDLES_SPEC = ConsoleSectionSpec(
    slug="bundles",
    path="/support/bundles",
    area="support",
    group_id="support",
    icon="package",
)
# The steps of one document and the AI of each step (the model lineage diagram), for each account (api.accounts_routes.pipeline).
SUPPORT_PIPELINE_SPEC = ConsoleSectionSpec(
    slug="pipeline",
    path="/support/pipeline",
    area="support",
    group_id="support",
    icon="fork",
)
SUPPORT_SPECS: tuple[ConsoleSectionSpec, ...] = (SUPPORT_BUNDLES_SPEC, SUPPORT_PIPELINE_SPEC)

# The AI group of the account: who does the LLM jobs of the account (providers) and how AI agents connect (mcp, webmcp, tokens). The mcp and webmcp pages show their examples and their exposure for the selected knowledge base.
ACCOUNT_AI_SPECS: tuple[ConsoleSectionSpec, ...] = (
    ConsoleSectionSpec(
        slug="providers",
        path="/account/providers",
        area="account",
        group_id="ai",
        icon="bolt",
    ),
    ConsoleSectionSpec(
        slug="mcp",
        path="/account/mcp",
        area="account",
        group_id="ai",
        icon="puzzle",
        theme_scoped=True,
    ),
    ConsoleSectionSpec(
        slug="webmcp",
        path="/account/webmcp",
        area="account",
        group_id="ai",
        icon="graph",
        theme_scoped=True,
    ),
)

# The laboratory (/laboratory/*, LABORATORY_DESIGN.md): the server administrator only; api.accounts_routes.laboratory renders the bodies.
LABORATORY_SPECS: tuple[ConsoleSectionSpec, ...] = (
    ConsoleSectionSpec(slug="measurements", path="/laboratory/measurements", area="laboratory", group_id="laboratory", icon="chart"),
    ConsoleSectionSpec(slug="shadows", path="/laboratory/shadows", area="laboratory", group_id="laboratory", icon="eye"),
)
LABORATORY_SPEC_BY_SLUG: dict[str, ConsoleSectionSpec] = {spec.slug: spec for spec in LABORATORY_SPECS}

ALL_ACCOUNT_SPECS: tuple[ConsoleSectionSpec, ...] = (
    *ACCOUNT_WORKSPACE_SPECS,
    *ACCOUNT_AI_SPECS,
)

# The old /settings/* paths of the pages that are now in /account/*. Each route answers with a 308 redirect and keeps the query.
LEGACY_SETTINGS_ACCOUNT_REDIRECTS: dict[str, str] = {
    "/settings/account": "/account/profile",
    "/settings/keys": "/account/providers",
    **{f"/settings/{slug}": f"/account/{slug}" for slug in ("invites", "federation", "telegram", "notifications", "backups", "mcp", "webmcp")},
    # The bundles page moved from /account/bundles (and before that /settings/bundles) to /support/bundles.
    "/settings/bundles": SUPPORT_BUNDLES_SPEC.path,
    "/account/bundles": SUPPORT_BUNDLES_SPEC.path,
}

SETTINGS_KB_SPECS: tuple[ConsoleSectionSpec, ...] = (
    ConsoleSectionSpec(
        slug="kb",
        path="/settings/kb",
        area="settings",
        group_id="kb",
        icon="folder",
    ),
)

MODERATION_KB_MANAGE_SPEC = ConsoleSectionSpec(
    slug="kb_manage",
    path="/moderation/kb",
    area="moderation",
    group_id="moderation",
    icon="check-circle",
)

MODERATION_ADMIN_KB_SPEC = ConsoleSectionSpec(
    slug="kb",
    path="/moderation/oversight",
    area="moderation",
    group_id="moderation",
    icon="folder",
)

MODERATION_ADMIN_THEMES_SPEC = ConsoleSectionSpec(
    slug="themes",
    path="/moderation/themes",
    area="moderation",
    group_id="moderation",
    icon="folder",
)

MODERATION_OWNER_SPECS: tuple[ConsoleSectionSpec, ...] = (MODERATION_KB_MANAGE_SPEC,)
MODERATION_ADMIN_SPECS: tuple[ConsoleSectionSpec, ...] = (
    MODERATION_ADMIN_KB_SPEC,
    MODERATION_ADMIN_THEMES_SPEC,
)
MODERATION_BY_PATH: dict[str, ConsoleSectionSpec] = {
    spec.path: spec for spec in (*MODERATION_OWNER_SPECS, *MODERATION_ADMIN_SPECS)
}

SETTINGS_GROUP_2_SPECS: tuple[ConsoleSectionSpec, ...] = (
    ConsoleSectionSpec(
        slug="reader",
        path="/settings/reader",
        area="settings",
        group_id="syndication",
        icon="book",
        theme_scoped=True,
    ),
    ConsoleSectionSpec(
        slug="feeds",
        path="/settings/feeds",
        area="settings",
        group_id="syndication",
        icon="broadcast",
        theme_scoped=True,
    ),
    ConsoleSectionSpec(
        slug="tags",
        path="/settings/tags",
        area="settings",
        group_id="syndication",
        icon="tag",
        theme_scoped=True,
    ),
    ConsoleSectionSpec(
        slug="rules",
        path="/settings/rules",
        area="settings",
        group_id="syndication",
        icon="bolt",
        theme_scoped=True,
    ),
    ConsoleSectionSpec(
        slug="opml",
        path="/settings/opml",
        area="settings",
        group_id="syndication",
        icon="package",
        theme_scoped=True,
    ),
)

ADMIN_SIDEBAR_GROUP_4_SPECS: tuple[ConsoleSectionSpec, ...] = (
    ConsoleSectionSpec(
        slug="server",
        path="/admin/server",
        area="admin",
        group_id="admin_server",
        icon="server",
    ),
    ConsoleSectionSpec(
        slug="federation",
        path="/admin/federation",
        area="admin",
        group_id="admin_server",
        icon="globe",
    ),
    ConsoleSectionSpec(
        slug="accounts",
        path="/admin/accounts",
        area="admin",
        group_id="admin_server",
        icon="users",
    ),
    ConsoleSectionSpec(
        slug="idp",
        path="/admin/idp",
        area="admin",
        group_id="admin_server",
        icon="id",
    ),
)

ADMIN_CONSOLE_GROUP_5_SPECS: tuple[ConsoleSectionSpec, ...] = (
    ConsoleSectionSpec(
        slug="providers",
        path="/admin/providers",
        area="admin",
        group_id="admin_system",
        icon="bolt",
    ),
    ConsoleSectionSpec(
        slug="limits",
        path="/admin/limits",
        area="admin",
        group_id="admin_system",
        icon="ruler",
    ),
    ConsoleSectionSpec(
        slug="plugins",
        path="/admin/plugins",
        area="admin",
        group_id="admin_system",
        icon="puzzle",
    ),
    ConsoleSectionSpec(
        slug="audit",
        path="/admin/audit",
        area="admin",
        group_id="admin_system",
        icon="shield",
    ),
    ConsoleSectionSpec(
        slug="mcp",
        path="/admin/mcp",
        area="admin",
        group_id="admin_system",
        icon="pulse",
    ),
    ConsoleSectionSpec(
        slug="webmcp",
        path="/admin/webmcp",
        area="admin",
        group_id="admin_system",
        icon="graph",
    ),
    ConsoleSectionSpec(
        slug="backups",
        path="/admin/backups",
        area="admin",
        group_id="admin_system",
        icon="restore",
    ),
    ConsoleSectionSpec(
        slug="storage",
        path="/admin/storage",
        area="admin",
        group_id="admin_system",
        icon="database",
    ),
    # FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md unit FNU4: the translation service of the server (api.accounts_routes.translation renders the body).
    ConsoleSectionSpec(
        slug="translation",
        path="/admin/translation",
        area="admin",
        group_id="admin_system",
        icon="globe",
    ),
    # ALIAS_CORRECTION_DESIGN.md Section 11: the graph maintenance (api.accounts_routes.graph_maintenance renders the body).
    ConsoleSectionSpec(
        slug="graph",
        path="/admin/graph",
        area="admin",
        group_id="admin_system",
        icon="wrench",
    ),
)

ALL_SETTINGS_SPECS: tuple[ConsoleSectionSpec, ...] = (
    *SETTINGS_KB_SPECS,
    *SETTINGS_GROUP_2_SPECS,
)
ALL_ADMIN_SPECS: tuple[ConsoleSectionSpec, ...] = (
    *ADMIN_SIDEBAR_GROUP_4_SPECS,
    *ADMIN_CONSOLE_GROUP_5_SPECS,
)
# The owner sections of the two areas: /account/* and /settings/*.
OWNER_SECTION_BY_PATH: dict[str, ConsoleSectionSpec] = {spec.path: spec for spec in (*ALL_ACCOUNT_SPECS, *ALL_SETTINGS_SPECS, *SUPPORT_SPECS)}
ADMIN_CONSOLE_BY_PATH: dict[str, ConsoleSectionSpec] = {
    spec.path: spec for spec in ADMIN_CONSOLE_GROUP_5_SPECS
}
ADMIN_SPEC_BY_SLUG: dict[str, ConsoleSectionSpec] = {spec.slug: spec for spec in ALL_ADMIN_SPECS}


def _is_owner(principal: Principal) -> bool:
    return principal.scope == "owner" and principal.account_id is not None


def _redirect(location: str, *, status_code: int = 302) -> Response:
    return Response(
        status_code=status_code,
        headers={
            "Location": location,
            "Cache-Control": "no-store",
            "Referrer-Policy": FORM_PAGE_REFERRER_POLICY,
        },
    )


def _append_theme_query(path: str, theme_query: str | None) -> str:
    if not theme_query:
        return path
    return f"{path}?{urlencode({'kb': theme_query})}"


def _kb_manager(ctx: AccountsContext) -> KnowledgeBaseManager:
    return kb_manager(ctx)


def _resolve_caller_theme_and_list(
    ctx: AccountsContext,
    *,
    account_id: int,
    raw_theme: str | None,
    allow_shared_fallback: bool = False,
) -> tuple[KnowledgeBaseInfo | None, list[KnowledgeBaseInfo], str | None] | None:
    """``?kb=``(번호)가 주어졌으면 호출자 계정의 지식 베이스인지 엄격히 검증한다(C1, CT23). 없으면 콘솔의 주인인 계정의 개인 지식 베이스다: ``/account/*``와 ``/settings/*``는 그 계정의 콘솔이다.

    유효하지 않거나 다른 계정의 테마면 ``None``을 돌려줘 호출자가 404를 내게 한다.
    """
    tm = _kb_manager(ctx)
    owned = tm.list_account_kbs(account_id)
    default_theme = next((t_item for t_item in owned if t_item.is_personal), owned[0] if owned else None)
    if raw_theme is not None:
        cleaned = raw_theme.strip()
        if not cleaned:
            return None
        try:
            resolved = tm.get_kb_by_reference(cleaned)
        except KnowledgeBaseNotFound:
            return None
        if resolved.account_id != account_id:
            if allow_shared_fallback and resolved.is_shared:
                return default_theme, owned, None
            return None
        return resolved, owned, cleaned
    return default_theme, owned, None


def _is_shared_kb_number(ctx: AccountsContext, number: int) -> bool:
    try:
        return _kb_manager(ctx).get_kb_by_number(number).is_shared
    except KnowledgeBaseNotFound:
        return False


def _account_context_info(ctx: AccountsContext, account_id: int) -> tuple[accounts_store.ServerMode, accounts_store.Account]:
    conn = open_db(ctx)
    try:
        store = accounts_store.AccountStore(conn)
        return store.server_mode(), store.get(account_id)
    finally:
        conn.close()


def _is_active_sidebar_spec(spec: ConsoleSectionSpec, active_path: str) -> bool:
    """Return True when the sidebar item matches the active path or a shared KB review subpage."""
    return spec.path == active_path or (spec.slug == "kb_manage" and active_path.startswith("/moderation/kb/"))


def _build_sidebar_html(
    *,
    active_path: str,
    admin_viewer: bool,
    theme_query: str | None,
    area: str = "settings",
) -> str:
    if area == "moderation":
        moderation_specs = (
            [*MODERATION_OWNER_SPECS, *MODERATION_ADMIN_SPECS]
            if admin_viewer
            else list(MODERATION_OWNER_SPECS)
        )
        groups: list[tuple[str, str, list[ConsoleSectionSpec]]] = [
            ("moderation", t("console.group.moderation"), moderation_specs),
        ]
    else:
        groups = [
            ("workspace", t("console.group.workspace"), list(ACCOUNT_WORKSPACE_SPECS)),
            ("ai", t("console.group.ai"), list(ACCOUNT_AI_SPECS)),
            ("kb", t("console.group.kb"), list(SETTINGS_KB_SPECS)),
            ("syndication", t("console.group.syndication"), list(SETTINGS_GROUP_2_SPECS)),
            ("support", t("console.group.support"), list(SUPPORT_SPECS)),
        ]
        if admin_viewer:
            groups.append(("admin_server", t("console.group.admin_server"), list(ADMIN_SIDEBAR_GROUP_4_SPECS)))
            groups.append(("admin_system", t("console.group.admin_system"), list(ADMIN_CONSOLE_GROUP_5_SPECS)))
            groups.append(("laboratory", t("console.group.laboratory"), list(LABORATORY_SPECS)))

    parts: list[str] = []
    for group_id, group_label, specs in groups:
        has_active = any(_is_active_sidebar_spec(spec, active_path) for spec in specs)
        group_cls = "console-nav-group has-active" if has_active else "console-nav-group"
        list_id = f"console-grp-{group_id}"
        parts.append(f'<div class="{group_cls}" data-nav-group="{escape(group_id)}">')
        parts.append(f'  <button type="button" class="console-nav-group-btn" data-nav-group-toggle="{escape(group_id)}" aria-expanded="true" aria-controls="{escape(list_id)}"><span class="console-nav-group-label">{escape(group_label)}</span><span class="console-nav-chev" aria-hidden="true">▾</span></button>')
        parts.append(f'  <ul id="{escape(list_id)}" class="console-nav-list" role="list">')
        for spec in specs:
            href = _append_theme_query(spec.path, theme_query) if spec.theme_scoped else spec.path
            is_cur = _is_active_sidebar_spec(spec, active_path)
            current = ' aria-current="page"' if is_cur else ""
            parts.append(f'    <li><a href="{escape(href)}" class="console-nav-link" data-nav-section="{escape(spec.slug)}"{current}>{icon_html(spec.icon)}<span>{escape(spec.nav_label)}</span></a></li>')
        if admin_viewer and group_id == "admin_system":
            parts.append(f'    <li><a href="/reference" class="console-nav-link" target="_blank" rel="noopener noreferrer">{icon_html("book")}<span>{escape(t("console.common.api_reference"))}</span></a></li>')
        parts.append("  </ul>")
        parts.append("</div>")
    return "\n      ".join(parts)


def _build_theme_selector_html(
    *,
    spec: ConsoleSectionSpec,
    owned_themes: list[KnowledgeBaseInfo],
    selected_theme: KnowledgeBaseInfo | None,
) -> str:
    if not spec.theme_scoped or not owned_themes:
        return ""
    options: list[str] = []
    selected_id = selected_theme.id if selected_theme is not None else None
    for theme in owned_themes:
        ref = ids.format_public_id(theme.number) if theme.number is not None else str(theme.id)
        sel = " selected" if theme.id == selected_id else ""
        options.append(f'<option value="{escape(ref)}"{sel}>{escape(theme.label)}</option>')
    # The same theme picker as in the application bar of the workspace (static/css/appbar.css).
    label = escape(t("nav.theme_select"))
    return (
        '<div class="theme-picker-wrap">'
        f'<label for="console-theme-select" class="sr-only">{label}</label>'
        '<div class="theme-select-control">'
        f'<select id="console-theme-select" class="theme-select" aria-label="{label}">{"".join(options)}</select>'
        '<span class="theme-caret" aria-hidden="true">▾</span>'
        "</div></div>"
    )


def _build_admin_section_body_and_extra(ctx: AccountsContext, slug: str, principal: Principal | None = None) -> tuple[str, dict[str, Any]]:
    if slug == "backups" and principal is not None:
        return feature_routes.admin_backups_body(ctx, principal=principal), {}

    if slug == "plugins":
        # docs/implementation/INGESTION.md §2.2. console_admin.js handles the switches and the dialog.
        from .plugins import admin_plugins_body

        body, extra = admin_plugins_body(ctx)
        return body, {"admin_plugins": extra}

    if slug == "graph":
        from .graph_maintenance import admin_graph_body

        return admin_graph_body(ctx)

    if slug == "storage":
        from .storage import admin_storage_body

        body, extra = admin_storage_body(ctx)
        return body, {"admin_storage": extra}

    if slug == "translation":
        from .translation import admin_translation_body

        body, extra = admin_translation_body(ctx)
        return body, {"admin_translation": extra}

    if slug == "providers":
        body = (
            console_host("admin-providers-host", loading_text=t("console.admin.providers.loading"), panel_host="admin:providers", outer_id="admin-providers-card", attrs={"aria-label": t("console.admin.providers.label")})
            + console_host("admin-providers-embed-host", outer_id="admin-providers-embed-card", attrs={"aria-label": t("console.admin.providers.label")})
        )
        return body, {}

    if slug == "kb":
        body = console_host("admin-kb-host", panel_host="admin:kb", outer_id="admin-kb-card", attrs={"aria-label": t("console.section.moderation.kb.title")})
        return body, {}

    if slug == "limits":
        body = (
            console_host("admin-limits-host", loading_text=t("console.admin.limits.loading"), panel_host="admin:limits", outer_id="admin-limits-card", attrs={"aria-label": t("console.admin.limits.label")})
            # The review of the shadow records of the same-subject source merge moved to /laboratory/shadows (LABORATORY_DESIGN.md LB3).
        )
        return body, {}

    if slug == "themes":
        # Theme judgement console (/moderation/themes): console_admin.js loads data from GET /api/admin/themes and GET /api/admin/reputations.
        body = console_host("admin-themes-host", loading_text=t("console.common.loading"), panel_host="admin:themes", outer_id="admin-themes-card", attrs={"aria-label": t("console.section.moderation.themes.title")})
        return body, {}

    if slug == "audit":
        from .console_audit_panels import admin_audit_body

        return admin_audit_body(ctx)

    if slug == "mcp":
        # The MCP call audit records are in /admin/audit (tab "mcp").
        rbac_rows = (
            f'<tr><td><code class="pref-mono">owner</code></td><td>{escape(t("console.admin.mcp.rbac_owner_design"))}</td><td>{escape(t("console.admin.mcp.rbac_owner_current"))}</td><td>{console_pill(t("console.admin.mcp.rbac_match"), tone="ok")}</td></tr>'
            f'<tr><td><code class="pref-mono">write</code></td><td>{escape(t("console.admin.mcp.rbac_write_design"))}</td><td>{escape(t("console.admin.mcp.rbac_readonly_tools"))}</td><td>{console_pill(t("console.admin.mcp.rbac_review"), tone="warn")}</td></tr>'
            f'<tr><td><code class="pref-mono">readonly</code></td><td>{escape(t("console.admin.mcp.rbac_readonly_design"))}</td><td>{escape(t("console.admin.mcp.rbac_readonly_tools"))}</td><td>{console_pill(t("console.admin.mcp.rbac_match"), tone="ok")}</td></tr>'
            f'<tr><td><code class="pref-mono">anonymous</code></td><td>{escape(t("console.admin.mcp.rbac_anonymous_design"))}</td><td>{escape(t("console.admin.mcp.rbac_anonymous_current"))}</td><td>{console_pill(t("console.admin.mcp.rbac_stricter"), tone="neutral")}</td></tr>'
        )
        rbac_card = console_card(
            escape(t("console.admin.mcp.rbac_title")),
            prototype_note("admin-mcp-rbac-table", t("console.admin.mcp.rbac_note"))
            + f'<p class="hint">{t_code("console.admin.mcp.rbac_hint", endpoint="/mcp")}</p>'
            + console_table(
                [t("console.admin.mcp.rbac_col_scope"), t("console.admin.mcp.rbac_col_design"), t("console.admin.mcp.rbac_col_current"), t("console.admin.mcp.rbac_col_result")],
                rbac_rows,
                tbody_id="pref-mcp-rbac-tbody",
            ),
            id="admin-mcp-rbac-card",
            icon="compass",
            badge_html=prototype_badge("admin-mcp-rbac-table", "static"),
            actions_html=f'<a class="pref-btn" href="/reference" target="_blank" rel="noopener noreferrer">{escape(t("console.common.api_reference"))}</a>',
            aria_label=t("console.admin.mcp.rbac_label"),
        )
        return rbac_card, {}

    if slug == "webmcp":
        # The server policy of WebMCP only. The account settings (exposure for each knowledge base, tools, confirmation) are in /account/webmcp.
        webmcp_switch_row = (
            '<div class="pref-row">'
            '<div class="pref-row-label">'
            f'<label for="admin-webmcp-enabled"><strong>{t_code("console.admin.webmcp.switch", api="document.modelContext")}</strong></label>'
            f'<span>{t_code("console.admin.webmcp.switch_desc", header="Permissions-Policy: tools=()")}</span>'
            "</div>"
            f'<input id="admin-webmcp-enabled" type="checkbox" switch checked aria-label="{escape(t("console.admin.webmcp.switch_label"))}"/>'
            "</div>"
        )
        webmcp_card = console_card(
            t_code("console.admin.webmcp.title", header="Permissions-Policy"),
            prototype_note("admin-webmcp-global-switch", t("console.admin.webmcp.note"))
            + webmcp_switch_row
            + f'<p class="hint" id="admin-webmcp-policy-hint">{t_code("console.admin.webmcp.state_hint", path="/account/webmcp")}</p>',
            id="admin-webmcp-policy-card",
            icon="graph",
            badge_html=prototype_badge("admin-webmcp-global-switch", "client_only"),
            aria_label=t("console.admin.webmcp.label"),
        )
        return webmcp_card, {}

    return (
        f'<div class="console-placeholder" data-area="admin" data-slug="{escape(slug)}">'
        f'<p class="console-desc">{t_code("console.admin.placeholder_path", path=f"/admin/{slug}")}</p>'
        "</div>"
    ), {}


# Catalog keys of the notices of /account/security?notice=. A value that is not in this map shows nothing: the value is a display hint, not an identifier.
SETTINGS_ACCOUNT_NOTICE_TEXT = {
    "password_not_saved": "console.settings.account.notice.password_not_saved",
    "already_linked": "console.settings.account.notice.already_linked",
    "identity_linked": "console.settings.account.notice.identity_linked",
    "idp_cancelled": "auth.idp.cancelled",
}


def _settings_invites_render(
    ctx: AccountsContext,
    *,
    mode: accounts_store.ServerMode,
    admin_viewer: bool,
) -> SettingsSectionRender:
    conn = open_db(ctx)
    try:
        member_invites_enabled = accounts_store.AccountStore(conn).member_invites_enabled()
    finally:
        conn.close()

    can_issue_invites = mode == "network" and (admin_viewer or member_invites_enabled)
    if mode != "network":
        issue_inner = console_notice(escape(t("console.settings.invites.single_notice")))
    elif not can_issue_invites:
        issue_inner = console_notice(escape(t("console.settings.invites.member_disabled_notice")))
    else:
        issue_inner = (
            '<form id="invites-create-form" class="console-form-row" data-invite-create-form>'
            + console_field(
                t("console.settings.invites.max_uses"),
                '<select name="max_uses" class="pref-input" style="width:90px" required><option value="1" selected>1</option><option value="3">3</option><option value="5">5</option></select>',
            )
            + console_field(
                t("console.settings.invites.expires_in"),
                (
                    '<select name="expires_in" class="pref-input" style="width:120px" required>'
                    f'<option value="1800">{escape(t("console.settings.invites.exp_30m"))}</option>'
                    f'<option value="3600">{escape(t("console.settings.invites.exp_1h"))}</option>'
                    f'<option value="21600">{escape(t("console.settings.invites.exp_6h"))}</option>'
                    f'<option value="86400">{escape(t("console.settings.invites.exp_1d"))}</option>'
                    f'<option value="604800" selected>{escape(t("console.settings.invites.exp_7d"))}</option>'
                    "</select>"
                ),
            )
            + console_field(
                t("console.settings.invites.note"),
                f'<input type="text" name="note" class="pref-input" placeholder="{escape(t("console.settings.invites.note_placeholder"))}" style="width:180px"/>',
            )
            + f'<button type="submit" class="pref-btn pref-btn-accent">{escape(t("console.settings.invites.submit"))}</button>'
            + "</form>"
        )

    issue_section = console_card(
        escape(t("console.settings.invites.issue_title")),
        f"{issue_inner}{console_result(id='invites-result', attrs={'data-invite-result': True})}",
        id="invites-issue-section",
        icon="mail",
        hint_html=escape(t("console.settings.invites.issue_hint")),
        aria_label=t("console.settings.invites.issue_label"),
    )

    if admin_viewer:
        headers = [
            t("console.settings.invites.col_code"),
            t("console.common.status"),
            t("console.settings.invites.col_usage"),
            t("console.settings.invites.col_issuer"),
            t("console.settings.invites.col_expires"),
            t("console.settings.invites.col_note"),
            t("console.settings.invites.col_joined_users"),
            t("console.common.manage"),
        ]
    else:
        headers = [
            t("console.settings.invites.col_code"),
            t("console.common.status"),
            t("console.settings.invites.col_usage"),
            t("console.settings.invites.col_expires"),
            t("console.settings.invites.col_note"),
            t("console.settings.invites.col_joined_users"),
            t("console.common.manage"),
        ]
    col_count = len(headers)

    initial_msg = t("console.settings.invites.loading") if mode == "network" else t("console.settings.invites.single_list_empty")
    list_table_html = console_table(
        headers,
        f'<tr><td colspan="{col_count}" style="color:var(--muted);text-align:center;">{escape(initial_msg)}</td></tr>',
        tbody_id="invites-tbody",
    )
    pagination_html = f'<div class="console-actions console-actions-end" id="invites-pagination" hidden><button type="button" class="pref-btn" id="invites-load-more">{escape(t("console.settings.invites.load_more"))}</button></div>'
    list_section = console_card(
        escape(t("console.settings.invites.list_title")),
        list_table_html + pagination_html,
        id="invites-list-section",
        icon="mail",
        hint_html=escape(t("console.settings.invites.list_hint")),
        aria_label=t("console.settings.invites.list_label"),
    )

    return SettingsSectionRender(
        body_html=f"{issue_section}{list_section}",
        extra_bootstrap={
            "mode": mode,
            "is_admin": admin_viewer,
            "member_invites_enabled": member_invites_enabled,
            "can_issue_invites": can_issue_invites,
        },
        extra_scripts_html='<script src="/static/js/console_invites.js" defer></script>',
    )


def _build_settings_account_section(
    ctx: AccountsContext,
    *,
    spec: ConsoleSectionSpec,
    principal: Principal,
    mode: accounts_store.ServerMode,
    account: accounts_store.Account,
    owned_themes: list[KnowledgeBaseInfo],
    notice: str | None = None,
) -> SettingsSectionRender:
    """The bodies of the ``/account/*`` sections other than ``mcp`` and ``webmcp``, and of ``/settings/kb`` and the owner moderation section (design P3-a).

    - Only existing APIs (C1): ``/api/me``, ``/api/me/password``, ``/api/auth/reauth``, ``/api/me/identities*``, ``/api/me/provider-keys*``, ``/api/invites``, ``/themes``.
    - A response for an account that is not the server administrator has no ``/admin/*`` link (invariant 3). Only the server administrator gets the ``/admin/providers`` link.
    """
    if principal.account_id is None or principal.account_id != account.id:
        raise RuntimeError("an account section requires the caller's own account principal")
    admin_viewer = is_admin(principal)
    if spec.slug == "profile":
        body, extra = _account_profile_body(ctx, account=account, admin_viewer=admin_viewer)
    elif spec.slug == "security":
        body, extra = _account_security_body(ctx, account=account, admin_viewer=admin_viewer, notice=notice)
    elif spec.slug == "invites":
        return _settings_invites_render(ctx, mode=mode, admin_viewer=admin_viewer)
    elif spec.slug == "federation":
        body, extra = settings_federation_body(ctx, account=account)
    elif spec.slug == "providers":
        body, extra = _account_providers_body(ctx, principal=principal, mode=mode, account=account, admin_viewer=admin_viewer)
    elif spec.slug == "pipeline":
        return SettingsSectionRender(
            body_html=_support_pipeline_body(ctx, account=account, admin_viewer=admin_viewer),
            extra_scripts_html='<script src="/static/js/pipeline_flow.js" defer></script>',
        )
    elif spec.slug == "kb":
        # An account has one personal knowledge base (design Section 3). The page shows its number.
        personal_num = next((ids.format_public_id(kb.number) for kb in owned_themes if kb.is_personal and kb.number is not None), "")
        return SettingsSectionRender(
            body_html=console_host("settings-kb-host", panel_host="settings:kb") + _alias_correction_host("settings-kb-alias-host", "personal") + _document_merge_host("settings-kb-doc-merge-host", "personal") + _layers_bridges_host("settings-kb-layers-host", "personal"),
            extra_bootstrap={"account": {"public_id": str(account.public_id), "display_name": account.display_name, "username": account.username}, "personal_kb_number": personal_num},
            extra_scripts_html='<script src="/static/js/console_kb.js" defer></script>' + ALIAS_CORRECTION_SCRIPT + DOCUMENT_MERGE_SCRIPT + LAYERS_BRIDGES_SCRIPT,
        )
    elif spec.slug == "kb_manage":
        return SettingsSectionRender(
            body_html=console_host("settings-kb-manage-host", panel_host="settings:kb_manage") + _alias_correction_host("settings-kb-manage-alias-host", "shared") + _document_merge_host("settings-kb-manage-doc-merge-host", "shared") + _layers_bridges_host("settings-kb-manage-layers-host", "shared"),
            extra_bootstrap={"account": {"public_id": str(account.public_id), "display_name": account.display_name, "username": account.username}},
            extra_scripts_html='<script src="/static/js/console_kb.js" defer></script>' + ALIAS_CORRECTION_SCRIPT + DOCUMENT_MERGE_SCRIPT + LAYERS_BRIDGES_SCRIPT,
        )
    elif spec.slug == "notifications":
        # The session of the page marks the devices that this browser session subscribed (PWA_NOTIFICATION_DESIGN.md PN4 rule 3).
        return SettingsSectionRender(
            body_html=notification_routes.settings_notifications_body(ctx, account=account, session_ref=principal.credential_id if principal.channel == "cookie" else None),
            extra_bootstrap={},
            extra_scripts_html='<script src="/static/js/console_notifications.js" defer></script>',
        )
    elif spec.slug in FEATURE_SETTINGS_SLUGS:
        if spec.slug == "telegram":
            body = feature_routes.settings_telegram_body(ctx, account=account)
        elif spec.slug == "bundles":
            body = feature_routes.settings_bundles_body(ctx, account=account, owned_themes=owned_themes, admin_viewer=admin_viewer)
        else:
            body = feature_routes.settings_backups_body(ctx, account=account)
        return SettingsSectionRender(
            body_html=body,
            extra_bootstrap={},
            extra_scripts_html='<script src="/static/js/console_features.js" defer></script>',
        )
    else:
        raise KeyError(spec.slug)
    return SettingsSectionRender(
        body_html=f'<div class="settings-group1" data-settings-section="{escape(spec.slug)}">{body}</div>',
        extra_bootstrap={"settings_account": extra},
        extra_scripts_html='<script src="/static/js/console_account.js" defer></script>' + ('<script src="/static/js/console_languages.js" defer></script><script src="/static/js/console_time_zone.js" defer></script>' if spec.slug == "profile" else ""),
    )


# The client panel of the alias correction cases (ALIAS_CORRECTION_DESIGN.md Section 11.4): /admin/graph, the card "별칭 교정" of /settings/kb, and the review page of a shared knowledge base (the entry address of the notification of an automatic correction).
ALIAS_CORRECTION_SCRIPT = '<script src="/static/js/console_alias_correction.js" defer></script>'
# The client panel of document merge proposals and merges (DOCUMENT_MERGE_AND_SPLIT_DESIGN.md Section 11): /settings/kb and /moderation/kb/{number}.
DOCUMENT_MERGE_SCRIPT = '<script src="/static/js/console_document_merge.js" defer></script>'
# The client panel of cross-layer theme subscriptions and bridges: /settings/kb and /moderation/kb/{number}.
LAYERS_BRIDGES_SCRIPT = '<script src="/static/js/console_layers.js" defer></script>'


def _alias_correction_host(host_id: str, scope: str) -> str:
    """The host of the alias correction panel. ``scope``: ``personal`` (the personal knowledge base of the account) or ``shared`` (the knowledge base of the review page). The panel hides the host when the account has no capability ``maintain`` there.

    The host starts in a hidden park: ``console_kb.js`` moves it into one tab (the tab of the personal knowledge base of ``/settings/kb``, the settings tab of ``/moderation/kb/{n}``, design Section 11.1) and back to the park before each new draw of the tabs."""
    return f'<div data-ac-park="{escape(host_id)}" hidden>' + console_host(host_id, loading_text=t("console.common.loading"), attrs={"data-console-host": "alias-correction", "data-ac-scope": scope, "aria-label": t("console.ac.card_title")}) + "</div>"


def _document_merge_host(host_id: str, scope: str) -> str:
    """The host of the document merge panel. ``scope``: ``personal`` (the personal knowledge base of the account) or ``shared`` (the shared knowledge base of the moderation page). The panel hides the host when the account lacks the ``document_merge`` capability there.

    The host starts in a hidden park: ``console_kb.js`` moves it into the personal tab of ``/settings/kb`` or the ``merge`` tab of ``/moderation/kb/{n}``, and moves it back to the park before each redraw."""
    return f'<div data-dm-park="{escape(host_id)}" hidden>' + console_host(host_id, loading_text=t("console.common.loading"), attrs={"data-console-host": "document-merge", "data-dm-scope": scope, "aria-label": t("console.doc_merge.card_title")}) + "</div>"


def _layers_bridges_host(host_id: str, scope: str) -> str:
    """The host of the cross-layer subscriptions and bridges panel. ``scope``: ``personal`` or ``shared``.

    The host starts in a hidden park: ``console_kb.js`` moves it into the layers tab of ``/settings/kb`` or ``/moderation/kb/{n}``, and moves it back to the park before each redraw."""
    return f'<div data-layers-park="{escape(host_id)}" hidden>' + console_host(host_id, loading_text=t("console.common.loading"), attrs={"data-console-host": "layers-bridges", "data-layers-scope": scope, "aria-label": t("console.js.kb.tab_layers")}) + "</div>"


def _settings_format_bytes(value: int) -> str:
    if value < 1024:
        return f"{value} B"
    if value < 1024 * 1024:
        return f"{value / 1024:.1f} KB"
    return f"{value / (1024 * 1024):.1f} MB"


def _settings_account_usage(ctx: AccountsContext, account_id: int) -> dict[str, Any]:
    """호출자 계정의 자원 사용량과 서버 등급. 다른 계정 행은 읽지 않는다."""
    conn = open_db(ctx)
    try:
        tier = server_tier_mod.load_server_tier(conn)
        documents = server_tier_mod.account_document_count(conn, account_id)
        storage_bytes = server_tier_mod.account_storage_bytes(conn, account_id)
    finally:
        conn.close()
    auth = open_auth_db(ctx)
    try:
        usage = usage_ledger.get_usage(auth, account_id=account_id)
    finally:
        auth.close()
    return {
        "tier": tier,
        "documents": documents,
        "storage_bytes": storage_bytes,
        "period": usage.period,
        "tokens_total": usage.tokens_total,
        "daily_day": usage.daily_day,
        "daily_ingests": usage.daily_ingests,
    }


def _usage_reset_html(reset_at: float) -> str:
    """The next reset of a day or month limit (TIME_AND_LOG_UNIFICATION_DESIGN.md U9): the stored day stays the UTC day, and the browser shows the reset instant in the zone of the account."""
    return f'<small data-usage-reset>{interpolate(escape(t("console.usage.resets")), {"time": time_html(reset_at)})}</small>'


def _next_utc_day_start(now: float) -> float:
    return (int(now) // 86400 + 1) * 86400.0


def _next_utc_month_start(now: float) -> float:
    current = datetime.fromtimestamp(now, tz=timezone.utc)
    year, month = (current.year + 1, 1) if current.month == 12 else (current.year, current.month + 1)
    return datetime(year, month, 1, tzinfo=timezone.utc).timestamp()


def _settings_usage_stats_html(usage: dict[str, Any], *, admin_viewer: bool, include_tokens: bool = False) -> str:
    tier: ServerTier = usage["tier"]
    now = time.time()
    month_reset = _usage_reset_html(_next_utc_month_start(now))
    if admin_viewer:
        stats: tuple[tuple[str, str, str, str], ...] = (
            ("documents", f"{usage['documents']:,}", t("console.usage.documents_own"), ""),
            ("storage", _settings_format_bytes(usage["storage_bytes"]), t("console.usage.storage_own"), ""),
        )
        if include_tokens:
            stats += (("tokens", f"{usage['tokens_total']:,}", t("console.usage.tokens_own", period=usage["period"]), month_reset),)
    else:
        stats = (
            ("documents", f"{usage['documents']:,} / {tier.max_documents:,}", t("console.usage.documents"), ""),
            ("storage", f"{_settings_format_bytes(usage['storage_bytes'])} / {tier.storage_mb:,} MB", t("console.usage.storage"), ""),
            ("tokens", f"{usage['tokens_total']:,} / {tier.monthly_tokens:,}", t("console.usage.tokens", period=usage['period']), month_reset),
            ("ingests", f"{usage['daily_ingests']:,} / {tier.daily_ingests:,}", t("console.usage.ingests", day=usage['daily_day']), _usage_reset_html(_next_utc_day_start(now))),
        )
    return "".join(
        f'<div class="pref-stat" data-usage-stat="{escape(key)}"><b>{escape(value)}</b><span>{escape(label)}</span>{reset_html}</div>'
        for key, value, label, reset_html in stats
    )


def _account_has_reauth_idp(ctx: AccountsContext, account_id: int) -> bool:
    """True when the account can do step-up through a linked IdP (an enabled `oidc` IdP entry serves one of its links)."""
    auth = open_auth_db(ctx)
    try:
        return bool(reauth_options(auth, ctx.data_dir or ctx.auth_db_file.parent.parent, account_id)["idps"])
    finally:
        auth.close()


def _settings_reauth_form_html(*, has_password: bool, has_idp: bool, form_id: str) -> str:
    if not has_password:
        hint_key = "console.reauth.idp_hint" if has_idp else "console.reauth.no_password_hint"
        return console_card(
            escape(t("console.reauth.submit")),
            REAUTH_IDPS_SLOT_HTML,
            id=form_id,
            icon="lock",
            # With a linked IdP the buttons below confirm the identity. With no password and no IdP only a new sign-in does.
            hint_html=escape(t(hint_key)),
            aria_label=t("console.reauth.submit"),
            attrs={"data-settings-reauth": "none"},
        )
    body = (
        console_field(t("console.settings.account.current_password"), '<input name="password" type="password" class="pref-input" required autocomplete="current-password"/>')
        + console_actions(f'<button type="submit" class="pref-btn pref-btn-accent">{escape(t("console.reauth.submit"))}</button>')
        + console_result(attrs={"data-settings-result": True})
        + REAUTH_IDPS_SLOT_HTML
    )
    return console_form_card(
        escape(t("console.reauth.form_title")),
        body,
        id=form_id,
        icon="lock",
        hint_html=escape(t("console.reauth.form_hint")),
        aria_label=t("console.reauth.submit"),
        attrs={"data-settings-form": "reauth"},
    )


def _settings_enabled_idp_providers(ctx: AccountsContext) -> list[auth_db.IdpProviderMeta]:
    data_dir = ctx.data_dir or ctx.auth_db_file.parent.parent
    return [p for p in auth_db.load_idp_providers(data_dir, include_secrets=False) if p.enabled]


def _account_has_password(ctx: AccountsContext, account_id: int) -> bool:
    """Return True when the account has a usable local password."""
    auth = open_auth_db(ctx)
    try:
        return auth_db.usable_password(auth, ctx.data_dir or ctx.auth_db_file.parent.parent, account_id)
    finally:
        auth.close()


def _account_managing_idp_name(ctx: AccountsContext, account_id: int) -> str | None:
    """Return the managing IdP display name when a trusted IdP manages this account."""
    auth = open_auth_db(ctx)
    try:
        entry = auth_db.managing_idp_entry(auth, ctx.data_dir or ctx.auth_db_file.parent.parent, account_id)
    finally:
        auth.close()
    return entry.display_name if entry is not None else None


def _account_email_record(ctx: AccountsContext, account_id: int) -> Any | None:
    """Return the stored account email record for ``account_id`` when supported by ``auth_db``."""
    get_email_fn = getattr(auth_db, "get_account_email", None)
    if get_email_fn is None:
        return None
    auth = open_auth_db(ctx)
    try:
        return get_email_fn(auth, account_id)
    finally:
        auth.close()


def _account_profile_body(
    ctx: AccountsContext,
    *,
    account: accounts_store.Account,
    admin_viewer: bool,
) -> tuple[str, dict[str, Any]]:
    """The body of ``/account/profile``: the data of the account that other persons see (USERNAME, display name, the public switches), the languages, and the quota."""
    has_password = _account_has_password(ctx, account.id)
    has_reauth_idp = _account_has_reauth_idp(ctx, account.id)
    reauth_mode = "password" if has_password else ("idp" if has_reauth_idp else "session")
    usage = _settings_account_usage(ctx, account.id)
    email_record = _account_email_record(ctx, account.id)
    email_val = str(email_record.email) if email_record is not None else ""
    if email_val:
        email_value_html = f'<span data-account-email-value>{escape(email_val)}</span>'
    else:
        email_value_html = f'<span data-account-email-value>{escape(t("console.settings.account.email_unset"))}</span>'

    # Rule S9 is withdrawn (KNOWLEDGE_FEDERATION_DESIGN.md Section 15 rule 4): the USERNAME and profile_public rows are in both server modes.
    info_rows: list[dict[str, Any]] = [
        {"label": t("console.settings.account.field.number"), "value": str(account.public_id), "attrs": {"data-account-field": "public_id"}},
        {"label": "USERNAME", "value": f"@{account.username}" if account.username else t("console.settings.account.username_unset"), "attrs": {"data-account-field": "username"}},
        {"label": t("console.settings.account.email"), "value_html": email_value_html, "attrs": {"data-account-field": "email"}},
        {"label": t("console.settings.account.display_name"), "value": account.display_name, "attrs": {"data-account-field": "display_name"}},
        {"label": t("console.settings.account.summary"), "value": account.summary or t("console.settings.account.summary_unset"), "attrs": {"data-account-field": "summary"}},
        {"label": t("console.settings.account.field.role"), "value": account_role_text(account.role), "attrs": {"data-account-field": "role"}},
        {"label": t("console.common.status"), "value": account_status_text(account.status), "attrs": {"data-account-field": "status"}},
        {"label": t("console.settings.account.profile_public"), "value": t("console.settings.account.profile_public_on") if account.profile_public else t("console.settings.account.profile_public_off"), "attrs": {"data-account-field": "profile_public"}},
    ]
    info_html = console_kv(info_rows)
    # The switch needs no confirmation of identity (FEDERATION_GO_LIVE_DESIGN.md decision GD6). The account is a federation actor in the two states; a private profile makes its content private (decision GD5).
    profile_toggle_attrs: dict[str, Any] = {"data-settings-toggle": "profile-public"}
    if account.profile_public:
        profile_toggle_attrs["checked"] = True
    profile_toggle_attrs["aria-label"] = t("console.settings.account.profile_public_label")
    federation_hint_html = f'<p class="hint" data-federation-hint>{escape(t("console.settings.account.federation_hint"))}</p>'
    profile_toggle_html = (
        console_toggle_row(t("console.settings.account.profile_public"), "pref-profile-public", checked=False, attrs=profile_toggle_attrs)
        + federation_hint_html
        + console_result(attrs={"data-settings-result": True})
    )
    indexable_toggle_html = (
        '<div data-profile-indexable>'
        + console_toggle_row(
            t("console.settings.account.indexable"),
            "pref-profile-indexable",
            desc_html=escape(t("console.settings.account.indexable_hint")),
            checked=bool(getattr(account, "indexable", True)),
            attrs={"data-settings-toggle": "indexable", "aria-label": t("console.settings.account.indexable")},
        )
        + console_notice(escape(t("console.settings.account.indexable_notice")), tone="info")
        + console_result(attrs={"data-settings-result": True})
        + "</div>"
    )
    # Schema v37: the sources of the documents of the personal knowledge base for other readers. Both modes: in single mode other readers can read the knowledge base of the admin too.
    source_toggle_html = (
        '<div data-source-public>'
        + console_toggle_row(
            t("console.settings.account.source_public"),
            "pref-personal-source-public",
            checked=bool(account.personal_source_public),
            attrs={"data-settings-toggle": "personal-source-public", "aria-label": t("console.settings.account.source_public")},
        )
        + f'<p class="hint" data-source-public-hint>{escape(t("console.settings.account.source_public_hint"))}</p>'
        + console_result(attrs={"data-settings-result": True})
        + "</div>"
    )

    quota_hint = (
        f"{escape(t('console.settings.account.quota_hint_admin'))}"
        if admin_viewer
        else t("console.settings.account.quota_hint")
    )

    username_form_html = ""
    if account.username:
        username_body = (
            console_field(
                t("auth.field.username"),
                f'<input name="username" type="text" class="pref-input" value="{escape(account.username)}" minlength="3" maxlength="30" pattern="[A-Za-z][A-Za-z0-9_]{{2,29}}" required autocomplete="username" autocapitalize="none" spellcheck="false"/>',
            )
            + f'<p class="hint">{escape(t("console.settings.account.username_rules"))}</p>'
            + f'<p class="hint">{escape(t("console.settings.account.username_hold_hint"))}</p>'
            + f'<p class="hint">{escape(t("console.settings.account.username_federation_hint"))}</p>'
            + console_actions(f'<button type="submit" class="pref-btn pref-btn-accent">{escape(t("common.action.save"))}</button>')
            + console_result(attrs={"data-settings-result": True})
        )
        username_form_html = console_form_card(
            escape(t("console.settings.account.username_title")),
            username_body,
            id="settings-username",
            icon="id",
            aria_label=t("console.settings.account.username_title"),
            # The step-up dialog of the USERNAME change opens when the account has a password ("password") or a linked IdP ("idp"). With neither, only a new sign-in confirms the identity ("session").
            attrs={"data-settings-form": "username", "data-reauth-mode": reauth_mode},
        )

    email_body = (
        console_field(
            t("console.settings.account.email"),
            f'<input name="email" type="email" class="pref-input" value="{escape(email_val)}" maxlength="254" required autocomplete="email" autocapitalize="none" spellcheck="false"/>',
        )
        + f'<p class="hint">{escape(t("console.settings.account.email_hint"))}</p>'
        + console_actions(f'<button type="submit" class="pref-btn pref-btn-accent">{escape(t("common.action.save"))}</button>')
        + console_result(attrs={"data-settings-result": True})
    )
    email_form_html = console_form_card(
        escape(t("console.settings.account.email_title")),
        email_body,
        id="settings-email",
        icon="mail",
        aria_label=t("console.settings.account.email_title"),
        attrs={"data-settings-form": "email", "data-reauth-mode": reauth_mode},
    )

    display_name_body = (
        console_field(t("console.settings.account.display_name"), f'<input name="display_name" type="text" class="pref-input" value="{escape(account.display_name)}" maxlength="64" autocomplete="name"/>')
        + console_actions(f'<button type="submit" class="pref-btn pref-btn-accent">{escape(t("common.action.save"))}</button>')
        + console_result(attrs={"data-settings-result": True})
    )
    summary_body = (
        console_field(t("console.settings.account.summary"), f'<textarea name="summary" class="pref-input" rows="3" maxlength="500" placeholder="{escape(t("console.settings.account.summary_placeholder"))}">{escape(account.summary)}</textarea>')
        + f'<p class="hint">{escape(t("console.settings.account.summary_hint"))}</p>'
        + console_actions(f'<button type="submit" class="pref-btn pref-btn-accent">{escape(t("common.action.save"))}</button>')
        + console_result(attrs={"data-settings-result": True})
    )
    profile_media_body = (
        '<div class="console-profile-media-grid">'
        '<div class="console-profile-media-block">'
        f'<strong>{escape(t("console.settings.account.avatar_title"))}</strong>'
        f'<p class="hint">{escape(t("console.settings.account.avatar_hint"))}</p>'
        '<img class="console-avatar-preview" data-profile-avatar-img alt="" hidden/>'
        + console_field(
            t("console.settings.account.avatar_file_label"),
            '<input id="pref-profile-avatar-file" type="file" class="pref-input" accept="image/png,image/jpeg,image/webp,image/gif,image/avif,image/heic,image/heif,.avif,.heic,.heif" data-profile-avatar-file/>',
            for_id="pref-profile-avatar-file",
        )
        + console_actions(
            f'<button type="button" class="pref-btn pref-btn-accent" data-profile-avatar-upload>{escape(t("console.settings.account.avatar_upload"))}</button>'
            f'<button type="button" class="pref-btn pref-btn-danger" data-profile-avatar-remove hidden>{escape(t("console.settings.account.avatar_remove"))}</button>'
        )
        + "</div>"
        '<div class="console-profile-media-block">'
        f'<strong>{escape(t("console.settings.account.header_title"))}</strong>'
        f'<p class="hint">{escape(t("console.settings.account.header_hint"))}</p>'
        '<img class="console-header-preview" data-profile-header-img alt="" hidden/>'
        + console_field(
            t("console.settings.account.header_file_label"),
            '<input id="pref-profile-header-file" type="file" class="pref-input" accept="image/png,image/jpeg,image/webp,image/gif,image/avif,image/heic,image/heif,.avif,.heic,.heif" data-profile-header-file/>',
            for_id="pref-profile-header-file",
        )
        + console_actions(
            f'<button type="button" class="pref-btn pref-btn-accent" data-profile-header-upload>{escape(t("console.settings.account.header_upload"))}</button>'
            f'<button type="button" class="pref-btn pref-btn-danger" data-profile-header-remove hidden>{escape(t("console.settings.account.header_remove"))}</button>'
        )
        + "</div>"
        "</div>"
        + console_result(attrs={"data-settings-result": True})
    )
    profile_fields_body = (
        f'<p class="hint">{escape(t("console.settings.account.fields_hint"))}</p>'
        '<div class="console-profile-fields-list" data-profile-fields-list></div>'
        + console_actions(
            f'<button type="button" class="pref-btn" data-profile-field-add>{escape(t("console.settings.account.fields_add"))}</button>'
            f'<button type="submit" class="pref-btn pref-btn-accent">{escape(t("common.action.save"))}</button>'
        )
        + console_result(attrs={"data-settings-result": True})
    )
    body = (
        console_card(
            escape(t("console.settings.account.info_title")),
            info_html + profile_toggle_html + indexable_toggle_html + source_toggle_html,
            id="settings-account-info",
            icon="id",
            aria_label=t("console.settings.account.info_title"),
        )
        + username_form_html
        + email_form_html
        + console_form_card(
            escape(t("console.settings.account.display_name")),
            display_name_body,
            id="settings-display-name",
            icon="tag",
            aria_label=t("console.settings.account.display_name"),
            attrs={"data-settings-form": "display-name"},
        )
        + console_form_card(
            escape(t("console.settings.account.summary")),
            summary_body,
            id="settings-summary",
            icon="edit",
            aria_label=t("console.settings.account.summary"),
            attrs={"data-settings-form": "summary"},
        )
        + console_card(
            escape(t("console.settings.account.media_title")),
            profile_media_body,
            id="settings-profile-media",
            icon="image",
            split=False,
            aria_label=t("console.settings.account.media_title"),
            attrs={"data-profile-media": True},
        )
        + console_form_card(
            escape(t("console.settings.account.fields_title")),
            profile_fields_body,
            id="settings-profile-fields",
            icon="link",
            split=False,
            aria_label=t("console.settings.account.fields_title"),
            attrs={"data-settings-form": "profile-fields"},
        )
        + _settings_languages_html(account)
        + _settings_translation_html(ctx, account)
        + _settings_time_zone_html(account)
        + _settings_entity_language_html(account)
        + console_card(
            escape(t("console.settings.account.quota_title")),
            console_stat_row(_settings_usage_stats_html(usage, admin_viewer=admin_viewer), attrs={"data-usage-stats": True}),
            id="settings-quota",
            icon="ruler",
            hint_html=escape(quota_hint),
            aria_label=t("console.settings.account.quota_title"),
        )
    )
    return body, {"has_password": has_password}


def _account_security_body(
    ctx: AccountsContext,
    *,
    account: accounts_store.Account,
    admin_viewer: bool,
    notice: str | None = None,
) -> tuple[str, dict[str, Any]]:
    """The body of ``/account/security``: the password, the confirmation of identity, the linked login identities, and the deletion of the account. The export of the data (data bundles) is on ``/support/bundles``."""
    has_password = _account_has_password(ctx, account.id)
    has_reauth_idp = _account_has_reauth_idp(ctx, account.id)
    managing_idp_name = _account_managing_idp_name(ctx, account.id)
    providers = _settings_enabled_idp_providers(ctx)

    password_state_label = t("console.settings.account.password_set") if has_password else t("console.settings.account.password_unset")
    password_state_html = console_kv(
        [{"label": t("console.settings.account.password"), "value": password_state_label, "attrs": {"data-account-field": "password"}}]
    )
    if has_password:
        current_pw_html = console_field(t("console.settings.account.current_password"), '<input name="current_password" type="password" class="pref-input" required autocomplete="current-password"/>')
    else:
        current_pw_html = f'<p class="hint">{escape(t("console.settings.account.no_password_hint"))}</p>'
    min_len = auth_db.MIN_PASSWORD_LENGTH

    provider_buttons = "".join(
        f'<button type="button" class="pref-btn" data-identity-link="{escape(p.id)}">+ {escape(t("console.settings.account.identity_link", name=p.display_name))}</button>'
        for p in providers
    )
    link_html = (
        f'<div class="console-actions" data-identity-link-list>{provider_buttons}</div>'
        if provider_buttons
        else f'<p class="hint" data-identity-link-empty>{escape(t("console.settings.account.identity_link_empty"))}</p>'
    )

    if admin_viewer:
        lifecycle_html = f'<p class="hint" data-lifecycle="admin">{escape(t("console.settings.account.lifecycle_admin"))}</p>'
    elif account.status == "deleting":
        lifecycle_html = console_notice(
            interpolate(escape(t("console.settings.account.lifecycle_deleting")), {"when": format_ts_html(account.delete_after)}),
            tone="warn",
            attrs={"data-lifecycle": "deleting"},
        )
    else:
        lifecycle_html = (
            f'<p class="hint" data-lifecycle="member">{escape(t("console.settings.account.lifecycle_member"))}</p>'
            f'<p class="hint">{escape(t("console.settings.account.lifecycle_member_hint"))}</p>'
        )

    notice_key = SETTINGS_ACCOUNT_NOTICE_TEXT.get(notice or "")
    notice_text = t(notice_key) if notice_key else ""
    notice_html = console_notice(escape(notice_text), attrs={"data-account-notice": notice or "", "role": "status"}) if notice_text else ""

    password_body = (
        password_state_html
        + current_pw_html
        + console_field(t("console.settings.account.new_password"), f'<input name="new_password" type="password" class="pref-input" required minlength="{min_len}" autocomplete="new-password"/>')
        + console_field(t("console.settings.account.new_password_confirm"), f'<input name="new_password_confirm" type="password" class="pref-input" required minlength="{min_len}" autocomplete="new-password"/>')
        + f'<p class="hint">{escape(t("console.settings.account.password_rules", min=min_len))}</p>'
        + console_actions(f'<button type="submit" class="pref-btn pref-btn-accent">{escape(t("common.action.save"))}</button>')
        + console_result(attrs={"data-settings-result": True})
    )
    identities_table_html = (
        '<div class="pref-table-wrap"><table class="pref-table">'
        f"<thead><tr><th>{escape(t('console.settings.account.identities_col_provider'))}</th><th>{escape(t('console.settings.account.identities_col_linked'))}</th><th>{escape(t('console.settings.account.identities_col_last_login'))}</th><th></th></tr></thead>"
        f'<tbody data-identities-tbody><tr><td colspan="4" style="color:var(--muted);text-align:center;">{escape(t("console.settings.account.identities_loading"))}</td></tr></tbody>'
        "</table></div>"
    )
    password_form_attrs: dict[str, Any] = {"data-settings-form": "password", "data-has-password": "1" if has_password else "0"}
    body = (
        f"{notice_html}"
        + _settings_reauth_form_html(has_password=has_password, has_idp=has_reauth_idp, form_id="settings-account-reauth")
        + (
            # An account that an external IdP manages has no editable password form (XD4).
            console_card(
                escape(t("console.settings.account.password")),
                console_notice(escape(t("console.settings.account.managed_by_idp", idp=managing_idp_name)), attrs={"data-account-managed": True}),
                id="settings-password",
                icon="key",
                aria_label=t("console.settings.account.password"),
            )
            if managing_idp_name is not None
            else console_form_card(
                escape(t("console.settings.account.password_change") if has_password else t("console.settings.account.password_setup")),
                password_body,
                id="settings-password",
                icon="key",
                aria_label=t("console.settings.account.password"),
                attrs=password_form_attrs,
            )
        )
        + console_card(
            escape(t("console.settings.account.identities_title")),
            identities_table_html + link_html + console_result(attrs={"data-settings-result": True}),
            id="settings-identities",
            icon="link",
            hint_html=escape(t("console.settings.account.identities_hint")),
            aria_label=t("console.settings.account.identities_label"),
            attrs={"data-settings-identities": True},
        )
        + console_card(
            escape(t("console.settings.account.lifecycle_title")),
            lifecycle_html,
            id="settings-account-lifecycle",
            icon="trash",
            aria_label=t("console.settings.account.lifecycle_title"),
        )
    )
    extra = {
        "has_password": has_password,
        "managed_by_idp": managing_idp_name,
        "identity_providers": [{"id": p.id, "display_name": p.display_name, "type": p.type} for p in providers],
    }
    return body, extra


def _language_list_labels(prefix: str) -> dict[str, str]:
    """The plain text of a language list form (``console_language_list``) from the catalog keys ``<prefix>.*`` and ``console.languages.*``."""
    labels = {name: t(f"console.languages.{name}") for name in ("position", "up", "down", "remove", "add", "input")}
    labels["save"] = t(f"{prefix}.save")
    labels["follow"] = t(f"{prefix}.follow")
    return labels


def _settings_languages_html(account: accounts_store.Account) -> str:
    """The card "Preferred languages" ``#settings-languages`` (ACCOUNT_PREFERRED_LANGUAGES_DESIGN.md): the list that applies, its state (the server default language or an own list), and its editor. ``console_languages.js`` saves it with ``PATCH /api/me`` and loads the page again (the interface language can change)."""
    follows = account.preferred_languages is None
    if not follows:
        state_key, state_value = "console.account.languages.state_own", "own"
    elif account.languages:
        state_key, state_value = "console.account.languages.state_follow", "server"
    else:
        state_key, state_value = "console.account.languages.state_none", "none"
    state = console_pill(t(state_key), tone="neutral", attrs={"data-languages-state": state_value})
    none_hint = f'<p class="hint" data-languages-none>{escape(t("console.account.languages.none_hint"))}</p>' if state_value == "none" else ""
    body = none_hint + console_language_list(
        account.languages or (ALWAYS_LANGUAGE,),
        list_id="settings-languages-list",
        endpoint="/api/me",
        method="PATCH",
        field="preferred_languages",
        labels=_language_list_labels("console.account.languages"),
        follow=not follows,
        reload_on_save=True,
    )
    return console_card(escape(t("console.account.languages.title")), body, id="settings-languages", icon="globe", badge_html=state, hint_html=escape(t("console.account.languages.hint")), split=False, aria_label=t("console.account.languages.title"))


def _settings_translation_html(ctx: AccountsContext, account: accounts_store.Account) -> str:
    """The card "Translation" ``#settings-translation`` (FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md unit FNU4): the automatic translation of the account, the target language (the first preferred language), and the service of the server. ``console_account.js`` saves the selection with ``PUT /api/translations/preference``."""
    from ...store import translation_settings
    from ...store import translations as translations_store

    conn = open_db(ctx, readonly=True)
    try:
        provider = translation_settings.selected_provider(conn)
    finally:
        conn.close()
    client = open_client_db(ctx)
    try:
        mode = translations_store.auto_mode(client, account.id)
    finally:
        client.close()
    target = (account.languages or (str(get_locale() or getattr(ctx.settings, "ui_lang", "") or ALWAYS_LANGUAGE),))[0]
    options = "".join(f'<option value="{name}"{" selected" if name == mode else ""}>{escape(t(f"console.settings.translation.auto.{name}"))}</option>' for name in translations_store.AUTO_MODES)
    select = f'<select id="pref-translation-auto" class="pref-input" data-translation-auto data-translation-saved="{escape(mode)}">{options}</select>'
    service_text = t("console.settings.translation.unavailable") if provider is None else t("console.settings.translation.provider", provider=t(f"console.translation.provider.{provider}"))
    body = (
        console_field(t("console.settings.translation.auto.label"), select, for_id="pref-translation-auto", hint_html=escape(t("console.settings.translation.target", language=target)))
        + f'<p class="hint" data-translation-service="{escape(provider or "none")}">{escape(service_text)}</p>'
        + console_result(attrs={"data-settings-result": True})
    )
    return console_card(escape(t("console.settings.translation.title")), body, id="settings-translation", icon="globe", hint_html=escape(t("console.settings.translation.hint")), split=False, aria_label=t("console.settings.translation.title"))


def _settings_time_zone_html(account: accounts_store.Account) -> str:
    """The card "Time zone" ``#settings-time-zone`` (TIME_AND_LOG_UNIFICATION_DESIGN.md Section 3.7): the switch "Automatic", the zone that applies now with its offset, and (switch off) one search field over the IANA names of the browser with a list. ``console_time_zone.js`` fills the list from ``Intl.supportedValuesOf("timeZone")`` and saves with ``PATCH /api/me`` (``time_zone``: a name, or null for automatic)."""
    automatic = account.time_zone is None
    current = account.time_zone or account.time_zone_seen
    current_html = f'<span data-time-zone-current>{escape(current or t("console.account.time_zone.unknown"))}</span>'
    search_input = f'<input id="pref-time-zone-search" type="search" class="pref-input" data-time-zone-search autocomplete="off" spellcheck="false" maxlength="64" aria-controls="pref-time-zone-list" value="{escape(account.time_zone or "")}">'
    zone_list = f'<select id="pref-time-zone-list" class="pref-input" size="8" data-time-zone-list aria-label="{escape(t("console.account.time_zone.list"))}"></select>'
    picker_hidden = " hidden" if automatic else ""
    body = (
        console_toggle_row(
            t("console.account.time_zone.automatic"),
            "pref-time-zone-auto",
            desc_html=interpolate(escape(t("console.account.time_zone.current")), {"zone": current_html}),
            checked=automatic,
            attrs={"data-time-zone-auto": True},
        )
        + f'<div class="console-form-row" data-time-zone-picker{picker_hidden}>'
        + console_field(t("console.account.time_zone.search"), search_input, for_id="pref-time-zone-search")
        + zone_list
        + "</div>"
        + console_actions(f'<button type="button" class="pref-btn pref-btn-accent" data-time-zone-save>{escape(t("console.account.time_zone.save"))}</button>')
        + console_result(attrs={"data-time-zone-result": True})
    )
    return console_card(
        escape(t("console.account.time_zone.title")),
        body,
        id="settings-time-zone",
        icon="clock",
        hint_html=escape(t("console.account.time_zone.hint")),
        aria_label=t("console.account.time_zone.title"),
        attrs={"data-time-zone-selected": account.time_zone or ""},
    )


def _settings_entity_language_html(account: accounts_store.Account) -> str:
    """The entity language selector ``#pref-account-entity-language`` (ontology.label_language). The empty value shows the stored main labels. ``console_account.js`` sends the change with ``PATCH /api/me``."""
    label = t("console.account.entity_language_label")
    options = f'<option value=""{"" if account.entity_language else " selected"}>{escape(t("console.account.entity_language_none"))}</option>' + "".join(
        f'<option value="{code}"{" selected" if account.entity_language == code else ""}>{escape(t(f"entity_language.name.{code}"))}</option>' for code in ENTITY_LANGUAGES
    )
    body = (
        console_field(label, f'<select id="pref-account-entity-language" class="pref-input" data-settings-entity-language>{options}</select>', for_id="pref-account-entity-language")
        + f'<p class="hint">{escape(t("console.account.entity_language_hint"))}</p>'
        + console_result(attrs={"data-settings-result": True})
    )
    return console_card(escape(t("console.account.entity_language_title")), body, id="settings-entity-language", icon="globe", aria_label=label)


def _current_settings(ctx: AccountsContext) -> Any:
    """The settings of the app with the current ``providers.json`` (a save on /admin/providers changes it while the app runs), or None for a test double without settings."""
    base = ctx.current_settings()
    if base is None or not hasattr(base, "model_copy"):
        return None
    from ...core.provider_manager import ProviderManager

    from ...accounts.languages import with_server_languages

    try:
        pm = ProviderManager(data_dir=ctx.data_dir or ctx.db_file.parent, auto_migrate=False)
        return with_server_languages(base.model_copy(update=pm.get_settings_dict()))
    except Exception:  # noqa: BLE001 — an unreadable providers.json: the view shows the settings of the app start
        return with_server_languages(base)


def _account_provider_view(ctx: AccountsContext, account: accounts_store.Account) -> dict[str, Any] | None:
    """What applies to the jobs of the account (``accounts.provider_view``), or None when the app has no settings (test double)."""
    from ...accounts.provider_view import describe_account_providers

    settings = _current_settings(ctx)
    if settings is None:
        return None
    kb_embed = None
    try:
        kb_embed = _kb_manager(ctx).personal_kb_for(account.id).embed_model or None
    except Exception:  # noqa: BLE001 — no personal knowledge base yet: the default model of a new one
        kb_embed = None
    return describe_account_providers(settings, account_id=account.id, db_path=ctx.db_file, auth_db_path=ctx.auth_db_file, kb_embed_model=kb_embed)


def _support_pipeline_body(ctx: AccountsContext, *, account: accounts_store.Account, admin_viewer: bool) -> str:
    """The body of ``/support/pipeline``: the administrator sees the server providers and the server-wide records; a member sees the AI of the jobs of the account."""
    from ...accounts.provider_view import describe_server_providers
    from . import pipeline as pipeline_page

    settings = _current_settings(ctx)
    if settings is None:
        return pipeline_page.support_pipeline_body(settings=None, view=None, admin_viewer=admin_viewer)
    if not admin_viewer:
        return pipeline_page.support_pipeline_body(settings=settings, view=_account_provider_view(ctx, account), admin_viewer=False)
    from ...core.provider_manager import ProviderManager

    lineage = ProviderManager(data_dir=ctx.data_dir or ctx.db_file.parent, auto_migrate=False).get_lineage_summary()
    return pipeline_page.support_pipeline_body(settings=settings, view=describe_server_providers(settings), admin_viewer=True, lineage=lineage)


_SOURCE_TONE = {"byok": "ok", "server": "ok", "tier": "ok", "key_problem": "danger", "none": "warn", "blocked": "danger"}


def _effective_providers_card(view: dict[str, Any] | None, usage: dict[str, Any], *, admin_viewer: bool) -> str:
    """The card "What applies to my jobs" (``#settings-effective``): the AI of each feature, where it comes from, and the limits that apply to the account. Read-only; the key card below changes it."""
    if view is None:
        return ""
    source = str(view["source"])
    pill = console_pill(t(f"console.settings.providers.source.{source}"), tone=_SOURCE_TONE.get(source, "neutral"), attrs={"data-effective-source": source})
    intro_html = escape(t(f"console.settings.providers.source_hint.{source}"))

    def model_text(row: dict[str, Any]) -> str:
        model = str(row.get("model") or "")
        return f'<code class="pref-mono">{escape(model)}</code>' if model else "-"

    rows: list[str] = []

    def add(feature_key: str, ai_html: str, from_html: str, *, key: str) -> None:
        rows.append(f'<tr data-effective-row="{escape(key)}"><td>{escape(t(feature_key))}</td><td>{ai_html}</td><td>{from_html}</td></tr>')

    text_slots = [r for r in view["slots"] if r["slot"] != "research"]
    available_text = [r for r in text_slots if r.get("available")]
    same = len({(r["model"], r.get("from")) for r in available_text}) == 1 and len(available_text) == len(text_slots)
    if same:
        r0 = available_text[0]
        add("console.settings.providers.feature.text", model_text(r0), escape(t(f"console.settings.providers.from.{r0['from']}")), key="text")
    else:
        for r in text_slots:
            if r.get("available"):
                add(f"console.settings.providers.slot.{r['slot']}", model_text(r), escape(t(f"console.settings.providers.from.{r['from']}")), key=r["slot"])
            else:
                add(f"console.settings.providers.slot.{r['slot']}", "-", console_pill(t(f"console.settings.providers.reason.{r['reason']}"), tone="neutral"), key=r["slot"])
    research = next((r for r in view["slots"] if r["slot"] == "research"), None)
    if research is not None:
        if research.get("available"):
            add("console.settings.providers.slot.research", model_text(research), escape(t(f"console.settings.providers.from.{research['from']}")), key="research")
        else:
            add("console.settings.providers.slot.research", "-", console_pill(t(f"console.settings.providers.reason.{research['reason']}"), tone="neutral"), key="research")
    embed_source = str(view.get("embed_source") or "")
    embed_available = view.get("embed_available")
    if embed_available is False:
        embed_reason = "key_problem" if embed_source == "key_problem" else ("blocked" if embed_source == "blocked" else "not_ready")
        embed_tone = "danger" if embed_reason in ("key_problem", "blocked") else "neutral"
        add("console.settings.providers.feature.embed", "-", console_pill(t(f"console.settings.providers.reason.{embed_reason}"), tone=embed_tone), key="embed")
    else:
        embed_from_key = "console.settings.providers.from.embed_byok" if embed_source == "byok" else ("console.settings.providers.from.embed_server" if embed_source == "server" else "console.settings.providers.from.kb_pin")
        add("console.settings.providers.feature.embed", f'<code class="pref-mono">{escape(str(view.get("embed_model") or "-"))}</code>', escape(t(embed_from_key)), key="embed")
    for kind in ("stt", "vlm"):
        media = view[kind]
        if media.get("available"):
            add(f"console.settings.providers.feature.{kind}", model_text(media), escape(t(f"console.settings.providers.from.{kind}")), key=kind)
        else:
            add(f"console.settings.providers.feature.{kind}", "-", console_pill(t(f"console.settings.providers.reason.{media['reason']}"), tone="neutral"), key=kind)
    allowed = [t(f"console.admin.tier.feature.{name}") for name, ok in view["features"].items() if ok]
    add("console.settings.providers.feature.extra", escape(", ".join(allowed) if allowed else t("console.common.none")), escape(t("console.settings.providers.from.features")), key="features")
    modes = [t(f"ws.ingest.extraction_{m}") for m in view["extraction_modes"]]
    add("console.settings.providers.feature.ingest", escape(" · ".join(modes)), escape(t("console.settings.providers.from.ingest_dialog")), key="ingest")
    table = console_table(
        [t("console.settings.providers.col.feature"), t("console.settings.providers.col.ai"), t("console.settings.providers.col.from")],
        "".join(rows),
        tbody_id="settings-effective-rows",
        aria_label=t("console.settings.providers.effective_title"),
    )

    limits = view["limits"]
    if limits.get("exempt"):
        # No limit applies; the use of the account stays visible (the tokens count only the calls with the personal key).
        limit_html = (
            f'<p class="hint" data-effective-limits="exempt">{escape(t("console.settings.providers.limits.exempt"))}</p>'
            + console_stat_row(_settings_usage_stats_html(usage, admin_viewer=True, include_tokens=True), attrs={"data-usage-stats": True})
        )
    else:
        limit_rows = [
            (t("console.settings.providers.limits.daily_ingests"), f"{usage['daily_ingests']:,} / {limits['daily_ingests']:,}"),
            (t("console.settings.providers.limits.documents"), f"{usage['documents']:,} / {limits['max_documents']:,}"),
            (t("console.settings.providers.limits.storage"), f"{_settings_format_bytes(usage['storage_bytes'])} / {limits['storage_mb']:,} MB"),
            (
                t("console.settings.providers.limits.monthly_tokens"),
                f"{usage['tokens_total']:,} / {limits['monthly_tokens']:,}" if limits.get("monthly_tokens") is not None else t("console.settings.providers.limits.not_applied" if source in ("byok", "key_problem") else "console.settings.providers.limits.not_applied_none"),
            ),
        ]
        if limits.get("max_concurrency") is not None:
            limit_rows.append((t("console.settings.providers.limits.concurrency"), f"{limits['max_concurrency']:,}"))
        limit_html = f'<h3>{escape(t("console.settings.providers.limits.title"))}</h3>' + console_kv(limit_rows, attrs={"data-effective-limits": "applied"})
    order = view["stt"].get("order") or {}
    chain = " → ".join(f'<code class="pref-mono">{escape(str(code))}</code>' for code in order.get("caption_languages") or []) or "-"
    stt_order_html = f'<p class="hint" data-effective-stt-order>{interpolate(escape(t("console.settings.providers.stt_order")), {"languages": chain})} <a href="/support/pipeline#pipeline-stt-order">{escape(t("console.settings.providers.stt_order_more"))}</a></p>'
    body = f'<p class="hint">{intro_html}</p>' + table + stt_order_html + limit_html
    return console_card(
        escape(t("console.settings.providers.effective_title")),
        body,
        id="settings-effective",
        icon="check-circle",
        badge_html=pill,
        aria_label=t("console.settings.providers.effective_title"),
        split=False,
        attrs={"data-effective-source": source},
    )


def _key_card(items: list[dict[str, Any]], *, admin_viewer: bool) -> str:
    """One card for the personal key (``#settings-keys``): its state (the key metadata, never the key), a new key, the model, and the actions save, check again, and delete. The result is next to the buttons."""
    key = next((item for item in items if item.get("provider") in MEMBER_KEY_PROVIDERS), None)
    if key:
        status_text = t(f"console.settings.keys.status.{key['status']}") if key["status"] in ("active", "rejected", "unverified") else str(key["status"])
        pill = console_pill(f"{keys_routes.PROVIDER_TEXT.get(key['provider'], key['provider'])} · {status_text} · {key['fingerprint']}", tone="ok" if key["status"] == "active" else "danger", attrs={"data-key-state": key["status"]})
    else:
        pill = console_pill(t("console.settings.keys.none"), tone="neutral", attrs={"data-key-state": "none"})
    provider_options = "".join(
        f'<option value="{escape(p)}">{escape(keys_routes.PROVIDER_TEXT.get(p, p))}</option>' for p in MEMBER_KEY_PROVIDERS
    )
    has_key = bool(key)
    if admin_viewer:
        # The server administrator also changes the server providers: their page is one click away.
        hint_html = f'{escape(t("console.settings.keys.admin_notice"))} <a href="/admin/providers" data-keys-server-providers>{escape(t("console.settings.providers.open_server"))}</a>'
    else:
        hint_html = escape(t("console.settings.keys.card_hint"))
    body = (
        (f'<input type="hidden" name="provider" value="{escape(MEMBER_KEY_PROVIDERS[0])}"/>' if len(MEMBER_KEY_PROVIDERS) == 1 else console_field(t("console.settings.keys.provider"), f'<select name="provider" class="pref-select">{provider_options}</select>'))
        + console_field(
            t("console.settings.keys.new_key") if has_key else t("console.settings.keys.api_key"),
            f'<input name="api_key" type="password" class="pref-input" autocomplete="off" spellcheck="false" maxlength="{keys_routes.API_KEY_MAX_LENGTH}" aria-describedby="settings-keys-key-help"/>',
            hint_html=f'<span id="settings-keys-key-help">{escape(t("console.settings.keys.new_key_hint" if has_key else "console.settings.keys.put_hint"))}</span>',
        )
        + console_field(
            t("console.settings.keys.model"),
            f'<select name="model" class="pref-select" data-byok-model-select><option value="">{escape(t("console.settings.keys.model_auto"))}</option></select>',
            hint_html=escape(t("console.settings.keys.model_hint")) if has_key else "",
        )
        + console_actions(
            f'<button type="submit" name="action" value="save" class="pref-btn pref-btn-accent">{escape(t("console.settings.keys.save"))}</button>'
            + (f'<button type="submit" name="action" value="verify" class="pref-btn" formnovalidate>{escape(t("console.settings.keys.verify_submit"))}</button>' if has_key else "")
            + (f'<button type="submit" name="action" value="delete" class="pref-btn pref-btn-danger" formnovalidate>{escape(t("console.settings.keys.delete_submit"))}</button>' if has_key else "")
            + console_result(attrs={"data-settings-result": True})
        )
    )
    return console_form_card(
        escape(t("console.settings.keys.card_title")),
        body,
        id="settings-keys",
        icon="lock",
        badge_html=pill,
        hint_html=hint_html,
        aria_label=t("console.settings.keys.card_title"),
        split=False,
        attrs={"data-settings-form": "provider-key", "data-has-key": "true" if has_key else "false", "data-keys-mode": "byok"},
    )


def _account_providers_body(
    ctx: AccountsContext,
    *,
    principal: Principal,
    mode: accounts_store.ServerMode,
    account: accounts_store.Account,
    admin_viewer: bool,
) -> tuple[str, dict[str, Any]]:
    """The body of ``/account/providers`` (PROVIDER_SETTINGS_SIMPLIFICATION_DESIGN.md): first what applies to the jobs of the account, then one card for the personal key, then the step-up form and the record of the key decryptions (closed)."""
    view = _account_provider_view(ctx, account)
    usage = _settings_account_usage(ctx, account.id)
    effective = _effective_providers_card(view, usage, admin_viewer=admin_viewer)
    if not admin_viewer and (mode != "network" or principal.server_role != "member"):
        # 싱글 모드의 비관리자: /api/me/provider-keys는 404이고 관리자 화면도 쓸 수 없다. 관리자 링크 없이 안내만 한다(fail-closed).
        body = effective + console_card(
            escape(t("console.settings.keys.unavailable_title")),
            "",
            id="settings-keys-unavailable",
            icon="lock",
            hint_html=escape(t("console.settings.keys.unavailable_hint")),
            aria_label=t("console.settings.keys.unavailable_label"),
            attrs={"data-keys-mode": "unavailable"},
        )
        return body, {"keys_mode": "unavailable"}

    decryptions = keys_routes.list_decryptions(ctx, account.id)
    auth = open_auth_db(ctx)
    try:
        has_password = auth_db.usable_password(auth, ctx.data_dir or ctx.auth_db_file.parent.parent, account.id)
    finally:
        auth.close()
    # The record is for a check: a card with the table closed (search in the page still finds it, <details>).
    audit = console_card(
        escape(t("console.settings.keys.audit.title")),
        f'<details class="pref-disclosure"><summary>{escape(t("console.settings.keys.audit.show", count=len(decryptions)))}</summary>{keys_routes.decryption_rows_html(decryptions)}</details>',
        id="settings-keys-audit",
        icon="list",
        hint_html=escape(t("console.settings.keys.audit.hint", days=DECRYPTION_AUDIT_DAYS)),
        aria_label=t("console.settings.keys.audit.title"),
        split=False,
    )
    body = (
        effective
        + _key_card(keys_routes.list_meta(ctx, account.id), admin_viewer=admin_viewer)
        + _settings_reauth_form_html(has_password=has_password, has_idp=_account_has_reauth_idp(ctx, account.id), form_id="settings-keys-reauth")
        + audit
    )
    return body, {"keys_mode": "byok", "has_password": has_password}


def _render_console_section(
    ctx: AccountsContext,
    *,
    spec: ConsoleSectionSpec,
    principal: Principal,
    raw_theme: str | None = None,
    custom_body_html: str | None = None,
    extra_bootstrap: dict[str, Any] | None = None,
    extra_scripts_html: str = "",
    notice: str | None = None,
    settings: Any = None,
) -> Response:
    assert principal.account_id is not None
    theme_lookup = _resolve_caller_theme_and_list(
        ctx,
        account_id=principal.account_id,
        raw_theme=raw_theme,
        allow_shared_fallback=(spec.area == "moderation"),
    )
    if theme_lookup is None:
        return not_found()
    selected_theme, owned_themes, validated_theme_query = theme_lookup
    if spec == MODERATION_KB_MANAGE_SPEC and extra_bootstrap is None and raw_theme is not None:
        cleaned_raw = raw_theme.strip()
        if cleaned_raw:
            try:
                resolved_shared = _kb_manager(ctx).get_kb_by_reference(cleaned_raw)
            except KnowledgeBaseNotFound:
                resolved_shared = None
            if resolved_shared is not None and resolved_shared.is_shared and resolved_shared.number is not None:
                extra_bootstrap = {"kb_number": ids.format_public_id(resolved_shared.number)}
    mode, account = _account_context_info(ctx, principal.account_id)
    admin_viewer = is_admin(principal)

    # S9: 싱글 모드에서는 USERNAME을 어디에도 노출하지 않는다. 고유 기능 경로(/syndication)는 항상 루트에 마운트한다.
    graph_href = f"/@{account.username}/" if (mode == "network" and account.username) else "/"
    syndication_href = "/syndication"
    if validated_theme_query:
        syndication_href = _append_theme_query(syndication_href, validated_theme_query)

    scope_badge = t("console.scope.admin_single") if (admin_viewer and mode == "single") else (t("console.scope.admin_network") if admin_viewer else t("console.scope.account"))
    sidebar_html = _build_sidebar_html(
        active_path=spec.path,
        admin_viewer=admin_viewer,
        theme_query=validated_theme_query,
        area=spec.area,
    )
    theme_selector_html = _build_theme_selector_html(
        spec=spec,
        owned_themes=owned_themes,
        selected_theme=selected_theme,
    )
    is_admin_section = spec.area in ("admin", "laboratory") or spec in MODERATION_ADMIN_SPECS
    if is_admin_section and not admin_viewer:
        raise RuntimeError("admin section requires an administrator principal")
    built_extra: dict[str, Any] = {}
    if custom_body_html is not None:
        section_body_html = custom_body_html
    elif is_admin_section:
        section_body_html, built_extra = _build_admin_section_body_and_extra(ctx, spec.slug, principal)
        if spec.slug == "backups":
            extra_scripts_html = '<script src="/static/js/console_features.js" defer></script>' + extra_scripts_html
        elif spec.slug == "graph":
            extra_scripts_html = ALIAS_CORRECTION_SCRIPT + DOCUMENT_MERGE_SCRIPT + '<script src="/static/js/console_graph.js" defer></script>' + extra_scripts_html
    else:
        if spec.slug in SYNDICATION_SECTION_SLUGS:
            # P3-b: Group 2–3 본문은 console_syndication_panels 모듈이 그린다.
            rendered = build_syndication_section(
                ctx,
                slug=spec.slug,
                path=spec.path,
                mode=mode,
                account=account,
                selected_theme=selected_theme,
                owned_themes=owned_themes,
                theme_query=validated_theme_query,
                settings=settings,
            )
        else:
            # P3-a: Group 1 and KB/moderation owner sections.
            rendered = _build_settings_account_section(
                ctx,
                spec=spec,
                principal=principal,
                mode=mode,
                account=account,
                owned_themes=owned_themes,
                notice=notice,
            )
        section_body_html = rendered.body_html
        built_extra = dict(rendered.extra_bootstrap)
        extra_scripts_html = rendered.extra_scripts_html + extra_scripts_html
    reauth_conn = open_auth_db(ctx)
    try:
        reauth = reauth_options(reauth_conn, ctx.data_dir or ctx.auth_db_file.parent.parent, account.id)
    finally:
        reauth_conn.close()
    bootstrap_payload: dict[str, Any] = {
        "area": spec.area,
        "section": spec.slug,
        # The ways of a step-up for this account (external IdP completion design Section 12.3): the dialogs show the password field and one button for each IdP in this list.
        "reauth": reauth,
        "path": spec.path,
        "mode": mode,
        "is_admin": admin_viewer,
        # I18N design Section 6.2: the stored preference (None = automatic) and the locale of this response.
        # The preferred languages (ACCOUNT_PREFERRED_LANGUAGES_DESIGN.md): the own list (None: the server default language) and the list that applies.
        "preferred_languages": None if account.preferred_languages is None else list(account.preferred_languages),
        "languages": list(account.languages),
        "effective_locale": get_locale(),
        "theme": (
            ids.format_public_id(selected_theme.number)
            if (selected_theme is not None and selected_theme.number is not None)
            else (str(selected_theme.id) if selected_theme is not None else None)
        ),
        **built_extra,
        **(extra_bootstrap or {}),
    }
    from ...accounts.provider_view import account_has_api_provider

    has_api = account_has_api_provider(ctx.settings, account_id=principal.account_id, db_path=ctx.settings.db_file)
    is_moderation_area = spec.area == "moderation"
    brand_icon = "shield" if is_moderation_area else "settings"
    brand_title_key = "nav.topbar.moderation" if is_moderation_area else "nav.topbar.console"
    kb_picker_items = [] if theme_selector_html else selectable_kb_nav_items(ctx, account_id=principal.account_id, home_href=graph_href)
    common_appbar_html = get_web_ui_renderer().render_appbar_html(
        bar_id="console-bar",
        brand_id="appbar-brand",
        brand_extra_html="",
        center_id="console-bar-center",
        kb_picker_html=theme_selector_html,
        kb_picker_items=kb_picker_items,
        kb_picker_selected=graph_href,
        center_tabs_mode="links",
        center_tabs_active="",
        workspace_href=graph_href,
        end_id="console-bar-end",
        ingest_enabled=True,
        ingest_disabled=not has_api,
        synd_href=syndication_href,
        moderation_href="/moderation",
        moderation_current=is_moderation_area,
        console_href="/admin" if admin_viewer else ACCOUNT_INDEX_PATH,
        console_icon="wrench" if admin_viewer else "settings",
        console_current=not is_moderation_area,
        show_logout=True,
    )
    return render_template(
        "console_shell.html",
        text={
            "page_title": spec.title,
            "storage_key": str(account.public_id),
            "active_area": spec.area,
            "active_section": spec.slug,
            "graph_href": graph_href,
            "syndication_href": syndication_href,
            "scope_badge": scope_badge,
            "section_title": spec.title,
            "section_badge": spec.badge,
            "section_desc": spec.description,
        },
        markup={
            "common_appbar_html": common_appbar_html,
            "drawer_title_html": f'<span data-icon="{brand_icon}"></span> {escape(t(brand_title_key))}',
            "section_icon_html": icon_html(spec.icon),
            "theme_selector_html": theme_selector_html,
            "sidebar_nav_html": sidebar_html,
            "section_body_html": section_body_html,
            # <script type="application/json"> 탈출을 막도록 <, >, & 를 유니코드 이스케이프한다.
            "bootstrap_json": json.dumps(bootstrap_payload, ensure_ascii=False).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026"),
            "extra_styles_html": '<link rel="stylesheet" href="/static/css/pipeline_flow.css"/>' if spec.slug == "pipeline" else "",
            "extra_scripts_html": extra_scripts_html,
            # Non-admin /account/*, /settings/* and /moderation/kb responses never include the administrator script bundle.
            "admin_scripts_html": '<script src="/static/js/console_admin.js" defer></script>' if is_admin_section else "",
        },
    )


def routes(ctx: AccountsContext) -> list[Route]:
    def _validated_theme_query(request: Request, principal: Principal) -> tuple[bool, str | None]:
        """Validate an optional ``?kb=`` query parameter for the caller account."""
        if "kb" not in request.query_params:
            return True, None
        assert principal.account_id is not None
        resolved = _resolve_caller_theme_and_list(
            ctx,
            account_id=principal.account_id,
            raw_theme=request.query_params.get("kb"),
        )
        if resolved is None:
            return False, None
        return True, resolved[2]

    async def admin_index(request: Request) -> Response:
        principal = request_principal(request)
        if not is_admin(principal):
            return not_found()
        ok, _ = await asyncio.to_thread(_validated_theme_query, request, principal)
        if not ok:
            return not_found()
        return _redirect("/admin/server")

    async def account_index(request: Request) -> Response:
        """Redirect an owner from ``/account`` to ``/account/profile``."""
        principal = request_principal(request)
        if not _is_owner(principal):
            return not_found()
        return _redirect("/account/profile")

    async def settings_index(request: Request) -> Response:
        """Redirect an owner from ``/settings`` to ``/settings/reader`` and keep a valid ``?kb=`` query."""
        principal = request_principal(request)
        if not _is_owner(principal):
            return not_found()
        ok, validated_theme = await asyncio.to_thread(_validated_theme_query, request, principal)
        if not ok:
            return not_found()
        return _redirect(_append_theme_query("/settings/reader", validated_theme))

    async def legacy_settings_account_redirect(request: Request) -> Response:
        """Redirect an old ``/settings/*`` path of an account page to its ``/account/*`` path with status 308. The query stays as it is; the target page checks it."""
        principal = request_principal(request)
        if not _is_owner(principal):
            return not_found()
        target = LEGACY_SETTINGS_ACCOUNT_REDIRECTS[request.url.path]
        query = request.url.query
        return _redirect(f"{target}?{query}" if query else target, status_code=308)

    async def moderation_index(request: Request) -> Response:
        """Redirect an owner from ``/moderation`` to ``/moderation/kb`` and keep a valid ``?kb=`` query."""
        principal = request_principal(request)
        if not _is_owner(principal):
            return not_found()
        if "kb" in request.query_params:
            raw_kb = request.query_params.get("kb") or ""

            def _resolve_mod_target() -> str | None:
                assert principal.account_id is not None
                resolved_personal = _resolve_caller_theme_and_list(
                    ctx,
                    account_id=principal.account_id,
                    raw_theme=raw_kb,
                )
                if resolved_personal is not None:
                    return _append_theme_query(MODERATION_KB_MANAGE_SPEC.path, resolved_personal[2])
                cleaned = raw_kb.strip()
                if not cleaned:
                    return None
                try:
                    kb_info = _kb_manager(ctx).get_kb_by_reference(cleaned)
                except KnowledgeBaseNotFound:
                    return None
                if kb_info.is_shared and kb_info.number is not None:
                    return f"{MODERATION_KB_MANAGE_SPEC.path}/{ids.format_public_id(kb_info.number)}"
                return None

            target = await asyncio.to_thread(_resolve_mod_target)
            if target is None:
                return not_found()
            return _redirect(target)
        return _redirect(MODERATION_KB_MANAGE_SPEC.path)

    async def admin_section_page(request: Request) -> Response:
        principal = request_principal(request)
        if not is_admin(principal):
            return not_found()
        spec = ADMIN_CONSOLE_BY_PATH.get(request.url.path)
        if spec is None:
            return not_found()
        raw_theme = request.query_params.get("kb") if "kb" in request.query_params else None
        return await asyncio.to_thread(
            _render_console_section,
            ctx,
            spec=spec,
            principal=principal,
            raw_theme=raw_theme,
        )

    async def moderation_section_page(request: Request) -> Response:
        """Render an owner or administrator moderation section."""
        principal = request_principal(request)
        spec = MODERATION_BY_PATH.get(request.url.path)
        if spec is None:
            return not_found()
        if spec in MODERATION_ADMIN_SPECS:
            if not is_admin(principal):
                return not_found()
        elif not _is_owner(principal):
            return not_found()
        raw_theme = request.query_params.get("kb") if "kb" in request.query_params else None
        return await asyncio.to_thread(
            _render_console_section,
            ctx,
            spec=spec,
            principal=principal,
            raw_theme=raw_theme,
            settings=getattr(request.app.state, "settings", None),
        )

    async def moderation_kb_manage_page(request: Request) -> Response:
        """Render the reviewer page for one shared knowledge base at ``/moderation/kb/{kb_number}``."""
        principal = request_principal(request)
        if not _is_owner(principal):
            return not_found()
        raw_theme = request.query_params.get("kb") if "kb" in request.query_params else None
        kb_number = int(request.path_params["kb_number"])

        def _render() -> Response:
            if not _is_shared_kb_number(ctx, kb_number):
                return not_found()
            return _render_console_section(
                ctx,
                spec=MODERATION_KB_MANAGE_SPEC,
                principal=principal,
                raw_theme=raw_theme,
                extra_bootstrap={"kb_number": ids.format_public_id(kb_number)},
            )

        return await asyncio.to_thread(_render)

    async def settings_old_themes_page(request: Request) -> Response:
        """Redirect legacy ``/settings/themes`` to ``/moderation/themes`` for administrators or ``/settings/kb`` for owners with status 308."""
        principal = request_principal(request)
        if not _is_owner(principal):
            return not_found()
        ok, validated_theme = await asyncio.to_thread(_validated_theme_query, request, principal)
        if not ok:
            return not_found()
        if is_admin(principal):
            return _redirect(_append_theme_query(MODERATION_ADMIN_THEMES_SPEC.path, validated_theme), status_code=308)
        return _redirect("/settings/kb", status_code=308)

    async def legacy_settings_kb_manage_redirect(request: Request) -> Response:
        """Redirect legacy ``/settings/kb/manage`` to ``/moderation/kb`` for owners with status 308."""
        principal = request_principal(request)
        if not _is_owner(principal):
            return not_found()
        ok, validated_theme = await asyncio.to_thread(_validated_theme_query, request, principal)
        if not ok:
            return not_found()
        return _redirect(_append_theme_query(MODERATION_KB_MANAGE_SPEC.path, validated_theme), status_code=308)

    async def legacy_settings_kb_number_redirect(request: Request) -> Response:
        """Redirect legacy ``/settings/kb/{kb_number}`` to ``/moderation/kb/{kb_number}`` for owners with status 308."""
        principal = request_principal(request)
        if not _is_owner(principal):
            return not_found()
        kb_number = int(request.path_params["kb_number"])

        def _resolve() -> Response:
            if not _is_shared_kb_number(ctx, kb_number):
                return not_found()
            ok, validated_theme = _validated_theme_query(request, principal)
            if not ok:
                return not_found()
            target = f"{MODERATION_KB_MANAGE_SPEC.path}/{ids.format_public_id(kb_number)}"
            return _redirect(_append_theme_query(target, validated_theme), status_code=308)

        return await asyncio.to_thread(_resolve)

    def _legacy_admin_redirect(target_path: str):
        async def _handler(request: Request) -> Response:
            principal = request_principal(request)
            if not is_admin(principal):
                return not_found()
            ok, validated_theme = await asyncio.to_thread(_validated_theme_query, request, principal)
            if not ok:
                return not_found()
            return _redirect(_append_theme_query(target_path, validated_theme), status_code=308)

        return _handler

    async def owner_section_page(request: Request) -> Response:
        principal = request_principal(request)
        if not _is_owner(principal):
            return not_found()
        spec = OWNER_SECTION_BY_PATH.get(request.url.path)
        if spec is None:
            return not_found()
        raw_theme = request.query_params.get("kb") if "kb" in request.query_params else None
        return await asyncio.to_thread(
            _render_console_section,
            ctx,
            spec=spec,
            principal=principal,
            raw_theme=raw_theme,
            notice=request.query_params.get("notice") if spec.slug == "security" else None,
            settings=getattr(request.app.state, "settings", None),
        )

    async def admin_mcp_telemetry_api(request: Request) -> Response:
        principal = request_principal(request)
        if not is_admin(principal):
            return not_found()
        limit = 50
        if "limit" in request.query_params:
            raw_limit = request.query_params.get("limit", "").strip()
            if not raw_limit or not raw_limit.lstrip("-").isdigit():
                return json_error(400, "invalid_limit")
            limit = int(raw_limit)
            if limit < 1 or limit > 200:
                return json_error(400, "invalid_limit")
        status = request.query_params.get("status", "").strip() or None
        tool_name = request.query_params.get("tool_name", "").strip() or None
        since: float | None = None
        if "since" in request.query_params:
            # C1: 해석하지 못한 since를 조용히 빼고 전체를 돌려주지 않는다. Unix seconds or ISO 8601; a value without an offset is UTC (TR7).
            try:
                since = parse_instant(request.query_params.get("since", ""))
            except ValueError:
                return json_error(400, "invalid_since")
        rows = await asyncio.to_thread(
            query_mcp_telemetry,
            ctx.data_dir,
            since=since,
            tool_name=tool_name,
            status=status,
            limit=limit,
        )
        return JSONResponse({"records": rows, "count": len(rows)})

    mounted: list[Route] = [
        Route(ADMIN_INDEX_PATH, admin_index, methods=["GET", "HEAD"]),
        Route(ACCOUNT_INDEX_PATH, account_index, methods=["GET", "HEAD"]),
        Route(SETTINGS_INDEX_PATH, settings_index, methods=["GET", "HEAD"]),
        Route(MODERATION_INDEX_PATH, moderation_index, methods=["GET", "HEAD"]),
        Route(ADMIN_MCP_TELEMETRY_API_PATH, admin_mcp_telemetry_api, methods=["GET", "HEAD"]),
        Route("/settings/themes", settings_old_themes_page, methods=["GET", "HEAD"]),
        Route("/settings/kb/manage", legacy_settings_kb_manage_redirect, methods=["GET", "HEAD"]),
        Route("/settings/kb/{kb_number:int}", legacy_settings_kb_number_redirect, methods=["GET", "HEAD"]),
        Route("/admin/kb", _legacy_admin_redirect(MODERATION_ADMIN_KB_SPEC.path), methods=["GET", "HEAD"]),
        Route("/admin/themes", _legacy_admin_redirect(MODERATION_ADMIN_THEMES_SPEC.path), methods=["GET", "HEAD"]),
    ]
    for spec in (*MODERATION_OWNER_SPECS, *MODERATION_ADMIN_SPECS):
        mounted.append(Route(spec.path, moderation_section_page, methods=["GET", "HEAD"]))
    mounted.append(Route("/moderation/kb/{kb_number:int}", moderation_kb_manage_page, methods=["GET", "HEAD"]))
    for spec in ADMIN_CONSOLE_GROUP_5_SPECS:
        mounted.append(Route(spec.path, admin_section_page, methods=["GET", "HEAD"]))
    for spec in (*ALL_ACCOUNT_SPECS, *ALL_SETTINGS_SPECS, *SUPPORT_SPECS):
        mounted.append(Route(spec.path, owner_section_page, methods=["GET", "HEAD"]))
    for legacy_path in LEGACY_SETTINGS_ACCOUNT_REDIRECTS:
        mounted.append(Route(legacy_path, legacy_settings_account_redirect, methods=["GET", "HEAD"]))
    return mounted
