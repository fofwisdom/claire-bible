"""Outbound renderer port contracts and explicit configuration registry."""

from __future__ import annotations

from collections.abc import Callable
from collections.abc import Mapping
from collections.abc import Sequence
from pathlib import Path
from threading import RLock
from typing import Any, Protocol, runtime_checkable
from zoneinfo import ZoneInfo

__all__ = [
    "DocumentRendererPort",
    "RendererNotConfiguredError",
    "SlideRendererPort",
    "WebUIRendererPort",
    "configure_ports",
    "get_document_renderer",
    "get_slide_renderer",
    "get_web_ui_renderer",
    "ports_configured",
    "reset_ports",
]


class RendererNotConfiguredError(RuntimeError):
    """Raised when code reads a renderer port before configuration."""


@runtime_checkable
class DocumentRendererPort(Protocol):
    """Port contract for document rendering, export, and media URL transformation."""

    renderer_revision: int

    def render_to_html(self, raw: str, format: str = "adoc") -> str:
        """Render document markup into HTML."""
        ...

    def document_markdown(self, document: dict[str, Any], *, zone: ZoneInfo | None) -> str:
        """Export one document record as Markdown. ``zone`` is the time zone of the account that asks for it; ``None`` gives UTC dates."""
        ...

    def transform_media_urls_in_html(self, html_content: str, viewer: Any | None = None, *, is_public: bool = True, account_id: int = 1, kb_id: int = 0, visibility_epoch: int = 1, roles: Any | None = None, token_signer: Callable[..., str] | None = None, expires_in: int = 3600) -> str:
        """Rewrite media references in HTML for the target host and visibility."""
        ...


@runtime_checkable
class SlideRendererPort(Protocol):
    """Port contract for slide preprocessing, compilation, HUD injection, and views."""

    def prepare_presentation_adoc_for_compile(self, adoc: str, *, theme: str = "night", transition: str = "slide", customcss: str | None = "/static/css/reveal-claire.css", revealjsdir: str | None = "/static/vendor/reveal.js") -> str:
        """Prepare AsciiDoc slide source for reveal.js compilation."""
        ...

    def compile_presentation_html(self, adoc_content: str, output_path: Path, *, timeout_sec: float = 30.0, doc_id: str | None = None, theme: str | None = None, transition: str | None = None) -> Any:
        """Compile AsciiDoc slide source into a reveal.js HTML file."""
        ...

    def find_asciidoctor_executable(self) -> list[str] | None:
        """Find the asciidoctor command line, or return None if unavailable."""
        ...

    def inject_hud_toolbar(self, html_content: str) -> str:
        """Inject the presentation HUD toolbar into compiled reveal.js HTML."""
        ...

    def needs_hud_upgrade(self, html_content: str) -> bool:
        """Return True when compiled reveal.js HTML needs HUD injection or upgrade."""
        ...

    def render_unready_presentation_page(self, *, title: str, status: str, back_url: str | None = None, error_message: str | None = None) -> str:
        """Render the guidance HTML page when a presentation is not ready."""
        ...

    def validate_presentation_style(self, theme: str, transition: str) -> None:
        """Raise ``ValueError`` when the reveal.js theme or transition is not a known value."""
        ...

    def nonce_trusted_deck_scripts(self, html_content: str, nonce: str) -> str:
        """Give the script nonce only to the scripts of the converter and the HUD, never to a script inside the slides."""
        ...


