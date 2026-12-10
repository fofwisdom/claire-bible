"""Single-source builders for the shared Claire Bible top application bar, command palette, and ingestion modal chrome."""

from __future__ import annotations

from collections.abc import Sequence
from html import escape
from pathlib import Path

_PARTIALS_DIR = Path(__file__).resolve().parent.parent / "templates" / "partials"

_CENTER_TAB_ICONS = {
    "home": '<svg class="lineicon" viewBox="0 0 16 16" aria-hidden="true"><path d="M2.5 8 8 3l5.5 5M4 7v6h3v-3.5h2V13h3V7"/></svg>',
    "reader": '<svg class="lineicon" viewBox="0 0 16 16" aria-hidden="true"><path d="M4 2.5h5l3 3v8H4zM9 2.5v3h3M6 8.5h4M6 11h4"/></svg>',
    "graph": '<svg class="lineicon" viewBox="0 0 16 16" aria-hidden="true"><circle cx="4" cy="4" r="1.8"/><circle cx="12" cy="6" r="1.8"/><circle cx="7" cy="12" r="1.8"/><path d="M5.7 4.5 10.3 5.6M11 7.6 8.2 10.7M4.6 5.7 6.4 10.3"/></svg>',
    "presentation": '<svg class="lineicon" viewBox="0 0 16 16" aria-hidden="true"><path d="M2.5 3.5h11v7h-11zM8 10.5v3M5.5 13.5h5"/></svg>',
    "syndication": '<svg class="lineicon" viewBox="0 0 16 16" aria-hidden="true"><circle cx="4" cy="12" r="1.2"/><path d="M3 7.5A5.5 5.5 0 0 1 8.5 13M3 3.5A9.5 9.5 0 0 1 12.5 13"/></svg>',
}


def _read_partial(filename: str) -> str:
    return (_PARTIALS_DIR / filename).read_text(encoding="utf-8")


def _with_view_query(base_href: str, view: str) -> str:
    sep = "&" if "?" in base_href else "?"
    return f"{base_href}{sep}view={view}"


