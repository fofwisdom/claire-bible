"""Request-aware page hydration connecting Claire data to Bible bundles.

The pages of a request use the linked form of each page (``bible.web.pages``): the CSS and the JS are page bundles that the static file handler sends.
"""

from __future__ import annotations

from functools import lru_cache
import html as _html
import json as _json
from pathlib import Path
from typing import Any

from bible import STATIC_DIR as _STATIC_DIR
from bible import TEMPLATES_DIR as _TEMPLATES_DIR
from bible.web import metadata as _metadata
from bible.web import pages as _bible_pages
from bible.web.pages import BUNDLE_ASSETS, SYNDICATION_HTML, SYNDICATION_PAGE_HTML, WORKSPACE_HTML, WORKSPACE_PAGE_HTML, _SHARED_HTML, _SHARED_PAGE_HTML
from claire.api.time_zone_context import with_root_time_zone
from claire.i18n import browser_catalog_json, get_locale, t

__all__ = [
    "BUNDLE_ASSETS",
    "SYNDICATION_HTML",
    "WORKSPACE_HTML",
    "_SHARED_HTML",
    "_STATIC_DIR",
    "_TEMPLATES_DIR",
    "_shared_html_for",
    "_syndication_html_for",
    "_workspace_html_for",
    "localize_page",
    "reload_ui_style_bundles",
    "render_syndication_html",
    "render_workspace_html",
    "shared_html",
]


def localize_page(page_html: str, locale: str) -> str:
    """Resolve translation slots in ``page_html`` for ``locale``."""
    return _bible_pages.localize_page(page_html, locale, lambda key: t(key, locale=locale))  # type: ignore[arg-type]


@lru_cache(maxsize=None)
def _workspace_html_for(locale: str) -> str:
    return localize_page(WORKSPACE_PAGE_HTML, locale)


@lru_cache(maxsize=None)
def _syndication_html_for(locale: str) -> str:
    return localize_page(SYNDICATION_PAGE_HTML, locale)


@lru_cache(maxsize=None)
def _shared_html_for(locale: str) -> str:
    catalog = browser_catalog_json(locale, scope="share")  # type: ignore[arg-type]
    return localize_page(_SHARED_PAGE_HTML, locale).replace("<!-- __I18N_CATALOG__ -->", f'<script id="claire-i18n-catalog" type="application/json">{catalog}</script>', 1)


def reload_ui_style_bundles() -> None:
    """Rebuild Bible page bundles and clear localized page caches."""
    global WORKSPACE_HTML, SYNDICATION_HTML, _SHARED_HTML, WORKSPACE_PAGE_HTML, SYNDICATION_PAGE_HTML, _SHARED_PAGE_HTML
    _bible_pages.reload_ui_style_bundles()
    WORKSPACE_HTML = _bible_pages.WORKSPACE_HTML
    SYNDICATION_HTML = _bible_pages.SYNDICATION_HTML
    _SHARED_HTML = _bible_pages._SHARED_HTML
    WORKSPACE_PAGE_HTML = _bible_pages.WORKSPACE_PAGE_HTML
    SYNDICATION_PAGE_HTML = _bible_pages.SYNDICATION_PAGE_HTML
    _SHARED_PAGE_HTML = _bible_pages._SHARED_PAGE_HTML
    _workspace_html_for.cache_clear()
    _syndication_html_for.cache_clear()
    _shared_html_for.cache_clear()


def shared_html(doc: dict, settings: Any = None, *, base_url: str = "", share_token: str = "", can_access_raw: bool = False) -> str:
    """Render a standalone shared-document reading page for ``doc``."""
    if isinstance(settings, str):
        ga_id = settings
        resolved_base_url = base_url
        site_name = "Claire Bible"
    elif settings is None:
        from claire.core.config import get_settings

        s = get_settings()
        ga_id = str(getattr(s, "ga_measurement_id", "") or "").strip()
        resolved_base_url = base_url or getattr(s, "public_url", "")
        site_name = getattr(s, "site_name", "Claire Bible")
    else:
        ga_id = str(getattr(settings, "ga_measurement_id", "") or "").strip()
        resolved_base_url = base_url or getattr(settings, "public_url", "")
        site_name = getattr(settings, "site_name", "Claire Bible")

    from claire.ingest.source_types import is_media_source_type

    src_type = str((doc or {}).get("source_type") or "").strip().lower()
    return with_root_time_zone(_bible_pages.render_shared_page(
        _shared_html_for(get_locale()),
        doc=doc,
        ga_id=ga_id,
        base_url=resolved_base_url,
        share_token=share_token,
        site_name=site_name,
        is_media=is_media_source_type(src_type),
        can_access_raw=can_access_raw,
    ))


