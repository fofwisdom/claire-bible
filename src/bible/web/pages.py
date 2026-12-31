"""HTML page builders and pure slot assembly helpers.

Each of the three pages (workspace, syndication, shared document) has two forms that the builders make from the same templates and static files:

- the standalone form (``WORKSPACE_HTML``, ``SYNDICATION_HTML``, ``_SHARED_HTML``) has the CSS and the JS in the page;
- the linked form (``WORKSPACE_PAGE_HTML``, ``SYNDICATION_PAGE_HTML``, ``_SHARED_PAGE_HTML``) has a ``<link>`` and a ``<script src>`` to page bundles. The server sends the linked form. The page of a request then has only the markup and the values of that request, and the browser keeps the bundles.

A page bundle is the same text that the standalone form has in the page. Its name has a hash of its content (``BUNDLE_ASSETS``), thus the address of a given content never changes and a browser can keep it without a time limit.
"""

from __future__ import annotations

from collections.abc import Callable
import hashlib
import html as _html
import json as _json
from pathlib import Path
import re
from types import SimpleNamespace
from typing import Any

from . import chrome, ui_styles
from .metadata import render_ga_tag, render_open_graph_tags

_PACKAGE_DIR = Path(__file__).resolve().parent.parent
_STATIC_DIR = _PACKAGE_DIR / "static"
_TEMPLATES_DIR = _PACKAGE_DIR / "templates"
# Order matters: core -> model -> intelligence -> viewmodel -> layout -> renderers -> overlay -> engine -> workspace_controller.
_GRAPH_ENGINE_FILES = (
    "core.js",
    "model.js",
    "intelligence.js",
    "viewmodel.js",
    "layout.js",
    "renderers.js",
    "overlay.js",
    "engine.js",
    "workspace_controller.js",
)

__all__ = [
    "BUNDLE_ASSETS",
    "BUNDLE_URL_PREFIX",
    "SYNDICATION_HTML",
    "SYNDICATION_PAGE_HTML",
    "WORKSPACE_HTML",
    "WORKSPACE_PAGE_HTML",
    "_SHARED_HTML",
    "_SHARED_PAGE_HTML",
    "_build_standalone_shared_html",
    "_build_standalone_syndication_html",
    "_build_standalone_workspace_html",
    "inline_bundles",
    "localize_page",
    "reload_ui_style_bundles",
    "render_shared_page",
    "render_syndication_page",
    "render_workspace_page",
]


BUNDLE_URL_PREFIX = "/static/bundle/"
# Name of each page bundle -> (content, media type). The static file handler of the server sends these (``claire.api.static_assets``).
BUNDLE_ASSETS: dict[str, tuple[bytes, str]] = {}
_PAGE_SLOT = re.compile(r"\$\{(?:(t|tj):([a-z0-9_.]+)|html_lang)\}")
# Slots that ``render_workspace_page``, ``render_syndication_page`` and ``render_shared_page`` fill for each request. A page bundle is the same for all requests, thus it must have none of them.
_REQUEST_SLOTS = ("__SOURCE_BASE_URL__", "__GITHUB_REPOSITORY__", "__KB_MODE__", "__API_PROVIDER_AVAILABLE__", "__KBS_JSON__", "__CLAIRE_ROOT_BASE__", "__CLAIRE_STORAGE_KEY__", "__ACTIVE_KB_ID__", "__AUTH_SCOPE__", "__SYND_WORKSPACE_HOME__", "__DATA__", "__TITLE__")


def _bundle_address(stem: str, suffix: str, text: str) -> str:
    """Record ``text`` as the page bundle ``<stem>.<hash>.<suffix>`` and return its address."""
    slot = _PAGE_SLOT.search(text)
    found = slot.group(0) if slot else next((name for name in _REQUEST_SLOTS if name in text), None)
    if found is not None:
        raise ValueError(f"The page bundle {stem}.{suffix} has the slot {found}. A slot gets its value for each request, and a bundle is the same for all requests: move the value to the page.")
    data = text.encode("utf-8")
    name = f"{stem}.{hashlib.sha256(data).hexdigest()[:20]}.{suffix}"
    BUNDLE_ASSETS[name] = (data, "text/css; charset=utf-8" if suffix == "css" else "text/javascript; charset=utf-8")
    return BUNDLE_URL_PREFIX + name


def _style_tag(stem: str, css: str, linked: bool) -> str:
    return f'<link rel="stylesheet" href="{_bundle_address(stem, "css", css)}"/>' if linked else f"<style>{css}</style>"


def _script_tag(stem: str, js: str, linked: bool) -> str:
    return f'<script src="{_bundle_address(stem, "js", js)}"></script>' if linked else f"<script>{js}</script>"


_BUNDLE_LINK = re.compile(r'<link rel="stylesheet" href="/static/bundle/([^"]+)"/>|<script src="/static/bundle/([^"]+)"></script>')


