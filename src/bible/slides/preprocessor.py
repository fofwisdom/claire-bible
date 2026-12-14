"""AsciiDoc to reveal.js presentation compiler attribute preprocessor.

Injects reveal.js configuration attributes, custom CSS, and asset paths into LLM-authored or user-edited AsciiDoc presentations prior to asciidoctor compilation, and neutralises the AsciiDoc constructs that put raw HTML or script into the compiled deck.
"""

from __future__ import annotations

import re

# The reveal.js themes in ``static/vendor/reveal.js/dist/theme/`` and the transitions of reveal.js 5. A value goes into an attribute line of the deck, so only these values are accepted.
PRESENTATION_THEMES: frozenset[str] = frozenset({"beige", "black", "blood", "league", "moon", "night", "serif", "simple", "sky", "solarized", "white"})
PRESENTATION_TRANSITIONS: frozenset[str] = frozenset({"none", "fade", "slide", "convex", "concave", "zoom"})

_DANGEROUS_DIRECTIVE_RE = re.compile(
    r"^\s*(?:include|sys|eval)::[^\n]*",
    re.IGNORECASE,
)
_ATTRIBUTE_ENTRY_RE = re.compile(r"^:!?(?P<name>[A-Za-z0-9_][A-Za-z0-9_-]*)!?:(?P<value>.*)$")
# Delimiters of the blocks whose content asciidoctor does not substitute (listing, literal, comment) and of the passthrough block.
_VERBATIM_DELIMITER_RE = re.compile(r"^(?:-{4,}|\.{4,}|/{4,})$")
_PASSTHROUGH_DELIMITER_RE = re.compile(r"^\+{4,}$")
_BLOCK_ATTRIBUTE_LINE_RE = re.compile(r"^\[(?P<body>[^\]]*)\]$")
# A block style or a substitution change that puts the content into the HTML without escaping it.
_UNSAFE_BLOCK_STYLE_RE = re.compile(r"^\s*(?:pass|stem|latexmath|asciimath)\b", re.IGNORECASE)
_UNSAFE_BLOCK_ATTRIBUTE_RE = re.compile(r"\bsubs\s*=|\{", re.IGNORECASE)
_INLINE_RAW_MACRO_RE = re.compile(r"(pass|stem|latexmath|asciimath)(:)(?=[a-z,+-]*\[)", re.IGNORECASE)
_INLINE_SET_RE = re.compile(r"\{(set:)", re.IGNORECASE)
# Attributes that a deck may define. Other attributes (for example ``docinfo``, ``stylesheet``, ``highlightjsdir``, ``stem``) change the page around the slides and become comments.
_ALLOWED_ATTRIBUTES: frozenset[str] = frozenset({
    "author", "authors", "email", "revnumber", "revdate", "revremark", "description", "keywords", "lang", "imagesdir",
    "experimental", "sectnums", "sectnumlevels", "hardbreaks-option", "toc-title",
    "figure-caption", "table-caption", "example-caption", "listing-caption",
    "note-caption", "tip-caption", "important-caption", "warning-caption", "caution-caption",
})
# Options of reveal.js that a deck may set. The converter writes their values into the script that starts reveal.js, so a value must be a plain token.
_REVEALJS_OPTION_PREFIX = "revealjs_"
_BLOCKED_REVEALJS_OPTIONS: frozenset[str] = frozenset({"revealjs_plugins", "revealjs_plugins_configuration"})
_SAFE_OPTION_VALUE_RE = re.compile(r"^[A-Za-z0-9./_-]{0,64}$")


def validate_presentation_style(theme: str, transition: str) -> None:
    """Raise ``ValueError`` when ``theme`` or ``transition`` is not a known reveal.js value."""
    if theme not in PRESENTATION_THEMES:
        raise ValueError(f"unknown presentation theme: {theme!r}")
    if transition not in PRESENTATION_TRANSITIONS:
        raise ValueError(f"unknown presentation transition: {transition!r}")


def _neutralise_inline(text: str) -> str:
    """Change the inline passthroughs (``pass:[]``, ``+++``, ``$$``), the math macros, and ``{set:}`` to character references, so that asciidoctor shows them as text."""
    text = _INLINE_RAW_MACRO_RE.sub(lambda m: f"{m.group(1)}&#58;", text)
    text = text.replace("+++", "&#43;&#43;&#43;")
    text = text.replace("$$", "&#36;&#36;")
    return _INLINE_SET_RE.sub(lambda m: f"&#123;{m.group(1)}", text)


def _attribute_entry_allowed(name: str, value: str) -> bool:
    lowered = name.lower()
    if lowered in _ALLOWED_ATTRIBUTES:
        return True
    if lowered.startswith(_REVEALJS_OPTION_PREFIX) and lowered not in _BLOCKED_REVEALJS_OPTIONS:
        return _SAFE_OPTION_VALUE_RE.fullmatch(value.strip()) is not None
    return False