def render_center_tabs_html(
    *,
    mode: str,
    workspace_href: str = "/",
    synd_href: str = "/syndication",
    synd_hidden: bool = False,
    active: str = "",
) -> str:
    """Build the unified center navigation tabs (`#centertabs`) for workspace or cross-page links."""
    if not mode:
        return ""
    safe_synd_href = escape(synd_href or "/syndication", quote=True)
    synd_hid_attr = " hidden" if synd_hidden else ""
    synd_cur_attr = ' aria-current="page"' if active == "syndication" else ""
    synd_link = (
        f'<a id="centertab-syndication" class="center-tab-btn" href="{safe_synd_href}"{synd_hid_attr}{synd_cur_attr}'
        ' data-i18n-title="nav.syndication" data-i18n-aria-label="nav.topbar.syndication" title="${t:nav.syndication}" aria-label="${t:nav.topbar.syndication}">'
        f'<span class="btn-icon">{_CENTER_TAB_ICONS["syndication"]}</span>'
        ' <span class="btn-label" data-i18n="nav.topbar.syndication">${t:nav.topbar.syndication}</span></a>'
    )
    if mode == "workspace":
        return (
            '<div class="center-tab-group" id="centertab-group">'
            '<button id="mobile-doclist-btn" type="button" class="mobile-doclist-btn" onclick="openDocDrawer()" title="${t:ws.list.open}" aria-label="${t:nav.list}"><span class="btn-icon" data-icon="list"></span> <span class="btn-label">${t:nav.list}</span></button>'
            '<nav id="centertabs" class="center-tabs" data-i18n-aria-label="nav.views">'
            f'<button id="centertab-home" type="button" class="center-tab-btn" aria-current="page" onclick="enterHome({{reason:\'nav\'}})" data-i18n-title="nav.home"><span class="btn-icon">{_CENTER_TAB_ICONS["home"]}</span> <span class="btn-label" data-i18n="nav.home">${{t:nav.home}}</span></button>'
            f'<button id="centertab-reader" type="button" class="center-tab-btn" onclick="setCenterView(\'reader\')" title="${{t:ws.view.reader_title}}" aria-label="${{t:ws.view.reader}}"><span class="btn-icon">{_CENTER_TAB_ICONS["reader"]}</span> <span class="btn-label">${{t:ws.view.reader}}</span></button>'
            f'<button id="centertab-graph" type="button" class="center-tab-btn" onclick="setCenterView(\'graph\')" title="${{t:ws.view.graph_title}}" aria-label="${{t:nav.graph}}"><span class="btn-icon">{_CENTER_TAB_ICONS["graph"]}</span> <span class="btn-label">${{t:nav.graph}}</span></button>'
            f'<button id="centertab-presentation" type="button" class="center-tab-btn" onclick="setCenterView(\'presentation\')" title="${{t:ws.view.presentation_title}}" aria-label="${{t:ws.view.presentation}}"><span class="btn-icon">{_CENTER_TAB_ICONS["presentation"]}</span> <span class="btn-label">${{t:ws.view.presentation}}</span></button>'
            f"{synd_link}"
            "</nav></div>"
        )
    if mode == "links":
        home_href = escape(workspace_href or "/", quote=True)
        reader_href = escape(_with_view_query(workspace_href or "/", "reader"), quote=True)
        graph_href = escape(_with_view_query(workspace_href or "/", "graph"), quote=True)
        home_cur = ' aria-current="page"' if active == "home" else ""
        reader_cur = ' aria-current="page"' if active == "reader" else ""
        graph_cur = ' aria-current="page"' if active == "graph" else ""
        return (
            '<div class="center-tab-group" id="centertab-group">'
            '<nav id="centertabs" class="center-tabs" data-i18n-aria-label="nav.views">'
            f'<a id="centertab-home" class="center-tab-btn" href="{home_href}"{home_cur} data-i18n-title="nav.home" title="${{t:nav.home}}" aria-label="${{t:nav.home}}"><span class="btn-icon">{_CENTER_TAB_ICONS["home"]}</span> <span class="btn-label" data-i18n="nav.home">${{t:nav.home}}</span></a>'
            f'<a id="centertab-reader" class="center-tab-btn" href="{reader_href}"{reader_cur} data-i18n-title="ws.view.reader_title" data-i18n-aria-label="ws.view.reader" title="${{t:ws.view.reader_title}}" aria-label="${{t:ws.view.reader}}"><span class="btn-icon">{_CENTER_TAB_ICONS["reader"]}</span> <span class="btn-label" data-i18n="ws.view.reader">${{t:ws.view.reader}}</span></a>'
            f'<a id="centertab-graph" class="center-tab-btn" href="{graph_href}"{graph_cur} data-i18n-title="ws.view.graph_title" data-i18n-aria-label="nav.graph" title="${{t:ws.view.graph_title}}" aria-label="${{t:nav.graph}}"><span class="btn-icon">{_CENTER_TAB_ICONS["graph"]}</span> <span class="btn-label" data-i18n="nav.graph">${{t:nav.graph}}</span></a>'
            f"{synd_link}"
            "</nav></div>"
        )
    raise ValueError(f"Unknown center_tabs_mode: {mode!r}")


def render_kb_picker_nav_html(
    items: Sequence[tuple[str, str]],
    *,
    selected_href: str = "",
) -> str:
    """Build the unified navigation-based KB selector (`.theme-picker-wrap`) when >1 KB is selectable."""
    if len(items) <= 1:
        return ""
    selected = next((item for item in items if item[0] == selected_href), items[0])
    options_html = "".join(
        f'<option value="{escape(href, quote=True)}"'
        + (" selected" if href == selected[0] else "")
        + f">{escape(label)}</option>"
        for href, label in items
    )
    return (
        '<div class="theme-picker-wrap" id="theme-picker-wrap" data-i18n-title="ws.bar.theme_title" title="${t:ws.bar.theme_title}">'
        '<label for="theme-select" class="sr-only" data-i18n="nav.theme_select">${t:nav.theme_select}</label>'
        '<div class="theme-select-control">'
        f'<select id="theme-select" class="theme-select" data-appbar-kb-nav data-i18n-title="ws.bar.theme_title" data-i18n-aria-label="nav.theme_select" title="${{t:ws.bar.theme_title}}" aria-label="${{t:nav.theme_select}}">{options_html}</select>'
        '<span class="theme-caret" aria-hidden="true">▾</span>'
        "</div></div>"
    )


