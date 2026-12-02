"""The leading mention row of a post (owner request 2026-12-02).

A note that Claire composes has its mentions in a first paragraph of their own, then the text in the next paragraphs. On the wire this is a normal ActivityPub note: the first paragraph has only the mentions (``h-card`` links with the class ``u-url mention``, or ``@name@host`` text), and each target has a ``Mention`` tag. Other servers show a normal post that starts with the mentions.

Where Claire shows a post, it shows such a first paragraph as a separate row of mentions above the text, and the text does not repeat the paragraph. ``split_lead_mentions`` finds the row in the HTML of a post (an own note or a remote post). A first paragraph that has mentions and other words (the usual reply form of Mastodon) is not a row: the post stays as it is. A post that has only the row stays as it is too.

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
_MAX_ROW_HTML = 20000


class _Row(HTMLParser):
    """Reads the inner HTML of one paragraph. ``ok`` stays true only when the paragraph has mentions, spaces, line breaks, and ``span`` wrappers."""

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


def split_lead_mentions(content_html: str) -> tuple[list[LeadMention], str]:
    """Split the leading mention row from the HTML of a post.

    Return the mentions of the first paragraph and the HTML after that paragraph when the first paragraph has only mentions (links whose text is ``@name`` or ``@name@host``, or ``@name@host`` text), spaces, and line breaks, and when text follows it. If not, return an empty list and the HTML without a change. The mentions keep their sequence; a repeated mention is in the list one time.

    The function does not sanitize. The caller sanitizes the rest of the HTML as before, and makes the row from the list.
    """
    source = content_html or ""
    match = _FIRST_PARAGRAPH.match(source)
    if match is None or len(match.group(1)) > _MAX_ROW_HTML:
        return [], source
    parser = _Row()
    parser.feed(match.group(1))
    parser.close()
    if not parser.ok or parser.link_text is not None or not parser.mentions:
        return [], source
    rest = source[match.end():]
    if not html.unescape(_TAGS.sub("", rest)).strip():
        return [], source
    seen: set[tuple[str, str | None]] = set()
    mentions: list[LeadMention] = []
    for mention in parser.mentions:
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
