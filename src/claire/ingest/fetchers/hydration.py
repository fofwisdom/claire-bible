"""Body text from the page data of a page that a web framework draws in the browser.

Some sites send the article only as page data (`page_data.py` reads the forms: Next.js, Nuxt, Apollo, Redux, JSON-LD and others) and draw it in the browser, so the server HTML has the site frame but not the article. `graft_page_data_body` finds the body in the page data and puts it into the DOM tree when the tree does not show it, so the usual HTML extraction (links, images, tables, text) reads it.

Page data also holds text that is not the article (cookie notices, texts of dialogs, styles, bodies of other items). Thus a string is a body only when the object that holds it, or the object directly above it, also holds the page title. Only the longest such string is the body: when the DOM shows it, the page has its article and nothing is added.
"""

from __future__ import annotations

import logging
import re
from typing import Any

logger = logging.getLogger(__name__)

# A page-data string shorter than this is not a body (same limit as the thin-content limit of the web chain).
_MIN_BODY_CHARS = 300
_HTML_TAG_RE = re.compile(r"<[a-zA-Z][^>]*>")
# One unbroken run of printable ASCII: a token, a URL, or encoded data, not prose.
_TOKEN_RE = re.compile(r"[\x21-\x7e]+")
_PROBE_CHARS = 30
_MAX_DEPTH = 40
# A value that is not equal to the page title must be at least this part of it ("Article | Site" has the article title; the site name alone is not a title).
_MIN_TITLE_PART = 0.6
# How many levels (objects and lists) from the string up can hold the title: {title, body} and {title, content: {html}}.
_TITLE_LEVELS = 2


def _has_title(obj: dict, titles: list[str]) -> bool:
    for value in obj.values():
        if not isinstance(value, str) or len(value) >= _MIN_BODY_CHARS:
            continue
        candidate = _squash(value)
        for title in titles:
            if candidate == title or (candidate in title and len(candidate) >= len(title) * _MIN_TITLE_PART):
                return True
    return False


def _titled_strings(node: Any, titles: list[str], above: tuple[bool, ...] = (), depth: int = 0):
    """The strings whose object, or the object directly above it (`_TITLE_LEVELS`), holds the page title."""
    if depth > _MAX_DEPTH:
        return
    if isinstance(node, str):
        if any(above[-_TITLE_LEVELS:]):
            yield node
    elif isinstance(node, dict):
        here = above + (_has_title(node, titles),)
        for value in node.values():
            yield from _titled_strings(value, titles, here, depth + 1)
    elif isinstance(node, list):
        # A list is a level without a title: the items of a list below the titled object are other things (related articles).
        here = above + (False,)
        for value in node:
            yield from _titled_strings(value, titles, here, depth + 1)


def _is_code(text: str) -> bool:
    """True for a style sheet or a script: more than one brace or semicolon in 100 characters."""
    return (text.count("{") + text.count("}") + text.count(";")) * 100 > len(text)


def _squash(text: str) -> str:
    return " ".join(text.split())


def _as_element(value: str):
    """The string as a `div` element: parsed when it is HTML, else one paragraph for each line."""
    from lxml import html as lh
    from lxml.html import builder as E

    if _HTML_TAG_RE.search(value):
        try:
            return lh.fragment_fromstring(value, create_parent="div")
        except Exception:  # noqa: BLE001 - a string that does not parse is not a body
            return None
    return E.DIV(*[E.P(line) for line in value.splitlines() if line.strip()])


def _shown(body_text: str, dom_text: str) -> bool:
    """True when the DOM text already has the body: one of three probes from the body is in it."""
    for fraction in (0.25, 0.5, 0.75):
        start = int(len(body_text) * fraction)
        probe = body_text[start:start + _PROBE_CHARS]
        if probe and probe in dom_text:
            return True
    return False


def graft_page_data_body(tree) -> bool:
    """Put the body from the page data at the start of `<body>` when the DOM does not show it. Returns True when it did."""
    from .page_data import page_data_roots

    bodies = tree.xpath("//body")
    if not bodies:
        return False
    titles = [_squash(t) for t in tree.xpath("//meta[@property='og:title']/@content | //title/text()")]
    titles = [t for t in titles if t]
    if not titles:
        return False

    best = None
    best_text = ""
    for root in page_data_roots(tree):
        for value in _titled_strings(root, titles):
            if len(value) <= len(best_text) or value.lstrip()[:1] in ("{", "["):
                continue
            element = _as_element(value)
            if element is None:
                continue
            text = _squash(element.text_content())
            if len(text) < _MIN_BODY_CHARS or len(text) <= len(best_text) or _TOKEN_RE.fullmatch(text) or _is_code(text):
                continue
            best, best_text = element, text
    if best is None:
        return False
    dom_text = _squash(" ".join(tree.xpath("//body//text()[not(ancestor::script) and not(ancestor::style)]")))
    if _shown(best_text, dom_text):
        return False
    bodies[0].insert(0, best)
    logger.info("page data body grafted: chars=%d", len(best_text))
    return True
