"""The leading mention row of a post (owner request 2026-12-02).

A note that Claire composes has its mentions in a first paragraph of their own, then the text in the next paragraphs. On the wire this is a normal ActivityPub note: the first paragraph has only the mentions (``h-card`` links with the class ``u-url mention``, or ``@name@host`` text), and each target has a ``Mention`` tag. Other servers show a normal post that starts with the mentions.

Where Claire shows a post, it shows the mentions at the start of the first paragraph as a separate row of mentions above the text, and the text does not repeat them. ``split_lead_mentions`` finds the row in the HTML of a post (an own note or a remote post). The usual reply form of Mastodon (the first paragraph starts with the mentions and then has the text) gives a row too (owner decision 2026-12-02): the text of that paragraph starts after the mentions. A mention in the middle or at the end of the text stays in the text. A post that has only the row stays as it is.

The module has no I/O and knows no table.
"""

from __future__ import annotations

import html
import re
from html.parser import HTMLParser
from urllib.parse import urlsplit

__all__ = ["LeadMention", "lead_mentions_html", "split_lead_mentions"]

# A mention: the dictionary keys are ``label`` (the text of the mention, for example ``@alice`` or ``@alice@example.org``) and ``href`` (the ``http`` or ``https`` address of the link, or ``None`` for a mention without a link).
LeadMention = dict[str, str | None]

_FIRST_PARAGRAPH = re.compile(r"^\s*<p(?:\s[^>]*)?>(.*?)</p\s*>", re.IGNORECASE | re.DOTALL)
# The text of a mention link: ``@name`` or ``@name@host``.
_LINK_LABEL = re.compile(r"^@[^\s@<>]{1,64}(?:@[A-Za-z0-9.-]{1,253})?$")
# A mention as text: a full handle ``@name@host``.
_TEXT_HANDLE = re.compile(r"^@[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}@[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?$")
_TAGS = re.compile(r"<[^>]*>")
# The parts at the start of the first paragraph (``_lead``): space and line breaks, a mention link, a ``span`` wrapper, and a full handle as text.
_SPACE = re.compile(r"(?:\s|<br\s*/?>)+", re.IGNORECASE)
_LINK_END = re.compile(r"</a\s*>", re.IGNORECASE)
_SPAN_PART = re.compile(r"<(/?)span\b[^>]*>", re.IGNORECASE)
_HANDLE_AT = re.compile(r"@[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}@[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?(?![A-Za-z0-9.-])")
# The largest HTML of one mention, and the largest number of mentions that the function reads at the start of a paragraph.
_MAX_UNIT_HTML = 2000
_MAX_LEAD_UNITS = 64