def inline_bundles(page_html: str) -> str:
    """The standalone form of a linked page: the content of each page bundle that the page names goes into the page."""

    def _inline(match: re.Match[str]) -> str:
        css_name, js_name = match.group(1), match.group(2)
        content = BUNDLE_ASSETS[css_name or js_name][0].decode("utf-8")
        return f"<style>{content}</style>" if css_name else f"<script>{content}</script>"

    return _BUNDLE_LINK.sub(_inline, page_html)


def _build_standalone_workspace_html() -> str:
    """Combine static CSS/JS assets and templates/index.html into standalone WORKSPACE_HTML."""
    return _build_workspace_html(linked=False)


def _build_workspace_html(*, linked: bool) -> str:
    """The workspace page from templates/index.html: standalone, or linked to its page bundles."""
    theme_css = ui_styles.compose_style_css(ui_styles.DEFAULT_UI_STYLE, base_theme_path=_STATIC_DIR / "css" / "theme.css")
    shared_ui_css = (_STATIC_DIR / "css" / "shared_ui.css").read_text(encoding="utf-8")
    prose_css = (_STATIC_DIR / "css" / "prose.css").read_text(encoding="utf-8")
    ws_css = (_STATIC_DIR / "css" / "workspace.css").read_text(encoding="utf-8")
    reader_css = (_STATIC_DIR / "css" / "reader.css").read_text(encoding="utf-8")
    doc_view_css = (_STATIC_DIR / "css" / "doc_view.css").read_text(encoding="utf-8")
    user_home_css = (_STATIC_DIR / "css" / "user_home.css").read_text(encoding="utf-8")
    ap_interactions_css = (_STATIC_DIR / "css" / "ap_interactions.css").read_text(encoding="utf-8")
    translation_css = (_STATIC_DIR / "css" / "translation.css").read_text(encoding="utf-8")
    mention_field_css = (_STATIC_DIR / "css" / "mention_field.css").read_text(encoding="utf-8")
    local_graph_css = (_STATIC_DIR / "css" / "local_graph.css").read_text(encoding="utf-8")
    scribe_timeline_css = (_STATIC_DIR / "css" / "scribe_timeline.css").read_text(encoding="utf-8")

    graph_js = "\n".join((_STATIC_DIR / "js" / "graph" / name).read_text(encoding="utf-8") for name in _GRAPH_ENGINE_FILES)
    doc_content_js = (_STATIC_DIR / "js" / "renderers" / "doc_content.js").read_text(encoding="utf-8")
    doc_view_js = (_STATIC_DIR / "js" / "doc_view.js").read_text(encoding="utf-8")
    reader_js = (_STATIC_DIR / "js" / "reader.js").read_text(encoding="utf-8")
    appbar_js = (_STATIC_DIR / "js" / "appbar.js").read_text(encoding="utf-8")
    shared_ui_js = (_STATIC_DIR / "js" / "shared_ui.js").read_text(encoding="utf-8")
    kb_dialogs_js = (_STATIC_DIR / "js" / "kb_dialogs.js").read_text(encoding="utf-8")
    ingest_dialogs_js = (_STATIC_DIR / "js" / "ingest_dialogs.js").read_text(encoding="utf-8")
    command_palette_js = (_STATIC_DIR / "js" / "command_palette.js").read_text(encoding="utf-8")
    mention_field_js = (_STATIC_DIR / "js" / "mention_field.js").read_text(encoding="utf-8")
    syndication_compose_js = (_STATIC_DIR / "js" / "syndication_compose.js").read_text(encoding="utf-8")
    ap_interactions_js = (_STATIC_DIR / "js" / "ap_interactions.js").read_text(encoding="utf-8")
    translation_js = (_STATIC_DIR / "js" / "translation.js").read_text(encoding="utf-8")
    user_home_ap_sidebar_js = (_STATIC_DIR / "js" / "user_home_ap_sidebar.js").read_text(encoding="utf-8")
    user_home_ap_js = (_STATIC_DIR / "js" / "user_home_ap.js").read_text(encoding="utf-8")
    local_graph_js = (_STATIC_DIR / "js" / "local_graph.js").read_text(encoding="utf-8")
    scribe_timeline_js = (_STATIC_DIR / "js" / "scribe_timeline.js").read_text(encoding="utf-8")
    app_js = (_STATIC_DIR / "js" / "app.js").read_text(encoding="utf-8")
    i18n_js = (_STATIC_DIR / "js" / "i18n.js").read_text(encoding="utf-8")
    api_endpoints_js = (_STATIC_DIR / "js" / "api_endpoints.js").read_text(encoding="utf-8")
    icons_js = (_STATIC_DIR / "js" / "icons.js").read_text(encoding="utf-8")
    time_js = (_STATIC_DIR / "js" / "time.js").read_text(encoding="utf-8")
    interaction_timing_js = (_STATIC_DIR / "js" / "interaction_timing.js").read_text(encoding="utf-8")
    index_tmpl = (_TEMPLATES_DIR / "index.html").read_text(encoding="utf-8")

    ws_kb_picker = (
        '<div class="kb-picker-wrap" id="kb-picker-wrap" __THEME_PICKER_TITLE_ATTR__ __THEME_PICKER_STYLE_ATTR__>'
        '<label for="kb-select" class="sr-only" data-i18n="nav.kb_select">${t:nav.kb_select}</label>'
        '<div class="kb-select-control" id="kb-select-wrap" __THEME_SELECT_STYLE_ATTR__>'
        '<select id="kb-select" class="kb-select" onchange="switchKnowledgeBase(this.value)" data-i18n-title="ws.bar.kb_title" data-i18n-aria-label="nav.kb_select" title="${t:ws.bar.kb_title}" aria-label="${t:nav.kb_select}"><option value="0">${t:ws.bar.kb_default}</option></select>'
        '<span class="kb-caret" aria-hidden="true">▾</span>'
        "</div>"
        '<div class="kb-plain-display" id="kb-plain-display" __THEME_PLAIN_STYLE_ATTR__>'
        '<span class="kb-plain-label" id="kb-plain-label">__THEME_PLAIN_LABEL__</span>'
        "</div></div>"
    )
    ws_hamburger_extra = (
        '<button type="button" id="palettebtn" onclick="openCommandPaletteFromMenu()" data-i18n-title="nav.palette.open_title" data-i18n-aria-label="nav.palette.open"><span class="btn-icon" data-icon="search"></span> <span class="app-menu-label" data-i18n="nav.palette.open">${t:nav.palette.open}</span><kbd class="app-menu-kbd">Ctrl K</kbd></button>'
        '<div id="graph-section" class="app-menu-sec" aria-label="${t:ws.menu.workspace_tools}">'
        '<hr class="app-menu-sep"/>'
        '<div class="app-menu-sec-title" id="menu-section-title">${t:ws.menu.section_title}</div>'
        '<button type="button" id="pathbtn" onclick="togglePathMode()" title="${t:ws.menu.path_title}" aria-label="${t:ws.menu.path}"><span class="btn-icon" data-icon="link"></span> <span class="btn-label">${t:ws.menu.path}</span></button>'
        '<button type="button" id="reportbtn" onclick="ClaireWorkspaceGraph.generateReportFromSelection()" title="${t:ws.menu.report} (0)" hidden><span class="btn-icon" data-icon="puzzle"></span> <span class="btn-label">${t:ws.menu.report} (0)</span></button>'
        '<hr class="app-menu-sep menu-danger-sep" hidden/>'
        '<button type="button" id="purgebtn" class="app-menu-danger" onclick="openPurge()" title="${t:ws.menu.purge_title}" aria-label="${t:ws.menu.purge}" hidden><span class="btn-icon" data-icon="flame"></span> <span class="btn-label">${t:ws.menu.purge}</span></button>'
        "</div>"
    )
    ws_appbar = chrome.render_appbar_html(
        bar_id="bar",
        brand_id="appbar-brand",
        brand_title_key="nav.brand_home",
        brand_extra_html="",
        center_id="centerhead",
        kb_picker_html=ws_kb_picker,
        center_tabs_mode="workspace",
        center_tabs_active="home",
        end_id="viewoptions",
        ingest_enabled=True,
        ingest_hidden=True,
        synd_href="/syndication",
        synd_hidden=True,
        hamburger_extra_html=ws_hamburger_extra,
        console_href="/account",
        console_label_key="ws.bar.my_settings",
        console_icon="settings",
        console_hidden=True,
        show_logout=True,
        logout_hidden=True,
    )
    index_tmpl = (
        index_tmpl.replace("<!-- __COMMON_APPBAR__ -->", ws_appbar)
        .replace("<!-- __COMMON_CMDPALETTE__ -->", chrome.render_cmdpalette_html())
        .replace("<!-- __COMMON_INGEST_MODALS__ -->", chrome.render_ingest_modals_html())
    )

    appbar_css = (_STATIC_DIR / "css" / "appbar.css").read_text(encoding="utf-8")
    css_bundle = _style_tag("workspace", f"\n{theme_css}\n{appbar_css}\n{shared_ui_css}\n{prose_css}\n{ws_css}\n{local_graph_css}\n{reader_css}\n{doc_view_css}\n{user_home_css}\n{ap_interactions_css}\n{translation_css}\n{mention_field_css}\n{scribe_timeline_css}\n", linked)
    html = re.sub(r"<link rel=stylesheet href=/static/css/[^>]+>\s*", "", index_tmpl)
    html = html.replace("</head>", f"{css_bundle}\n</head>")

    html = re.sub(r"<script>\s*window\.__CLAIRE_CONFIG\s*=[\s\S]*?</script>\s*", "", html)
    html = re.sub(r"<script src=/static/js/[^>]+></script>\s*", "", html)

    config_js = """  window.__CLAIRE_CONFIG = {
    sourceBaseUrl: '__SOURCE_BASE_URL__',
    githubRepository: '__GITHUB_REPOSITORY__',
    kbMode: '__KB_MODE__',
    apiProviderAvailable: __API_PROVIDER_AVAILABLE__,
    kbs: __KBS_JSON__
  };
  window.__CLAIRE_KBS__ = window.__CLAIRE_CONFIG.kbs;"""

    js_text = f"{interaction_timing_js}\n{i18n_js}\n{time_js}\n{api_endpoints_js}\n{icons_js}\n{appbar_js}\n{shared_ui_js}\n{kb_dialogs_js}\n{ingest_dialogs_js}\n{graph_js}\n{doc_content_js}\n{doc_view_js}\n{local_graph_js}\n{reader_js}\n{command_palette_js}\n{mention_field_js}\n{syndication_compose_js}\n{ap_interactions_js}\n{translation_js}\n{user_home_ap_sidebar_js}\n{user_home_ap_js}\n{scribe_timeline_js}\n{app_js}\n"
    # The configuration has the values of the request, thus it stays in the page. It comes before the code that reads it.
    js_bundle = f"<script>\n{config_js}\n</script>\n{_script_tag('workspace', js_text, True)}" if linked else f"<script>\n{config_js}\n\n{js_text}</script>"
    html = html.replace("</body>", f"{js_bundle}\n</body>")
    return html