def render_workspace_html(settings: Any = None, *, include_private: bool = True, kb: Any | None = None, host: str | None = None, request: Any | None = None, bootstrap: dict[str, str] | None = None, account_id: int | None = None) -> str:
    """Hydrate settings, knowledge bases, and locale data into the workspace HTML."""
    if settings is None:
        from claire.core.config import get_settings

        s = get_settings()
    else:
        s = settings
    repo = getattr(s, "effective_github_repository", getattr(s, "github_repository", "fofwisdom/claire-bible"))
    base_url = getattr(s, "effective_source_base_url", getattr(s, "source_base_url", f"https://github.com/{repo}"))
    if not base_url:
        base_url = f"https://github.com/{repo}"
    if kb is not None:
        ga_id = str(getattr(kb, "ga_measurement_id", "") or "").strip()
    else:
        ga_id = str(getattr(s, "ga_measurement_id", "") or "").strip()
    kb_id = getattr(kb, "id", None) if kb else None
    theme_label = getattr(kb, "label", "") if kb else ""
    ga_tag = _metadata.render_ga_tag(ga_id, kb_id=kb_id, theme_label=theme_label)

    if account_id is None and request is not None:
        try:
            from claire.api.namespace import request_namespace

            ns = request_namespace(request)
            if ns is not None and getattr(ns, "account_id", None) is not None:
                account_id = ns.account_id
        except Exception:
            try:
                from claire.api.security import request_namespace

                ns = request_namespace(request)
                if ns is not None and getattr(ns, "account_id", None) is not None:
                    account_id = ns.account_id
            except Exception:
                pass
    if account_id is None and kb is not None and getattr(kb, "account_id", None) is not None:
        account_id = kb.account_id
    if account_id is None:
        account_id = 1

    kb_mode = "multi"
    if getattr(s, "db_file", None) is not None or getattr(s, "db_path", None) is not None:
        from claire.store.knowledge_base import get_kb_manager

        tm = get_kb_manager(s)
        owned = tm.list_selectable_kbs(account_id)
        if include_private:
            filtered = owned
        else:
            cleaned_host = ""
            if host:
                cleaned_host = str(host).strip().lower()
                if ":" in cleaned_host:
                    cleaned_host = cleaned_host.split(":", 1)[0].strip()

            if cleaned_host and cleaned_host in getattr(tm, "_fqdn_to_kb_id", {}):
                dedicated_tid = tm._fqdn_to_kb_id[cleaned_host]
                if dedicated_tid is not None:
                    filtered = [t_item for t_item in owned if t_item.id == dedicated_tid and t_item.is_public]
                else:
                    filtered = [t_item for t_item in owned if t_item.is_public and (not t_item.fqdn or t_item.is_personal)]
            else:
                filtered = [t_item for t_item in owned if t_item.is_public and (not t_item.fqdn or t_item.is_personal)]
        kbs_list = [t_item.to_dict() for t_item in filtered]
    else:
        from claire.store.knowledge_base import personal_kb_label

        kbs_list = [
            {
                "id": 0,
                "seq": 0,
                "label": personal_kb_label(),
                "description": "",
                "db_path": "",
                "is_personal": True,
                "is_public": False,
                "knowledge_type": None,
                "fqdn": "",
                "ga_measurement_id": "",
                "presentation_enabled": False,
            }
        ]
    kbs_json = _json.dumps(kbs_list, ensure_ascii=False)
    kbs_json_safe = kbs_json.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")

    if bootstrap is None and request is not None:
        try:
            from claire.api.namespace import shell_bootstrap

            bootstrap = shell_bootstrap(request)
        except Exception:
            bootstrap = None

    if bootstrap is None:
        bootstrap = {
            "api-base": "/",
            "root-base": "/",
            "storage-key": "anon",
        }

    api_base = _html.escape(bootstrap.get("api-base", "/"), quote=True)
    root_base = _html.escape(bootstrap.get("root-base", "/"), quote=True)
    storage_key = _html.escape(bootstrap.get("storage-key", "anon"), quote=True)

    is_fqdn = False
    if kb and getattr(kb, "fqdn", None) and host:
        hostname = host.split(":", 1)[0].strip().lower()
        if kb.fqdn.strip().lower() == hostname:
            is_fqdn = True

    if is_fqdn:
        picker_style_attr = 'style="display:inline-flex"'
        picker_title_attr = f'title="{_html.escape(t("ws.bar.kb_current", label=getattr(kb, "label", "") or ""), quote=True)}"'
        select_style_attr = 'style="display:none"'
        plain_style_attr = 'style="display:inline-flex"'
        plain_label = _html.escape(getattr(kb, "label", None) or "")
    else:
        if len(kbs_list) > 1:
            picker_style_attr = 'style="display:inline-flex"'
        else:
            picker_style_attr = 'style="display:none"'
        picker_title_attr = f'title="{_html.escape(t("ws.bar.kb_title"), quote=True)}"'
        select_style_attr = ""
        plain_style_attr = 'style="display:none"'
        plain_label = ""

    viewer_account_id: int | None = None
    viewer_is_anonymous = False
    if request is not None:
        try:
            from claire.api.principal import request_principal

            principal = request_principal(request)
            viewer_is_anonymous = getattr(principal, "scope", "anonymous") == "anonymous"
            if principal.account_id is not None:
                viewer_account_id = int(principal.account_id)
            elif not viewer_is_anonymous:
                viewer_account_id = account_id
        except Exception:
            viewer_account_id = account_id
    else:
        viewer_account_id = account_id

    if viewer_is_anonymous:
        api_provider_available = True
    else:
        from claire.accounts.provider_view import account_has_api_provider

        api_provider_available = account_has_api_provider(s, account_id=viewer_account_id, db_path=getattr(s, "db_file", None))

    return with_root_time_zone(_bible_pages.render_workspace_page(
        _workspace_html_for(get_locale()),
        base_url=base_url,
        repo=repo,
        ga_tag=ga_tag,
        catalog_json=browser_catalog_json(),
        kb_mode=kb_mode,
        kbs_json_safe=kbs_json_safe,
        picker_style_attr=picker_style_attr,
        picker_title_attr=picker_title_attr,
        select_style_attr=select_style_attr,
        plain_style_attr=plain_style_attr,
        plain_label=plain_label,
        api_base=api_base,
        root_base=root_base,
        storage_key=storage_key,
        api_provider_available=api_provider_available,
    ))