class _Row(HTMLParser):
    """Reads the HTML of one mention link or one ``span`` wrapper. ``ok`` stays true only when the HTML has mentions, spaces, line breaks, and ``span`` wrappers."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.ok = True
        self.mentions: list[LeadMention] = []
        self.link_href: str | None = None
        self.link_text: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "a":
            values = dict(attrs)
            classes = (values.get("class") or "").split()
            href = values.get("href") or ""
            try:
                scheme = urlsplit(href).scheme.lower()
            except ValueError:
                scheme = ""
            if self.link_text is not None or "hashtag" in classes or scheme not in ("http", "https"):
                self.ok = False
                return
            self.link_href = href
            self.link_text = []
        elif tag not in ("span", "br"):
            self.ok = False

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag != "br":
            self.ok = False

    def handle_endtag(self, tag: str) -> None:
        if tag != "a" or self.link_text is None:
            return
        label = "".join(self.link_text).strip()
        if _LINK_LABEL.match(label):
            self.mentions.append({"label": label, "href": self.link_href})
        else:
            self.ok = False
        self.link_href = None
        self.link_text = None

    def handle_data(self, data: str) -> None:
        if self.link_text is not None:
            self.link_text.append(data)
            return
        for token in data.split():
            if _TEXT_HANDLE.match(token):
                self.mentions.append({"label": token, "href": None})
            else:
                self.ok = False


def _unit_end(inner: str, start: int) -> int | None:
    """The end of the part that starts at ``start``: a link (to its ``</a>``), a ``span`` wrapper (to the ``</span>`` of the same level), or a full handle as text. ``None`` when no such part starts there."""
    head = inner[start : start + 6].lower()
    limit = start + _MAX_UNIT_HTML
    if head.startswith("<a") and head[2:3] in (" ", ">", "\t", "\n", "\r"):
        found = _LINK_END.search(inner, start, limit)
        return None if found is None else found.end()
    if head.startswith("<span") and head[5:6] in (" ", ">", "\t", "\n", "\r"):
        depth = 0
        for part in _SPAN_PART.finditer(inner, start, limit):
            depth += -1 if part.group(1) else 1
            if depth == 0:
                return part.end()
        return None
    found = _HANDLE_AT.match(inner, start)
    return None if found is None else found.end()


def _lead(inner: str) -> tuple[list[LeadMention], int]:
    """The mentions at the start of the inner HTML of a paragraph, and the position where the text after them starts.

    A mention is a link whose text is ``@name`` or ``@name@host`` (not a hashtag link, ``http`` or ``https`` address only), or a full handle ``@name@host`` as text; each can be in ``span`` wrappers. Spaces and line breaks are between the mentions. The read stops at the first part that is not a mention. A mention is in the row only when a space, a line break, or the end of the paragraph follows it: a mention with other characters directly after it (for example ``@name's``) is a part of the text.
    """
    mentions: list[LeadMention] = []
    position = 0
    space = _SPACE.match(inner, position)
    cut = position = position if space is None else space.end()
    for _ in range(_MAX_LEAD_UNITS):
        end = _unit_end(inner, position)
        if end is None:
            break
        space = _SPACE.match(inner, end)
        if space is None and end < len(inner):
            break
        parser = _Row()
        parser.feed(inner[position:end])
        parser.close()
        if not parser.ok or parser.link_text is not None or not parser.mentions:
            break
        mentions.extend(parser.mentions)
        cut = position = end if space is None else space.end()
    return mentions, cut


def split_lead_mentions(content_html: str) -> tuple[list[LeadMention], str]:
    """Split the leading mention row from the HTML of a post.

    Return the mentions at the start of the first paragraph (``_lead`` gives the rule) and the HTML without them. When the first paragraph has only mentions, the HTML starts after that paragraph. When the first paragraph has other text after the mentions, the HTML starts with the same paragraph, whose text starts after the mentions. When the first paragraph does not start with a mention, or when no text is in the post after the mentions, return an empty list and the HTML without a change. The mentions keep their sequence; a repeated mention is in the list one time.

    The function does not sanitize. The caller sanitizes the rest of the HTML as before, and makes the row from the list.
    """
    source = content_html or ""
    match = _FIRST_PARAGRAPH.match(source)
    if match is None:
        return [], source
    inner = match.group(1)
    found, cut = _lead(inner)
    if not found:
        return [], source
    rest = source[match.end():] if cut >= len(inner) else source[: match.start(1)].lstrip() + inner[cut:] + source[match.end(1) :]
    if not html.unescape(_TAGS.sub("", rest)).strip():
        return [], source
    seen: set[tuple[str, str | None]] = set()
    mentions: list[LeadMention] = []
    for mention in found:
        key = (str(mention["label"]).lower(), mention["href"])
        if key not in seen:
            seen.add(key)
            mentions.append(mention)
    return mentions, rest


def lead_mentions_html(mentions: list[LeadMention], *, label: str) -> str:
    """The row of mentions as HTML for a page that the server makes: a ``p`` with the class ``cb-mention-row`` and one ``a`` (with an address) or ``span`` (without one) with the class ``cb-mention`` for each mention. Each value is escaped; the caller can sanitize the result with the rest of the post."""
    if not mentions:
        return ""
    chips = []
    for mention in mentions:
        text = html.escape(str(mention.get("label") or ""), quote=False)
        href = mention.get("href")
        if href:
            chips.append(f'<a class="cb-mention" href="{html.escape(href, quote=True)}">{text}</a>')
        else:
            chips.append(f'<span class="cb-mention">{text}</span>')
    return f'<p class="cb-mention-row" title="{html.escape(label, quote=True)}">{" ".join(chips)}</p>'