def _build_standalone_shared_html() -> str:
    """Combine static CSS/JS assets and templates/share.html into standalone _SHARED_HTML."""
    return _build_shared_html(linked=False)


def _build_shared_html(*, linked: bool) -> str:
    """The shared document page from templates/share.html: standalone, or linked to its page bundles."""
    theme_css = ui_styles.compose_style_css(ui_styles.DEFAULT_UI_STYLE, base_theme_path=_STATIC_DIR / "css" / "theme.css")
    prose_css = (_STATIC_DIR / "css" / "prose.css").read_text(encoding="utf-8")
    reader_css = (_STATIC_DIR / "css" / "reader.css").read_text(encoding="utf-8")
    local_graph_css = (_STATIC_DIR / "css" / "local_graph.css").read_text(encoding="utf-8")
    silvercord_css = (_STATIC_DIR / "css" / "silvercord.css").read_text(encoding="utf-8")
    doc_view_css = (_STATIC_DIR / "css" / "doc_view.css").read_text(encoding="utf-8")
    share_mention_css = (_STATIC_DIR / "css" / "mention_field.css").read_text(encoding="utf-8")
    share_translation_css = (_STATIC_DIR / "css" / "translation.css").read_text(encoding="utf-8")
    share_mention_js = (_STATIC_DIR / "js" / "mention_field.js").read_text(encoding="utf-8")
    doc_content_js = (_STATIC_DIR / "js" / "renderers" / "doc_content.js").read_text(encoding="utf-8")
    doc_view_js = (_STATIC_DIR / "js" / "doc_view.js").read_text(encoding="utf-8")
    api_endpoints_js = (_STATIC_DIR / "js" / "api_endpoints.js").read_text(encoding="utf-8")
    icons_js = (_STATIC_DIR / "js" / "icons.js").read_text(encoding="utf-8")
    local_graph_js = (_STATIC_DIR / "js" / "local_graph.js").read_text(encoding="utf-8")
    share_i18n_js = (_STATIC_DIR / "js" / "i18n.js").read_text(encoding="utf-8")
    translation_js = (_STATIC_DIR / "js" / "translation.js").read_text(encoding="utf-8")
    silvercord_opinions_js = (_STATIC_DIR / "js" / "silvercord_opinions.js").read_text(encoding="utf-8")
    silvercord_js = (_STATIC_DIR / "js" / "silvercord.js").read_text(encoding="utf-8")
    share_tmpl = (_TEMPLATES_DIR / "share.html").read_text(encoding="utf-8")
    time_js = (_STATIC_DIR / "js" / "time.js").read_text(encoding="utf-8")
    interaction_timing_js = (_STATIC_DIR / "js" / "interaction_timing.js").read_text(encoding="utf-8")

    css_bundle = _style_tag("share", f"\n{theme_css}\n{prose_css}\n{reader_css}\n{local_graph_css}\n{silvercord_css}\n{doc_view_css}\n{share_mention_css}\n{share_translation_css}\n", linked)
    html = re.sub(r"<link rel=stylesheet href=/static/css/[^>]+>\s*", "", share_tmpl)
    html = html.replace("</head>", f"{css_bundle}\n</head>")

    html = html.replace("<script src=/static/js/renderers/doc_content.js></script>\n", "")
    html = re.sub(r'<script src=["\']?/static/js/doc_view\.js["\']?></script>\s*', "", html)
    html = html.replace("<script src=/static/js/time.js></script>\n", "")
    html = html.replace('<script src="/static/js/interaction_timing.js"></script>\n', "")
    html = html.replace('<script src="/static/js/i18n.js"></script>\n', "")
    html = html.replace('<script src="/static/js/api_endpoints.js"></script>\n', "")
    html = html.replace('<script src="/static/js/local_graph.js"></script>\n', "")
    html = html.replace('<script src="/static/js/mention_field.js"></script>\n', "")
    html = html.replace('<script src="/static/js/translation.js"></script>\n', "")
    html = html.replace('<script src="/static/js/silvercord_opinions.js"></script>\n', "")
    html = html.replace('<script src="/static/js/silvercord.js"></script>\n', "")
    idx = html.find("<script>", html.find('id="docdata"'))
    if idx != -1:
        reader_js_text = f"\n{time_js}\n{icons_js}\n{doc_content_js}\n{doc_view_js}\n"
        # The script of the template uses these files, thus they come before it.
        html = html[:idx] + _script_tag("share-reader", reader_js_text, True) + "\n" + html[idx:] if linked else html[: idx + 8] + reader_js_text + html[idx + 8 :]
    # i18n.js reads the inline catalog of the page; translation.js gets its texts from it.
    sc_bundle = _script_tag("share", f"\n{interaction_timing_js}\n{share_i18n_js}\n{api_endpoints_js}\n{local_graph_js}\n{share_mention_js}\n{translation_js}\n{silvercord_opinions_js}\n{silvercord_js}\n", linked)
    html = html.replace("</body>", f"{sc_bundle}\n</body>")
    return html