def _theme_zero_number(settings: Any) -> str | None:
    """Return the external decimal number string for knowledge base 0, or None."""
    from claire.core import ids
    from claire.store.knowledge_base import KnowledgeBaseNotFound, get_kb_manager

    try:
        number = get_kb_manager(settings).get_kb(0).number
    except KnowledgeBaseNotFound:
        return None
    return ids.format_public_id(number) if number is not None else None


def _render_syndication_bundle(bundle_html: str, settings: Any = None, *, include_private: bool = True, theme: Any | None = None, host: str | None = None, auth_scope: str = "owner", request: Any | None = None) -> str:
    """Populate settings, themes, and account tokens for the Syndication HTML bundle."""
    if settings is None:
        from claire.core.config import get_settings

        s = get_settings()
    else:
        s = settings
    repo = getattr(s, "effective_github_repository", getattr(s, "github_repository", "fofwisdom/claire-bible"))
    base_url = getattr(s, "effective_source_base_url", getattr(s, "source_base_url", f"https://github.com/{repo}"))
    if not base_url:
        base_url = f"https://github.com/{repo}"
    if theme is not None:
        ga_id = str(getattr(theme, "ga_measurement_id", "") or "").strip()
    else:
        ga_id = str(getattr(s, "ga_measurement_id", "") or "").strip()
    kb_id = getattr(theme, "id", None) if theme else None
    theme_label = getattr(theme, "label", "") if theme else ""
    ga_tag = _metadata.render_ga_tag(ga_id, kb_id=kb_id, theme_label=theme_label)

    caller_account_id: int | None = None
    is_network_mode = False
    is_admin_viewer = False
    account_username: str | None = None
    if request is not None:
        try:
            from claire.api.accounts_routes.admin import is_admin
            from claire.api.namespace import request_namespace
            from claire.api.principal import request_principal

            ns = request_namespace(request)
            if ns is not None:
                is_network_mode = ns.mode == "network"
                caller_account_id = ns.account_id
            principal = request_principal(request)
            is_admin_viewer = is_admin(principal)
            if caller_account_id is None and principal.account_id is not None:
                caller_account_id = principal.account_id
            if caller_account_id is None and not is_network_mode and getattr(principal, "scope", "anonymous") != "anonymous":
                caller_account_id = 1
        except Exception:
            pass

    theme_mode = "multi"
    safe_scope = _html.escape(str(auth_scope or "owner"), quote=True)
    bootstrap: dict[str, str] | None = None
    if request is not None:
        from claire.api.namespace import shell_bootstrap

        bootstrap = shell_bootstrap(request)
    raw_storage_key = (bootstrap or {}).get("storage-key", "anon")
    joined_kb_ids: set[int] = set()
    if caller_account_id is not None and getattr(s, "db_file", None):
        try:
            from claire.store import accounts as accounts_store
            from claire.store import db as dbm
            from claire.store import kb_collab

            conn = dbm.connect_existing(s.db_file, readonly=True)
            try:
                acc = accounts_store.AccountStore(conn).get(int(caller_account_id))
                if raw_storage_key == "anon":
                    raw_storage_key = f"a{acc.public_id}"
                account_username = acc.username
                if is_network_mode:
                    joined_kb_ids = set(kb_collab.account_memberships(conn, int(caller_account_id), state="active"))
            finally:
                conn.close()
        except Exception:
            pass
    storage_key = _html.escape(raw_storage_key, quote=True)
    home_url = _html.escape(f"/@{account_username}/", quote=True) if (is_network_mode and account_username) else None

    from claire.store.knowledge_base import get_kb_manager

    tm = get_kb_manager(s)
    raw_themes = tm.list_kbs(include_private=include_private, host=host)
    if is_network_mode and caller_account_id is not None:
        # Include caller-owned KBs first, then active joined shared KBs; exclude unjoined shared KBs.
        owned_kbs = sorted(
            (t_item for t_item in raw_themes if getattr(t_item, "account_id", 1) == caller_account_id),
            key=lambda t_item: (0 if getattr(t_item, "is_personal", False) else 1, int(getattr(t_item, "id", 0))),
        )
        joined_kbs = [
            t_item
            for t_item in raw_themes
            if getattr(t_item, "is_shared", False) and int(getattr(t_item, "id", -1)) in joined_kb_ids
        ]
        raw_themes = [*owned_kbs, *joined_kbs]
    else:
        raw_themes = sorted(
            raw_themes,
            key=lambda t_item: (0 if getattr(t_item, "is_personal", False) else 1, int(getattr(t_item, "id", 0))),
        )
    themes_list = [t_item.to_dict() for t_item in raw_themes]
    themes_json = _json.dumps(themes_list, ensure_ascii=False)
    themes_json_safe = themes_json.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    active_kb_id = str(kb_id if kb_id is not None else (themes_list[0]["id"] if themes_list else 0))

    viewer_account_id: int | None = caller_account_id
    if request is not None:
        try:
            from claire.api.principal import request_principal

            req_principal = request_principal(request)
            if req_principal.account_id is not None:
                viewer_account_id = int(req_principal.account_id)
        except Exception:
            pass
    if auth_scope in ("owner", "write"):
        from claire.accounts.provider_view import account_has_api_provider

        api_provider_available = account_has_api_provider(s, account_id=viewer_account_id, db_path=getattr(s, "db_file", None))
    else:
        api_provider_available = False

    kb_number: str | None = None
    if theme is not None and getattr(theme, "is_shared", False) and getattr(theme, "number", None) is not None:
        from claire.core import ids

        kb_number = ids.format_public_id(int(theme.number))
    console_bootstrap = {
        "area": "syndication",
        "section": "syndication",
        "is_admin": bool(is_admin_viewer),
        "embedded_in_syndication": True,
        "kb_number": kb_number,
    }
    console_bootstrap_json = _json.dumps(console_bootstrap, ensure_ascii=False).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    admin_panels_html = ""
    admin_scripts_html = ""
    if is_admin_viewer:
        from claire.api.accounts_routes.console_ui import console_host

        oversight_host = console_host(
            "admin-kb-host",
            panel_host="admin:kb",
            outer_id="admin-kb-card",
            attrs={"aria-label": t("console.section.moderation.kb.title")},
        )
        themes_host = console_host(
            "admin-themes-host",
            loading_text=t("console.common.loading"),
            panel_host="admin:themes",
            outer_id="admin-themes-card",
            attrs={"aria-label": t("console.section.moderation.themes.title")},
        )
        admin_panels_html = (
            f'<section id="mediate-oversight-panel" class="synd-embedded-console console-shell" hidden>{oversight_host}</section>'
            f'<section id="mediate-themes-panel" class="synd-embedded-console console-shell" hidden>{themes_host}</section>'
        )
        admin_scripts_html = '<script src="/static/js/console_admin.js" defer></script>'

    return with_root_time_zone(_bible_pages.render_syndication_page(
        bundle_html,
        base_url=base_url,
        repo=repo,
        ga_tag=ga_tag,
        kb_mode=theme_mode,
        active_kb_id=active_kb_id,
        safe_scope=safe_scope,
        kbs_json_safe=themes_json_safe,
        storage_key=storage_key,
        catalog_json=browser_catalog_json(scope="console_admin" if is_admin_viewer else "console"),
        home_url=home_url,
        is_admin_viewer=is_admin_viewer,
        api_provider_available=api_provider_available,
        console_bootstrap_json=console_bootstrap_json,
        admin_panels_html=admin_panels_html,
        admin_scripts_html=admin_scripts_html,
    ))


def render_syndication_html(settings: Any = None, *, include_private: bool = True, theme: Any | None = None, host: str | None = None, auth_scope: str = "owner", request: Any | None = None) -> str:
    """Return rendered live Syndication UI HTML."""
    return _render_syndication_bundle(
        _syndication_html_for(get_locale()),
        settings,
        include_private=include_private,
        theme=theme,
        host=host,
        auth_scope=auth_scope,
        request=request,
    )
