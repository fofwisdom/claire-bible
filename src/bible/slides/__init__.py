"""Slide preprocessing, asciidoctor reveal.js compilation, HUD, and view renderers."""

from __future__ import annotations

from .converter import compile_presentation_html, find_asciidoctor_executable, sanitize_compiled_deck_slides
from .hud import inject_hud_toolbar, needs_hud_upgrade, nonce_trusted_deck_scripts, sanitize_presentation_assets
from .preprocessor import PRESENTATION_THEMES, PRESENTATION_TRANSITIONS, prepare_presentation_adoc_for_compile, validate_presentation_style
from .views import render_unready_presentation_page

__all__ = [
    "PRESENTATION_THEMES",
    "PRESENTATION_TRANSITIONS",
    "compile_presentation_html",
    "find_asciidoctor_executable",
    "inject_hud_toolbar",
    "needs_hud_upgrade",
    "nonce_trusted_deck_scripts",
    "prepare_presentation_adoc_for_compile",
    "render_unready_presentation_page",
    "sanitize_compiled_deck_slides",
    "sanitize_presentation_assets",
    "validate_presentation_style",
]