def _build_standalone_syndication_html() -> str:
    """Combine static CSS/JS assets and templates/syndication.html into standalone SYNDICATION_HTML."""
    return _build_syndication_html(linked=False)


def _build_syndication_html(*, linked: bool) -> str:
    """The syndication page from templates/syndication.html: standalone, or linked to its page bundles."""
    theme_css = ui_styles.compose_style_css(ui_styles.DEFAULT_UI_STYLE, base_theme_path=_STATIC_DIR / "css" / "theme.css")
    prose_css = (_STATIC_DIR / "css" / "prose.css").read_text(encoding="utf-8")
    synd_css = (_STATIC_DIR / "css" / "syndication.css").read_text(encoding="utf-8")
    console_ui_css = (_STATIC_DIR / "css" / "console_ui.css").read_text(encoding="utf-8")
    doc_view_css = (_STATIC_DIR / "css" / "doc_view.css").read_text(encoding="utf-8")
    doc_content_js = (_STATIC_DIR / "js" / "renderers" / "doc_content.js").read_text(encoding="utf-8")
    doc_view_js = (_STATIC_DIR / "js" / "doc_view.js").read_text(encoding="utf-8")
    synd_live_js = (_STATIC_DIR / "js" / "syndication_live.js").read_text(encoding="utf-8")
    syndication_tmpl = (_TEMPLATES_DIR / "syndication.html").read_text(encoding="utf-8")
    synd_kb_picker = (
        '<div class="kb-picker-wrap" data-i18n-title="ws.bar.kb_title" title="${t:ws.bar.kb_title}">'
        '<label for="kb-select-control" class="sr-only" data-i18n="nav.kb_select">${t:nav.kb_select}</label>'
        '<div class="kb-select-control">'
        '<select id="kb-select-control" class="kb-select" data-i18n-title="ws.bar.kb_title" data-i18n-aria-label="nav.kb_select" title="${t:ws.bar.kb_title}" aria-label="${t:nav.kb_select}"></select>'
        '<span class="kb-caret" aria-hidden="true">▾</span>'
        "</div></div>"
    )
    synd_end_extra = (
        '<button type="button" id="btn-note-new" class="bar-ingest-btn client-only" data-i18n-title="synd.compose.new_note_title" hidden>'
        '<span data-icon="edit"></span> <span class="btn-label" data-i18n="synd.compose.new_note">${t:synd.compose.new_note}</span>'
        "</button>"
    )
    synd_hamburger_extra = (
        '<div class="app-menu-sec kb-only">'
        '<div class="app-menu-sec-title" data-i18n="synd.kb.menu.section_kb">${t:synd.kb.menu.section_kb}</div>'
        '<a id="menu-pref-link" class="app-menu-item" href="/settings/reader" data-settings-path="/settings/reader"><span class="btn-icon" data-icon="settings"></span> <span class="app-menu-label" data-i18n="synd.kb.menu.preferences">${t:synd.kb.menu.preferences}</span></a>'
        '<a class="app-menu-item" href="/settings/tags" data-settings-path="/settings/tags"><span class="btn-icon" data-icon="tag"></span> <span class="app-menu-label" data-i18n="synd.kb.menu.tags">${t:synd.kb.menu.tags}</span></a>'
        '<hr class="app-menu-sep"/>'
        '<div class="app-menu-sec-title" data-i18n="synd.kb.list_style.title">${t:synd.kb.list_style.title}</div>'
        '<button type="button" data-set-list-style="list"><span class="app-menu-label" data-list-style-label>☰</span><kbd class="app-menu-kbd">l</kbd></button>'
        '<button type="button" data-set-list-style="compact"><span class="app-menu-label" data-list-style-label>≡</span></button>'
        '<button type="button" data-set-list-style="card"><span class="app-menu-label" data-list-style-label>▤</span></button>'
        '<button type="button" data-set-list-style="roomy"><span class="app-menu-label" data-list-style-label>▭</span></button>'
        '<hr class="app-menu-sep"/>'
        '<div class="app-menu-sec-title" data-i18n="synd.kb.layout.title">${t:synd.kb.layout.title}</div>'
        '<button type="button" id="menu-layout-3pane"><span id="menu-layout-3pane-label"></span><kbd class="app-menu-kbd">m</kbd></button>'
        '<button type="button" id="menu-layout-2pane"><span id="menu-layout-2pane-label"></span></button>'
        "</div>"
    )
    synd_appbar = chrome.render_appbar_html(
        bar_id="synd-bar",
        brand_id="appbar-brand",
        brand_title_key="nav.brand_home",
        brand_extra_html="",
        center_id="synd-center",
        kb_picker_html=synd_kb_picker,
        center_tabs_mode="links",
        center_tabs_active="syndication",
        workspace_href="__SYND_WORKSPACE_HOME__",
        end_id="synd-end",
        ingest_enabled=True,
        ingest_btn_class="kb-only",
        end_extra_html=synd_end_extra,
        synd_href="/syndication",
        synd_hidden=False,
        hamburger_extra_html=synd_hamburger_extra,
        console_href="/settings/reader",
        console_label_key="nav.topbar.console",
        console_icon="settings",
        show_logout=True,
    )
    syndication_tmpl = (
        syndication_tmpl.replace("<!-- __COMMON_APPBAR__ -->", synd_appbar)
        .replace("<!-- __COMMON_CMDPALETTE__ -->", chrome.render_cmdpalette_html())
        .replace("<!-- __COMMON_INGEST_MODALS__ -->", chrome.render_ingest_modals_html())
    )
    appbar_css = (_STATIC_DIR / "css" / "appbar.css").read_text(encoding="utf-8")
    shared_ui_css = (_STATIC_DIR / "css" / "shared_ui.css").read_text(encoding="utf-8")
    shared_ui_js = (_STATIC_DIR / "js" / "shared_ui.js").read_text(encoding="utf-8")
    kb_dialogs_js = (_STATIC_DIR / "js" / "kb_dialogs.js").read_text(encoding="utf-8")
    synd_mention_css = (_STATIC_DIR / "css" / "mention_field.css").read_text(encoding="utf-8")
    ap_interactions_css = (_STATIC_DIR / "css" / "ap_interactions.css").read_text(encoding="utf-8")
    translation_css = (_STATIC_DIR / "css" / "translation.css").read_text(encoding="utf-8")
    scribe_timeline_css = (_STATIC_DIR / "css" / "scribe_timeline.css").read_text(encoding="utf-8")
    css_bundle = _style_tag("syndication", f"\n{theme_css}\n{appbar_css}\n{shared_ui_css}\n{prose_css}\n{console_ui_css}\n{synd_css}\n{doc_view_css}\n{synd_mention_css}\n{ap_interactions_css}\n{translation_css}\n{scribe_timeline_css}\n", linked)
    html = re.sub(r'<link rel="stylesheet" href="/static/css/[^>]+>\s*', "", syndication_tmpl)
    html = html.replace("</head>", f"{css_bundle}\n</head>", 1)
    i18n_js = (_STATIC_DIR / "js" / "i18n.js").read_text(encoding="utf-8")
    time_js = (_STATIC_DIR / "js" / "time.js").read_text(encoding="utf-8")
    api_endpoints_js = (_STATIC_DIR / "js" / "api_endpoints.js").read_text(encoding="utf-8")
    appbar_js = (_STATIC_DIR / "js" / "appbar.js").read_text(encoding="utf-8")
    ingest_dialogs_js = (_STATIC_DIR / "js" / "ingest_dialogs.js").read_text(encoding="utf-8")
    command_palette_js = (_STATIC_DIR / "js" / "command_palette.js").read_text(encoding="utf-8")
    console_ui_js = (_STATIC_DIR / "js" / "console_ui.js").read_text(encoding="utf-8")
    scribe_timeline_js = (_STATIC_DIR / "js" / "scribe_timeline.js").read_text(encoding="utf-8")
    console_kb_js = (_STATIC_DIR / "js" / "console_kb.js").read_text(encoding="utf-8")
    console_alias_correction_js = (_STATIC_DIR / "js" / "console_alias_correction.js").read_text(encoding="utf-8")
    console_document_merge_js = (_STATIC_DIR / "js" / "console_document_merge.js").read_text(encoding="utf-8")
    console_layers_js = (_STATIC_DIR / "js" / "console_layers.js").read_text(encoding="utf-8")
    synd_client_js = (_STATIC_DIR / "js" / "syndication_client.js").read_text(encoding="utf-8")
    synd_feeds_js = (_STATIC_DIR / "js" / "syndication_feeds.js").read_text(encoding="utf-8")
    synd_mediation_js = (_STATIC_DIR / "js" / "syndication_mediation.js").read_text(encoding="utf-8")
    synd_compose_js = (_STATIC_DIR / "js" / "syndication_compose.js").read_text(encoding="utf-8")
    synd_mention_js = (_STATIC_DIR / "js" / "mention_field.js").read_text(encoding="utf-8")
    ap_interactions_js = (_STATIC_DIR / "js" / "ap_interactions.js").read_text(encoding="utf-8")
    translation_js = (_STATIC_DIR / "js" / "translation.js").read_text(encoding="utf-8")
    icons_js = (_STATIC_DIR / "js" / "icons.js").read_text(encoding="utf-8")
    interaction_timing_js = (_STATIC_DIR / "js" / "interaction_timing.js").read_text(encoding="utf-8")
    html = re.sub(r'<script src="/static/js/[^"]+"></script>\s*', "", html)
    js_bundle = _script_tag("syndication", f"\n{interaction_timing_js}\n{i18n_js}\n{time_js}\n{api_endpoints_js}\n{icons_js}\n{appbar_js}\n{shared_ui_js}\n{kb_dialogs_js}\n{ingest_dialogs_js}\n{command_palette_js}\n{console_ui_js}\n{scribe_timeline_js}\n{console_kb_js}\n{console_alias_correction_js}\n{console_document_merge_js}\n{console_layers_js}\n{doc_content_js}\n{doc_view_js}\n{synd_live_js}\n{synd_mention_js}\n{synd_compose_js}\n{ap_interactions_js}\n{translation_js}\n{synd_feeds_js}\n{synd_mediation_js}\n{synd_client_js}\n", linked)
    html = html.replace("</body>", f"{js_bundle}\n</body>", 1)
    return html