def render_appbar_html(
    *,
    bar_id: str = "bar",
    brand_id: str = "appbar-brand",
    brand_title_key: str = "nav.brand_home",
    primary_nav_active: str = "",
    show_primary_nav: bool = True,
    brand_extra_html: str = "",
    center_id: str = "appbar-center",
    kb_picker_html: str = "",
    kb_picker_items: Sequence[tuple[str, str]] = (),
    kb_picker_selected: str = "",
    center_tabs_mode: str = "",
    center_tabs_active: str = "",
    workspace_href: str = "/",
    center_extra_html: str = "",
    end_id: str = "appbar-end",
    ingest_enabled: bool = False,
    ingest_disabled: bool = False,
    ingest_hidden: bool = False,
    ingest_btn_class: str = "",
    end_extra_html: str = "",
    synd_href: str = "/syndication",
    synd_hidden: bool = False,
    hamburger_extra_html: str = "",
    moderation_href: str = "/moderation",
    moderation_label_key: str = "nav.topbar.moderation",
    moderation_icon: str = "shield",
    moderation_current: bool = False,
    moderation_hidden: bool = False,
    console_href: str = "/account",
    console_label_key: str = "nav.topbar.console",
    console_icon: str = "settings",
    console_current: bool = False,
    console_hidden: bool = False,
    show_logout: bool = True,
    logout_hidden: bool = False,
) -> str:
    """Build the unified application bar HTML from ``partials/common_appbar.html``."""
    template = _read_partial("common_appbar.html")

    ingest_html = ""
    if ingest_enabled:
        btn_cls = f" {ingest_btn_class.strip()}" if ingest_btn_class.strip() else ""
        hid_attr = " hidden" if ingest_hidden else ""
        dis_attr = ' disabled aria-disabled="true" data-api-disabled="1" aria-description="${t:nav.ingest_disabled_no_api}"' if ingest_disabled else ""
        title_key = "nav.ingest_disabled_no_api" if ingest_disabled else "nav.ingest_menu"
        opt_dis_attr = ' disabled aria-disabled="true"' if ingest_disabled else ""
        ingest_html = (
            f'<button type="button" id="addbtn" class="pri bar-ingest-btn{btn_cls}" commandfor="pop-ingest-menu" command="toggle-popover" aria-haspopup="menu" aria-expanded="false" data-i18n-title="{title_key}" title="${{t:{title_key}}}"{hid_attr}{dis_attr}>'
            '<svg class="lineicon" viewBox="0 0 16 16" aria-hidden="true"><path d="M8 3v10M3 8h10"/></svg>'
            ' <span class="btn-label" data-i18n="nav.ingest">${t:nav.ingest}</span>'
            ' <span class="ingest-caret" aria-hidden="true">▾</span>'
            "</button>"
            '<div id="pop-ingest-menu" popover="auto" class="app-popover app-popover-end">'
            '<div focusgroup="menu nomemory" aria-labelledby="addbtn">'
            f'<button type="button" id="ingest-opt-new" data-ingest-cmd="ingest"{opt_dis_attr}>'
            '<span class="btn-icon" data-icon="plus"></span>'
            '<span class="app-menu-text"><span class="app-menu-label" data-i18n="nav.ingest_new">${t:nav.ingest_new}</span><small class="app-menu-desc" data-i18n="nav.ingest_new_desc">${t:nav.ingest_new_desc}</small></span>'
            "</button>"
            f'<button type="button" id="ingest-opt-reingest" data-ingest-cmd="reingest"{opt_dis_attr}>'
            '<span class="btn-icon" data-icon="restore"></span>'
            '<span class="app-menu-text"><span class="app-menu-label" data-i18n="nav.ingest_reingest">${t:nav.ingest_reingest}</span><small class="app-menu-desc" data-i18n="nav.ingest_reingest_desc">${t:nav.ingest_reingest_desc}</small></span>'
            "</button>"
            f'<button type="button" id="ingest-opt-regen" data-ingest-cmd="regen"{opt_dis_attr}>'
            '<span class="btn-icon" data-icon="repeat"></span>'
            '<span class="app-menu-text"><span class="app-menu-label" data-i18n="nav.ingest_regen">${t:nav.ingest_regen}</span><small class="app-menu-desc" data-i18n="nav.ingest_regen_desc">${t:nav.ingest_regen_desc}</small></span>'
            "</button>"
            "</div></div>"
        )

    account_items: list[str] = []
    if hamburger_extra_html.strip():
        account_items.append('<hr class="app-menu-sep" id="menu-account-sep"/>')

    menu_synd_hid = " hidden" if synd_hidden else ""
    menu_synd_cur = ' aria-current="page"' if center_tabs_active == "syndication" else ""
    account_items.append(
        f'<a id="menusyndlink" class="app-menu-item" href="{escape(synd_href, quote=True)}"'
        ' data-i18n-title="nav.syndication" title="${t:nav.syndication}"'
        f"{menu_synd_hid}{menu_synd_cur}>"
        '<span class="btn-icon" data-icon="rss"></span>'
        '<span class="btn-label" data-i18n="nav.topbar.syndication">${t:nav.topbar.syndication}</span>'
        "</a>"
    )

    mod_hid = " hidden" if moderation_hidden else ""
    mod_cur = ' aria-current="page"' if moderation_current else ""
    account_items.append(
        f'<a id="moderationlinkbtn" class="app-menu-item" href="{escape(moderation_href, quote=True)}"'
        f' data-i18n-title="{escape(moderation_label_key, quote=True)}" title="${{t:{moderation_label_key}}}"'
        f"{mod_hid}{mod_cur}>"
        f'<span class="btn-icon" data-icon="{escape(moderation_icon, quote=True)}"></span>'
        f'<span class="btn-label" data-i18n="{escape(moderation_label_key, quote=True)}">${{t:{moderation_label_key}}}</span>'
        "</a>"
    )

    con_hid = " hidden" if console_hidden else ""
    con_cur = ' aria-current="page"' if console_current else ""
    account_items.append(
        f'<a id="consolelinkbtn" class="app-menu-item" href="{escape(console_href, quote=True)}"'
        f' data-i18n-title="{escape(console_label_key, quote=True)}" title="${{t:{console_label_key}}}"'
        f"{con_hid}{con_cur}>"
        f'<span class="btn-icon" data-icon="{escape(console_icon, quote=True)}"></span>'
        f'<span class="btn-label" data-i18n="{escape(console_label_key, quote=True)}">${{t:{console_label_key}}}</span>'
        "</a>"
    )
    if show_logout:
        out_hid = " hidden" if logout_hidden else ""
        account_items.append(
            f'<form method="post" action="/logout" id="menu-logout-form" class="app-menu-form"{out_hid}>'
            '<button type="submit" id="menu-logout-btn" class="app-menu-item app-menu-danger">'
            '<span class="btn-icon" data-icon="lock"></span>'
            '<span class="btn-label" data-i18n="nav.signout">${t:nav.signout}</span>'
            "</button></form>"
        )

    primary_nav_html = ""
    if show_primary_nav:
        nav_items = (
            ("themes", "/themes", "kb.pub.nav_themes"),
            ("directory", "/directory", "kb.pub.nav_accounts"),
            ("about", "/about", "nav.about"),
        )
        nav_links = "".join(
            f'<a href="{href}"' + (' aria-current="page"' if item_key == primary_nav_active else "") + f'>${{t:{label_key}}}</a>'
            for item_key, href, label_key in nav_items
        )
        primary_nav_html = f'<nav class="pub-appbar-nav" aria-label="${{t:kb.pub.nav_label}}">{nav_links}</nav>'

    center_tabs_html = render_center_tabs_html(
        mode=center_tabs_mode,
        workspace_href=workspace_href,
        synd_href=synd_href,
        synd_hidden=synd_hidden,
        active=center_tabs_active,
    )

    resolved_kb_picker_html = kb_picker_html or (render_kb_picker_nav_html(kb_picker_items, selected_href=kb_picker_selected) if kb_picker_items else "")

    replacements = {
        "__APPBAR_ID__": escape(bar_id, quote=True),
        "__BRAND_ID__": escape(brand_id, quote=True),
        "__BRAND_CURRENT_ATTR__": ' aria-current="page"' if primary_nav_active == "home" else "",
        "__BRAND_TITLE_KEY__": escape(brand_title_key, quote=True),
        "__PRIMARY_NAV_HTML__": primary_nav_html,
        "__BRAND_EXTRA_HTML__": brand_extra_html,
        "__CENTER_ID__": escape(center_id, quote=True),
        "__KB_PICKER_HTML__": resolved_kb_picker_html,
        "__CENTER_TABS_HTML__": center_tabs_html,
        "__CENTER_EXTRA_HTML__": center_extra_html,
        "__END_ID__": escape(end_id, quote=True),
        "__INGEST_CONTROL_HTML__": ingest_html,
        "__END_EXTRA_HTML__": end_extra_html,
        "__HAMBURGER_EXTRA_HTML__": hamburger_extra_html,
        "__HAMBURGER_ACCOUNT_HTML__": "\n".join(account_items),
    }
    html = template
    for marker, value in replacements.items():
        html = html.replace(marker, value)
    return html


def render_cmdpalette_html() -> str:
    """Return the unified Command Palette dialog markup."""
    return _read_partial("common_cmdpalette.html")


def render_ingest_modals_html() -> str:
    """Return the unified ingestion/re-ingestion/regeneration modal dialog markup."""
    return _read_partial("common_ingest_modals.html")


__all__ = [
    "render_appbar_html",
    "render_center_tabs_html",
    "render_cmdpalette_html",
    "render_ingest_modals_html",
    "render_kb_picker_nav_html",
]
