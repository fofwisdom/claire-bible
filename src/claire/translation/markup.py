"""HTML helpers of the translation (FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md FNU4, item TR3).

The translation services get HTML. This module prepares that HTML and reads the result:

- ``protect`` marks the parts that must stay as they are (a mention, a hashtag, an address as link text, code) with ``translate="no"``. DeepL, Google, and Azure document that mark; LibreTranslate 1.10 obeys it too (measured 2026-12-13).
- ``plain_to_html`` and ``html_to_plain`` carry a plain text (a title, a content warning, a poll option, a media description) through a service that reads HTML.
- ``split_for_translation`` cuts a long body into parts that a request can hold. Only whole elements go to a service: a cut is never in the middle of a tag.

The module has no I/O. The HTML that comes back from a service is not trusted: the caller cleans it (``nh3``) before a page gets it.
"""

from __future__ import annotations

import html
import re
from typing import Final

# The largest HTML part of one text of a request, in characters. A post is smaller; a document body is cut.
PART_MAX_CHARS: Final = 6000

_ANCHOR: Final = re.compile(r"<a\b([^<>]*)>(.*?)</a\s*>", re.IGNORECASE | re.DOTALL)
_KEEP_TAG: Final = re.compile(r"<(code|pre|kbd|samp|var)\b([^<>]*)>", re.IGNORECASE)
_H_CARD: Final = re.compile(r"<span\b([^<>]*\bclass\s*=\s*(?:\"[^\"]*\bh-card\b[^\"]*\"|'[^']*\bh-card\b[^']*')[^<>]*)>", re.IGNORECASE)
_CLASS: Final = re.compile(r"\bclass\s*=\s*(?:\"([^\"]*)\"|'([^']*)')", re.IGNORECASE)
_HAS_TRANSLATE: Final = re.compile(r"\btranslate\s*=", re.IGNORECASE)
_TAGS: Final = re.compile(r"<[^<>]*>")
# Link text that is not prose: a mention, a hashtag, or an address.
_NOT_PROSE: Final = re.compile(r"^(?:[@#＃]|https?://|www\.)", re.IGNORECASE)
_BLOCK_END: Final = re.compile(r"<(?:br\s*/?|/p|/div|/li|/h[1-6]|/blockquote|/tr)\s*>", re.IGNORECASE)
_TOKEN: Final = re.compile(r"<!--.*?-->|<(/?)([A-Za-z][A-Za-z0-9-]*)\b[^<>]*?(/?)>", re.DOTALL)
_VOID: Final[frozenset[str]] = frozenset({"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"})
# The inner text of these elements is not prose for a translation service.
_OPAQUE: Final[frozenset[str]] = frozenset({"script", "style", "pre", "code", "svg", "math", "template"})

_NO_TRANSLATE: Final = ' translate="no"'


def _mark(attrs: str) -> str:
    return attrs if _HAS_TRANSLATE.search(attrs) else attrs.rstrip() + _NO_TRANSLATE


def _anchor(match: re.Match[str]) -> str:
    attrs, inner = match.group(1), match.group(2)
    found = _CLASS.search(attrs)
    classes = ((found.group(1) or found.group(2) or "") if found else "").split()
    label = html.unescape(_TAGS.sub("", inner)).strip()
    if "mention" in classes or "hashtag" in classes or _NOT_PROSE.match(label):
        return f"<a{_mark(attrs)}>{inner}</a>"
    return match.group(0)


def protect(content_html: str) -> str:
    """The HTML with ``translate="no"`` on each part that a translation must not change: a mention link, a hashtag link, a link whose text is an address, an ``h-card`` wrapper, and code."""
    marked = _ANCHOR.sub(_anchor, content_html)
    marked = _H_CARD.sub(lambda m: f"<span{_mark(m.group(1))}>", marked)
    return _KEEP_TAG.sub(lambda m: f"<{m.group(1)}{_mark(m.group(2))}>", marked)


def plain_to_html(text: str) -> str:
    """A plain text as HTML for a service: the characters ``&``, ``<``, and ``>`` are escaped, and a line break is ``<br>``."""
    return html.escape(text, quote=False).replace("\n", "<br>")


def html_to_plain(translated: str) -> str:
    """The plain text of a translated HTML text: a line break for each ``<br>`` and each end of a block, no other tag, and the character references as characters."""
    text = html.unescape(_TAGS.sub("", _BLOCK_END.sub("\n", translated)))
    lines = [" ".join(line.split()) for line in text.split("\n")]
    return "\n".join(line for line in lines if line).strip()


def has_prose(content_html: str) -> bool:
    """True when the HTML has a letter outside its tags."""
    return any(ch.isalpha() for ch in html.unescape(_TAGS.sub(" ", content_html)))