WORKSPACE_HTML: str = _build_standalone_workspace_html()
_SHARED_HTML: str = _build_standalone_shared_html()
SYNDICATION_HTML: str = _build_standalone_syndication_html()
WORKSPACE_PAGE_HTML: str = _build_workspace_html(linked=True)
_SHARED_PAGE_HTML: str = _build_shared_html(linked=True)
SYNDICATION_PAGE_HTML: str = _build_syndication_html(linked=True)


def reload_ui_style_bundles() -> None:
    """Rebuild all page bundles and cached HTML strings with the active UI style CSS."""
    global WORKSPACE_HTML, _SHARED_HTML, SYNDICATION_HTML, WORKSPACE_PAGE_HTML, _SHARED_PAGE_HTML, SYNDICATION_PAGE_HTML
    BUNDLE_ASSETS.clear()
    WORKSPACE_HTML = _build_standalone_workspace_html()
    _SHARED_HTML = _build_standalone_shared_html()
    SYNDICATION_HTML = _build_standalone_syndication_html()
    WORKSPACE_PAGE_HTML = _build_workspace_html(linked=True)
    _SHARED_PAGE_HTML = _build_shared_html(linked=True)
    SYNDICATION_PAGE_HTML = _build_syndication_html(linked=True)


def localize_page(page_html: str, locale: str, translate: Callable[[str], str] | None = None) -> str:
    """Resolve translation slots in ``page_html`` using ``locale`` and ``translate``."""

    def _slot(match: re.Match[str]) -> str:
        kind, key = match.group(1), match.group(2)
        if kind is None:
            return locale
        text = translate(key) if translate is not None else key
        if kind == "t":
            return _html.escape(text, quote=True)
        return _json.dumps(text, ensure_ascii=False).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")

    return _PAGE_SLOT.sub(_slot, page_html)