@runtime_checkable
class WebUIRendererPort(Protocol):
    """Port contract for web UI chrome, favicons, and page bundle rendering."""

    static_dir: Path
    templates_dir: Path
    # Name of each page bundle -> (content, media type). The pages name them as ``/static/bundle/<name>``.
    bundle_assets: Mapping[str, tuple[bytes, str]]

    def render_favicon_head_tags(self, *, base_url: str = "", include_pwa_register: bool = True) -> str:
        """Render favicon and PWA metadata tags."""
        ...

    def inject_favicon_head_tags(self, html_content: str, *, base_url: str = "", include_pwa_register: bool = True) -> str:
        """Insert favicon metadata tags into an HTML document."""
        ...

    def get_scalar_favicon_config(self, *, base_url: str = "") -> dict[str, Any]:
        """Return favicon settings for the Scalar API reference page."""
        ...

    def render_appbar_html(self, *, bar_id: str = "bar", brand_id: str = "appbar-brand", brand_title_key: str = "nav.brand_home", primary_nav_active: str = "", show_primary_nav: bool = True, brand_extra_html: str = "", center_id: str = "appbar-center", kb_picker_html: str = "", kb_picker_items: Sequence[tuple[str, str]] = (), kb_picker_selected: str = "", center_tabs_mode: str = "", center_tabs_active: str = "", workspace_href: str = "/", center_extra_html: str = "", end_id: str = "appbar-end", ingest_enabled: bool = False, ingest_disabled: bool = False, ingest_hidden: bool = False, ingest_btn_class: str = "", end_extra_html: str = "", synd_href: str = "/syndication", synd_hidden: bool = False, hamburger_extra_html: str = "", moderation_href: str = "", moderation_label_key: str = "nav.topbar.moderation", moderation_icon: str = "shield", moderation_current: bool = False, moderation_hidden: bool = False, console_href: str = "/account", console_label_key: str = "nav.topbar.console", console_icon: str = "settings", console_current: bool = False, console_hidden: bool = False, show_logout: bool = True, logout_hidden: bool = False) -> str:
        """Render the shared top application bar HTML."""
        ...

    def render_cmdpalette_html(self) -> str:
        """Render the command palette dialog HTML."""
        ...

    def render_ingest_modals_html(self) -> str:
        """Render the ingest, re-ingest, and regeneration modal dialogs HTML."""
        ...

    def render_graph_html(self, settings: Any = None, *, include_private: bool = True, theme: Any | None = None, host: str | None = None, request: Any | None = None, bootstrap: dict[str, str] | None = None, account_id: int | None = None) -> Any:
        """Render the main workspace graph HTML."""
        ...

    def render_syndication_html(self, settings: Any = None, *, include_private: bool = True, theme: Any | None = None, host: str | None = None, auth_scope: str = "owner", request: Any | None = None) -> Any:
        """Render the syndication workspace HTML."""
        ...

    def shared_html(self, doc: dict[str, Any], settings: Any = None, *, base_url: str = "", share_token: str = "", can_access_raw: bool = False) -> Any:
        """Render the public shared document HTML."""
        ...

    def link_preview_card(self, doc: dict[str, Any], *, base_url: str = "") -> dict[str, str]:
        """Return ``title``, ``description``, ``image``, and ``card`` of the Open Graph tags of the shared document page of ``doc``."""
        ...

    def list_ui_themes(self) -> list[dict[str, str]]:
        """Return installed UI theme metadata dicts (``id``, ``name``, ``description``, ``author``, ``version``)."""
        ...

    def is_valid_ui_theme_id(self, theme_id: str) -> bool:
        """Return True when ``theme_id`` is ``default`` or an installed built-in theme slug."""
        ...

    def theme_override_href(self, theme_id: str) -> str | None:
        """Return the versioned stylesheet URL for ``theme_id``, or None for ``default`` or invalid IDs."""
        ...

    def compose_theme_css(self, theme_id: str = "default") -> str:
        """Return base ``theme.css`` text for ``default``, or with the specified UI theme overrides appended."""
        ...


_LOCK = RLock()
_document_renderer: DocumentRendererPort | None = None
_slide_renderer: SlideRendererPort | None = None
_web_ui_renderer: WebUIRendererPort | None = None


def configure_ports(*, document: DocumentRendererPort, slides: SlideRendererPort, web_ui: WebUIRendererPort) -> None:
    """Bind all three outbound renderer ports for the process."""
    if document is None or slides is None or web_ui is None:
        raise ValueError("document, slides, and web_ui ports must not be None")
    with _LOCK:
        global _document_renderer, _slide_renderer, _web_ui_renderer
        _document_renderer = document
        _slide_renderer = slides
        _web_ui_renderer = web_ui


def get_document_renderer() -> DocumentRendererPort:
    """Return the configured document renderer port or raise RendererNotConfiguredError."""
    with _LOCK:
        if _document_renderer is None:
            raise RendererNotConfiguredError("Document renderer port is not configured. Call configure_ports() first.")
        return _document_renderer


def get_slide_renderer() -> SlideRendererPort:
    """Return the configured slide renderer port or raise RendererNotConfiguredError."""
    with _LOCK:
        if _slide_renderer is None:
            raise RendererNotConfiguredError("Slide renderer port is not configured. Call configure_ports() first.")
        return _slide_renderer


def get_web_ui_renderer() -> WebUIRendererPort:
    """Return the configured web UI renderer port or raise RendererNotConfiguredError."""
    with _LOCK:
        if _web_ui_renderer is None:
            raise RendererNotConfiguredError("Web UI renderer port is not configured. Call configure_ports() first.")
        return _web_ui_renderer


def ports_configured() -> bool:
    """Return True when all three renderer ports are configured."""
    with _LOCK:
        return _document_renderer is not None and _slide_renderer is not None and _web_ui_renderer is not None


def reset_ports() -> None:
    """Clear all configured renderer ports."""
    with _LOCK:
        global _document_renderer, _slide_renderer, _web_ui_renderer
        _document_renderer = None
        _slide_renderer = None
        _web_ui_renderer = None