def prepare_presentation_adoc_for_compile(
    adoc: str,
    *,
    theme: str = "night",
    transition: str = "slide",
    customcss: str | None = "/static/css/reveal-claire.css",
    revealjsdir: str | None = "/static/vendor/reveal.js",
) -> str:
    """LLM이 저작한 AsciiDoc에 컴파일용 필수 reveal.js 속성(customcss, revealjsdir, 테마 등)을 보정하고 위험 지시자를 차단한다.

    The deck can come from a user or from an LLM, so its source is not trusted:

    - A passthrough block (``++++``) becomes a literal block, and its content shows as text.
    - A block attribute line with the style ``pass``, ``stem``, ``latexmath``, or ``asciimath``, with ``subs=``, or with an attribute reference becomes a comment.
    - Inline passthroughs, math macros, and ``{set:}`` become character references (``_neutralise_inline``).
    - An attribute entry that is not in the allowed set becomes a comment. A reveal.js option stays only with a plain token value.

    The content of listing, literal, and comment blocks does not change. ``theme`` and ``transition`` must be known values (``validate_presentation_style``).
    """
    validate_presentation_style(theme, transition)
    cleaned = adoc.replace("\x00", "")
    lines = cleaned.splitlines()
    header_attrs: dict[str, str] = {
        "revealjs_theme": f":revealjs_theme: {theme}",
        "revealjs_transition": f":revealjs_transition: {transition}",
        "revealjs_center": ":revealjs_center: false",
        "revealjs_width": ":revealjs_width: 1280",
        "revealjs_height": ":revealjs_height: 720",
        "revealjs_margin": ":revealjs_margin: 0.04",
        "revealjs_pdfseparatefragments": ":revealjs_pdfseparatefragments: false",
        "revealjs_pdfmaxpagesperslide": ":revealjs_pdfmaxpagesperslide: 1",
        "source-highlighter": ":source-highlighter: highlight.js",
        "icons": ":icons: font",
    }
    if customcss:
        header_attrs["customcss"] = f":customcss: {customcss}"
    if revealjsdir:
        header_attrs["revealjsdir"] = f":revealjsdir: {revealjsdir}"

    processed_lines: list[str] = []
    found_keys: set[str] = set()
    header_started = False
    header_ended = False
    verbatim_close: str | None = None

    def end_header() -> None:
        for k, v in header_attrs.items():
            if k not in found_keys:
                processed_lines.append(v)
                found_keys.add(k)

    for line in lines:
        stripped = line.strip()
        delimiter = line.rstrip()

        if verbatim_close is not None:
            if delimiter == verbatim_close:
                processed_lines.append("." * len(delimiter) if _PASSTHROUGH_DELIMITER_RE.fullmatch(delimiter) else delimiter)
                verbatim_close = None
            else:
                processed_lines.append(line)
            continue

        if _DANGEROUS_DIRECTIVE_RE.match(stripped):
            processed_lines.append(f"// [blocked-directive] {stripped}")
            continue

        entry = _ATTRIBUTE_ENTRY_RE.match(stripped)
        if entry is not None:
            name = entry.group("name").lower()
            if name in header_attrs:
                if not header_ended and name not in found_keys:
                    processed_lines.append(header_attrs[name])
                    found_keys.add(name)
                else:
                    processed_lines.append(f"// [blocked-attr] {stripped}")
                header_started = True
                continue
            if not _attribute_entry_allowed(name, entry.group("value")):
                processed_lines.append(f"// [blocked-attr] {stripped}")
                if not header_ended:
                    header_started = True
                continue
            if not header_ended:
                header_started = True
            processed_lines.append(_neutralise_inline(line))
            continue

        if not header_ended and (header_started or stripped.startswith("== ") or stripped.startswith("=== ")) and not stripped.startswith("= ") and not stripped.startswith("//"):
            end_header()
            if stripped:
                processed_lines.append("")
            header_ended = True

        if not header_ended and stripped.startswith("= "):
            header_started = True
            processed_lines.append(_neutralise_inline(line))
            continue

        if _PASSTHROUGH_DELIMITER_RE.fullmatch(delimiter):
            processed_lines.append("." * len(delimiter))
            verbatim_close = delimiter
            continue
        if _VERBATIM_DELIMITER_RE.fullmatch(delimiter):
            processed_lines.append(line)
            verbatim_close = delimiter
            continue

        block_attrs = _BLOCK_ATTRIBUTE_LINE_RE.fullmatch(delimiter)
        if block_attrs is not None:
            body = block_attrs.group("body")
            if _UNSAFE_BLOCK_STYLE_RE.match(body) or _UNSAFE_BLOCK_ATTRIBUTE_RE.search(body):
                processed_lines.append(f"// [blocked-attr] {stripped}")
                continue
            processed_lines.append(line)
            continue

        processed_lines.append(_neutralise_inline(line))

    if not header_ended:
        end_header()

    return "\n".join(processed_lines)