def render_shared_page(bundle_html: str, *, doc: dict[str, Any], ga_id: str = "", base_url: str = "", share_token: str = "", site_name: str = "Claire Bible", is_media: bool = False, can_access_raw: bool = False) -> str:
    """Fill slots in a localized shared-document bundle from plain document data."""
    doc_copy = dict(doc or {})
    doc_copy["can_access_raw"] = bool(can_access_raw)
    raw_url = doc_copy.get("url")
    if raw_url and not str(raw_url).lower().startswith(("http://", "https://")):
        doc_copy["url"] = None
    raw_canon = doc_copy.get("canonical_url")
    if raw_canon and not str(raw_canon).lower().startswith(("http://", "https://")):
        doc_copy["canonical_url"] = None
    if isinstance(doc_copy.get("presentation_pdf"), dict):
        pres = dict(doc_copy["presentation_pdf"])
        if pres.get("public_url") and not str(pres["public_url"]).lower().startswith(("http://", "https://")):
            pres["public_url"] = None
        doc_copy["presentation_pdf"] = pres

    doc_id = str(doc_copy.get("id", "") or "").strip()
    ga_tag = render_ga_tag(ga_id, doc_id=doc_id)
    og_tags = render_open_graph_tags(doc_copy, base_url=base_url, share_token=share_token, settings=SimpleNamespace(site_name=site_name), is_media=is_media)
    doc_copy.pop("nodes", None)

    raw_summary = str(doc_copy.get("summary") or doc_copy.get("detail") or "").strip()
    esc_summary = _html.escape(raw_summary).replace("\n", "<br/>")
    fallback_body = esc_summary
    if not fallback_body:
        plain = re.sub(r"<[^>]*>", " ", str(doc_copy.get("detail_html") or ""))
        plain = re.sub(r"\s+", " ", _html.unescape(plain)).strip()
        fallback_body = _html.escape(plain)
    fallback_body_html = f"<p>{fallback_body}</p>" if fallback_body else ""

    title = (doc_copy.get("title") or "공유 문서").replace("<", "").replace(">", "")
    esc_title = _html.escape(title)
    semantic_fallback = (
        "<noscript>"
        '<article class="cb-semantic-content" style="max-width:860px;margin:2rem auto;padding:1.5rem;line-height:1.7;">'
        f"<h1>{esc_title}</h1>"
        f'<div class="cb-semantic-body">{fallback_body_html}</div>'
        "</article>"
        "</noscript>"
    )

    data = _json.dumps(doc_copy, ensure_ascii=False).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    return (
        bundle_html.replace("__DATA__", data)
        .replace("__TITLE__", title)
        .replace("<!-- __GA_TAG__ -->", ga_tag)
        .replace("<!-- __OG_TAGS__ -->", og_tags)
        .replace("<!-- __SEMANTIC_FALLBACK__ -->", semantic_fallback)
    )


