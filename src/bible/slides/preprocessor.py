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
# Delimiters of the blocks whose content asciidoctor does not substitute (listing, literal, comment), of the passthrough block, and of tables.
_VERBATIM_DELIMITER_RE = re.compile(r"^(?:-{4,}|\.{4,}|/{4,})$")
_PASSTHROUGH_DELIMITER_RE = re.compile(r"^\+{4,}$")
_TABLE_DELIMITER_RE = re.compile(r"^\|={3,}$")
_BLOCK_ATTRIBUTE_LINE_RE = re.compile(r"^\[(?P<body>.*)\]$")
# A block style or a substitution change that puts the content into the HTML without escaping it.
_UNSAFE_BLOCK_STYLE_RE = re.compile(r"^(?:pass|stem|latexmath|asciimath)(?:$|[.#%\s])", re.IGNORECASE)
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


def _strip_matching_quotes(value: str) -> str:
    s = value.strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in ('"', "'"):
        return s[1:-1].strip()
    return s


def _split_block_attributes(body: str) -> tuple[list[str], bool]:
    """Split a block attribute list on commas outside quotes."""
    items: list[str] = []
    current: list[str] = []
    quote: str | None = None
    escaped = False
    for ch in body:
        if escaped:
            current.append(ch)
            escaped = False
            continue
        if quote is not None:
            current.append(ch)
            if ch == "\\":
                escaped = True
            elif ch == quote:
                quote = None
            continue
        if ch in ('"', "'"):
            quote = ch
            current.append(ch)
        elif ch == ",":
            items.append("".join(current))
            current = []
        else:
            current.append(ch)
    items.append("".join(current))
    return items, quote is None


def _find_unquoted_equals(token: str) -> int:
    quote: str | None = None
    escaped = False
    for idx, ch in enumerate(token):
        if escaped:
            escaped = False
            continue
        if quote is not None:
            if ch == "\\":
                escaped = True
            elif ch == quote:
                quote = None
            continue
        if ch in ('"', "'"):
            quote = ch
        elif ch == "=":
            return idx
    return -1


def _is_unsafe_block_token(token: str) -> bool:
    eq_idx = _find_unquoted_equals(token)
    if eq_idx >= 0:
        key = _strip_matching_quotes(token[:eq_idx]).lower()
        val = _strip_matching_quotes(token[eq_idx + 1 :])
        if key == "subs":
            return True
        if key == "style" and _UNSAFE_BLOCK_STYLE_RE.match(val):
            return True
        return False
    stripped_token = token.strip()
    unquoted = _strip_matching_quotes(stripped_token)
    return bool(_UNSAFE_BLOCK_STYLE_RE.match(unquoted) or _UNSAFE_BLOCK_STYLE_RE.match(stripped_token.lstrip("\"'")))


def _has_unsafe_block_attribute(body: str) -> bool:
    """Return True when a block attribute list requests raw passthrough, math, custom subs, or attribute references."""
    if "{" in body:
        return True
    items, balanced = _split_block_attributes(body)
    if any(_is_unsafe_block_token(item) for item in items):
        return True
    if not balanced:
        return any(_is_unsafe_block_token(item) for item in body.split(","))
    return False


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
    table_delimiter: str | None = None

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
            if header_ended:
                processed_lines.append(f"// [blocked-attr] {stripped}")
                continue
            name = entry.group("name").lower()
            if name in header_attrs:
                if name not in found_keys:
                    processed_lines.append(header_attrs[name])
                    found_keys.add(name)
                else:
                    processed_lines.append(f"// [blocked-attr] {stripped}")
                header_started = True
                continue
            if not _attribute_entry_allowed(name, entry.group("value")):
                processed_lines.append(f"// [blocked-attr] {stripped}")
                header_started = True
                continue
            header_started = True
            clean_attr_line = re.sub(r"(?:\s+\\)+$", "", line.rstrip())
            processed_lines.append(_neutralise_inline(clean_attr_line))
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

        if table_delimiter is None and _TABLE_DELIMITER_RE.fullmatch(delimiter):
            table_delimiter = delimiter
            processed_lines.append(line)
            continue
        if table_delimiter is not None and delimiter == table_delimiter:
            table_delimiter = None
            processed_lines.append(line)
            continue

        if _PASSTHROUGH_DELIMITER_RE.fullmatch(delimiter):
            processed_lines.append("." * len(delimiter))
            if table_delimiter is None:
                verbatim_close = delimiter
            continue
        if _VERBATIM_DELIMITER_RE.fullmatch(delimiter):
            processed_lines.append(line)
            if table_delimiter is None:
                verbatim_close = delimiter
            continue

        block_attrs = _BLOCK_ATTRIBUTE_LINE_RE.fullmatch(delimiter)
        if block_attrs is not None:
            body = block_attrs.group("body")
            if _has_unsafe_block_attribute(body):
                processed_lines.append(f"// [blocked-attr] {stripped}")
                continue
            processed_lines.append(_neutralise_inline(line))
            continue

        processed_lines.append(_neutralise_inline(line))

    if not header_ended:
        end_header()

    return "\n".join(processed_lines)