def visible_text(content_html: str) -> str:
    """The text of the HTML without tags, for the script rule and for the count of characters."""
    return html.unescape(_TAGS.sub(" ", content_html))


_KEPT_ELEMENT: Final = re.compile(r"<(a|span|code|pre|kbd|samp|var)\b[^<>]*\btranslate\s*=\s*\"no\"[^<>]*>.*?</\1\s*>", re.IGNORECASE | re.DOTALL)
_ADDRESS_WORD: Final = re.compile(r"(?:https?://|www\.)\S+|@[A-Za-z0-9_.-]+(?:@[A-Za-z0-9.-]+)?", re.IGNORECASE)


def prose_text(content_html: str) -> str:
    """The text of the HTML that a reader reads as language, for the script rule: without the parts that ``protect`` marks (a mention, a hashtag, an address, code) and without an address or a handle that is plain text. These parts have Latin letters in a post of each language."""
    without_kept = _KEPT_ELEMENT.sub(" ", protect(content_html))
    return _ADDRESS_WORD.sub(" ", visible_text(without_kept))


def _top_level_pieces(content_html: str) -> list[str]:
    """The HTML as a sequence of pieces: each piece is one whole top-level element (with all that is in it), one comment, or text between elements. The pieces together are the HTML."""
    pieces: list[str] = []
    depth = 0
    start = 0
    opaque: str | None = None
    for token in _TOKEN.finditer(content_html):
        closing, name, self_closing = token.group(1), (token.group(2) or "").lower(), token.group(3)
        if not name:
            # A comment.
            if depth == 0:
                if token.start() > start:
                    pieces.append(content_html[start : token.start()])
                pieces.append(token.group(0))
                start = token.end()
            continue
        if opaque is not None:
            if closing and name == opaque:
                opaque = None
                depth -= 1
                if depth == 0:
                    pieces.append(content_html[start : token.end()])
                    start = token.end()
            continue
        if closing:
            if depth == 0:
                continue
            depth -= 1
            if depth == 0:
                pieces.append(content_html[start : token.end()])
                start = token.end()
            continue
        if name in _VOID or self_closing:
            if depth == 0:
                if token.start() > start:
                    pieces.append(content_html[start : token.start()])
                pieces.append(token.group(0))
                start = token.end()
            continue
        if depth == 0 and token.start() > start:
            pieces.append(content_html[start : token.start()])
            start = token.start()
        depth += 1
        if name in _OPAQUE:
            opaque = name
    if start < len(content_html):
        pieces.append(content_html[start:])
    return pieces


def _element_parts(piece: str) -> tuple[str, str, str] | None:
    """The start tag, the inner HTML, and the end tag of a piece that is one element, or ``None`` when the piece is not such an element."""
    first = _TOKEN.match(piece)
    if first is None or first.group(1) or not first.group(2) or first.group(3) or first.group(2).lower() in _VOID or first.group(2).lower() in _OPAQUE:
        return None
    end = re.search(rf"</{re.escape(first.group(2))}\s*>\s*$", piece, re.IGNORECASE)
    if end is None or end.start() < first.end():
        return None
    return piece[: first.end()], piece[first.end() : end.start()], piece[end.start() :]


def split_for_translation(content_html: str, limit: int = PART_MAX_CHARS) -> list[tuple[bool, str]]:
    """Cut the HTML into parts ``(translate, html)``. The parts together, in their order, are the HTML. A part with ``translate`` true has prose and is not longer than ``limit`` when the HTML permits that; a part with false stays as it is (a start tag or an end tag of a large element, or a part without prose).

    A top-level element that is longer than ``limit`` is opened: its start tag and its end tag stay, and its content is cut in the same way. An element that cannot be opened (text without elements in it) goes to the service as one part.
    """
    parts: list[tuple[bool, str]] = []
    buffer: list[str] = []
    size = 0

    def flush() -> None:
        nonlocal size
        if buffer:
            joined = "".join(buffer)
            parts.append((has_prose(joined), joined))
            buffer.clear()
            size = 0

    for piece in _top_level_pieces(content_html):
        if len(piece) > limit:
            opened = _element_parts(piece)
            inner_pieces = None if opened is None else _top_level_pieces(opened[1])
            if opened is not None and inner_pieces is not None and (len(inner_pieces) > 1 or _element_parts(inner_pieces[0]) is not None):
                flush()
                parts.append((False, opened[0]))
                parts.extend(split_for_translation(opened[1], limit))
                parts.append((False, opened[2]))
                continue
            flush()
            parts.append((has_prose(piece), piece))
            continue
        if size + len(piece) > limit:
            flush()
        buffer.append(piece)
        size += len(piece)
    flush()
    return parts