def render_workspace_page(bundle_html: str, *, base_url: str, repo: str, ga_tag: str, catalog_json: str, kb_mode: str, kbs_json_safe: str, picker_style_attr: str, picker_title_attr: str, select_style_attr: str, plain_style_attr: str, plain_label: str, api_base: str, root_base: str, storage_key: str, api_provider_available: bool = True) -> str:
    """Fill slots in a localized workspace bundle from plain DTO values."""
    res = (
        bundle_html.replace("__SOURCE_BASE_URL__", base_url)
        .replace("__GITHUB_REPOSITORY__", repo)
        .replace("<!-- __GA_TAG__ -->", ga_tag)
        .replace("<!-- __I18N_CATALOG__ -->", f'<script id="claire-i18n-catalog" type="application/json">{catalog_json}</script>')
        .replace("__KB_MODE__", kb_mode)
        .replace("__API_PROVIDER_AVAILABLE__", "true" if api_provider_available else "false")
        .replace("__KBS_JSON__", kbs_json_safe)
        .replace("__THEME_PICKER_STYLE_ATTR__", picker_style_attr)
        .replace("__THEME_PICKER_TITLE_ATTR__", picker_title_attr)
        .replace("__THEME_SELECT_STYLE_ATTR__", select_style_attr)
        .replace("__THEME_PLAIN_STYLE_ATTR__", plain_style_attr)
        .replace("__THEME_PLAIN_LABEL__", plain_label)
        .replace("__CLAIRE_API_BASE__", api_base)
        .replace("__CLAIRE_ROOT_BASE__", root_base)
        .replace("__CLAIRE_STORAGE_KEY__", storage_key)
    )
    if '<meta name="claire-api-base"' not in res:
        meta_tags = (
            f'<meta name="claire-api-base" content="{api_base}"/>\n'
            f'<meta name="claire-root-base" content="{root_base}"/>\n'
            f'<meta name="claire-storage-key" content="{storage_key}"/>'
        )
        res = res.replace("<head>", f"<head>\n{meta_tags}")
    return res


def render_syndication_page(
    bundle_html: str,
    *,
    base_url: str,
    repo: str,
    ga_tag: str,
    kb_mode: str,
    active_kb_id: str,
    safe_scope: str,
    kbs_json_safe: str,
    storage_key: str,
    catalog_json: str,
    home_url: str | None = None,
    is_admin_viewer: bool = False,
    api_provider_available: bool = True,
    console_bootstrap_json: str = "{}",
    admin_panels_html: str = "",
    admin_scripts_html: str = "",
) -> str:
    """Fill slots in a localized syndication bundle from plain DTO values."""
    rendered = (
        bundle_html.replace("__SOURCE_BASE_URL__", base_url)
        .replace("__GITHUB_REPOSITORY__", repo)
        .replace("<!-- __GA_TAG__ -->", ga_tag)
        .replace("__KB_MODE__", kb_mode)
        .replace("__ACTIVE_KB_ID__", active_kb_id)
        .replace("__AUTH_SCOPE__", safe_scope)
        .replace("__API_PROVIDER_AVAILABLE__", "true" if api_provider_available else "false")
        .replace("__IS_ADMIN_VIEWER__", "true" if is_admin_viewer else "false")
        .replace("__KBS_JSON__", kbs_json_safe)
        .replace("__CLAIRE_STORAGE_KEY__", storage_key)
        .replace("<!-- __CONSOLE_BOOTSTRAP__ -->", f'<script id="console-bootstrap" type="application/json">{console_bootstrap_json}</script>')
        .replace("<!-- __I18N_CATALOG__ -->", f'<script id="claire-i18n-catalog" type="application/json">{catalog_json}</script>')
        .replace("<!-- __SYNDICATION_ADMIN_PANELS__ -->", admin_panels_html if is_admin_viewer else "")
        .replace("<!-- __SYNDICATION_ADMIN_SCRIPTS__ -->", admin_scripts_html if is_admin_viewer else "")
    )
    resolved_home = home_url or "/"
    resolved_home_slash = resolved_home if resolved_home.endswith("/") else f"{resolved_home}/"
    rendered = rendered.replace("__SYND_WORKSPACE_HOME__/", resolved_home_slash).replace("__SYND_WORKSPACE_HOME__", resolved_home)
    if is_admin_viewer:
        rendered = rendered.replace(
            '<a id="consolelinkbtn" class="app-menu-item" href="/settings/reader"',
            '<a id="consolelinkbtn" class="app-menu-item" href="/admin"',
        )
    return rendered
