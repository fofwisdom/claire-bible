"""Text of an own note (FEDERATION_REMOTE_READING_DESIGN.md Section 5.4 rules 3 and 12, RS10, unit FP4-9).

The owner enters plain text. This module makes the HTML of the note: paragraphs, line breaks, links, mentions (``@name@host``), and hashtags (``#tag``). Each character of the text is escaped, and ``nh3`` cleans the result with a small allowlist. The HTML has no remote resource and no script.

The module has no I/O and knows no table.
"""

from __future__ import annotations

import html
import re
import unicodedata
from dataclasses import dataclass
from urllib.parse import quote, urlsplit

import nh3

__all__ = [
    "NOTE_HASHTAG_MAX_CHARS",
    "NOTE_MAX_MENTIONS",
    "NOTE_MAX_TAGS",
    "NOTE_SUMMARY_MAX_CHARS",
    "NoteTextError",
    "RenderedNote",
    "hashtag_href",
    "label_to_hashtag",
    "normalize_handle",
    "normalize_hashtag",
    "normalize_language",
    "normalize_text",
    "render_note",
]

# The largest number of different mentions and hashtags of one note. A mention is a delivery to a remote server (a known spam pattern).
NOTE_MAX_MENTIONS = 16
NOTE_MAX_TAGS = 32
NOTE_SUMMARY_MAX_CHARS = 500
NOTE_HASHTAG_MAX_CHARS = 100

_URL = r"(?<![A-Za-z0-9_])https?://[^\s<>\"']+"
_MENTION = r"(?<![\w/@.])@[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}@[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?"
_HASHTAG = r"(?<![\w/&#\uff03])[#\uff03]\w+"
_TOKEN = re.compile(f"(?P<url>{_URL})|(?P<mention>{_MENTION})|(?P<tag>{_HASHTAG})")
_LANGUAGE = re.compile(r"^[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8}){0,3}$")
_HANDLE = re.compile(r"^@?([A-Za-z0-9_][A-Za-z0-9_.-]{0,63})@([A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?)$")
_PARAGRAPH_BREAK = re.compile(r"\n[ \t]*\n+")
_WORD_RUNS = re.compile(r"[^\W_]+", re.UNICODE)
# Characters that end a sentence after an address are not a part of the address.
_URL_TRAILING_SENTENCE = ".,;:!?'\""
_URL_REL = "nofollow noopener noreferrer"
_HASHTAG_REL = "tag nofollow noopener noreferrer"


class NoteTextError(ValueError):
    """The text of a note is not valid. ``code`` is the error code of the route."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, slots=True)
class RenderedNote:
    html: str
    # The handles in the text, ``@name@host`` with a lowercase host, in the sequence of the text, each one time.
    mentions: tuple[str, ...]
    # The hashtags in the text without ``#``, in the sequence of the text, each one time (the comparison ignores case).
    tags: tuple[str, ...]


def normalize_text(text: str) -> str:
    """Line ends as ``\\n``, no control character except a line end and a tab, no space at the ends."""
    cleaned = text.replace("\r\n", "\n").replace("\r", "\n")
    cleaned = "".join(ch for ch in cleaned if ch in "\n\t" or (ord(ch) >= 32 and not (0x7F <= ord(ch) <= 0x9F)))
    return cleaned.strip()


def normalize_handle(value: str) -> str | None:
    """``@name@host`` with a lowercase host, or ``None`` when the value is not a handle."""
    match = _HANDLE.match(value.strip())
    return None if match is None else f"@{match.group(1)}@{match.group(2).lower()}"


def normalize_language(value: str) -> str | None:
    """A language tag (BCP 47, short form), or ``None`` when the value is not one."""
    text = value.strip()
    return text if _LANGUAGE.match(text) else None


def normalize_hashtag(value: str) -> str:
    """Normalize a hashtag name with Unicode NFKC and lowercase."""
    return unicodedata.normalize("NFKC", value).lower()


def label_to_hashtag(label: str, *, max_chars: int = 64) -> str | None:
    """Convert a label to a valid hashtag name without ``#``, or ``None`` when it cannot make one."""
    nfkc = unicodedata.normalize("NFKC", label)
    words = _WORD_RUNS.findall(nfkc)
    if not words:
        return None
    joined = words[0] if len(words) == 1 else "".join(word[0].upper() + word[1:] for word in words)
    if not joined or not any(ch.isalpha() for ch in joined) or len(joined) > max_chars:
        return None
    return joined


def hashtag_href(origin: str, tag: str) -> str:
    """The address of a hashtag in the HTML and in the ``Hashtag`` tag. Claire has no page for a hashtag yet: the address identifies the tag only."""
    return f"{origin}/tags/{quote(normalize_hashtag(tag), safe='')}"


def _trim_url(token: str) -> str:
    """Remove trailing sentence punctuation and unmatched closing brackets from a candidate address."""
    while token:
        last = token[-1]
        if last in _URL_TRAILING_SENTENCE:
            token = token[:-1]
        elif last == ")" and token.count(")") > token.count("("):
            token = token[:-1]
        elif last == "]" and token.count("]") > token.count("["):
            token = token[:-1]
        elif last == "}" and token.count("}") > token.count("{"):
            token = token[:-1]
        else:
            break
    return token


def _is_valid_url(token: str) -> bool:
    """Return True when ``token`` is a valid ``http`` or ``https`` address with a dotted host."""
    if "<" in token or ">" in token:
        return False
    try:
        parsed = urlsplit(token)
        _ = parsed.port
    except ValueError:
        return False
    if parsed.scheme.lower() not in ("http", "https"):
        return False
    host = parsed.hostname
    if not host or "." not in host or host.startswith(".") or host.endswith(".") or ".." in host:
        return False
    return True


def _line_html(line: str, origin: str, mention_iris: dict[str, str | None], mentions: dict[str, None], tags: dict[str, str]) -> str:
    parts: list[str] = []
    position = 0
    for match in _TOKEN.finditer(line):
        token = match.group(0)
        end = match.end()
        if match.lastgroup == "url":
            trimmed = _trim_url(token)
            if not _is_valid_url(trimmed):
                continue
            end = match.start() + len(trimmed)
            parts.append(html.escape(line[position : match.start()], quote=False))
            address = html.escape(trimmed, quote=True)
            parts.append(f'<a href="{address}" rel="{_URL_REL}" target="_blank">{address}</a>')
        elif match.lastgroup == "mention":
            handle = normalize_handle(token)
            if handle is None:
                continue
            parts.append(html.escape(line[position : match.start()], quote=False))
            mentions.setdefault(handle, None)
            label = html.escape(handle, quote=False)
            iri = mention_iris.get(handle)
            parts.append(f'<span class="h-card"><a href="{html.escape(iri, quote=True)}" class="u-url mention" rel="{_URL_REL}">{label}</a></span>' if iri else f'<span class="h-card">{label}</span>')
        else:
            name = token[1:]
            # A hashtag must have at least one alphabetic character and stay within the length limit.
            if len(name) > NOTE_HASHTAG_MAX_CHARS or not any(ch.isalpha() for ch in name):
                continue
            parts.append(html.escape(line[position : match.start()], quote=False))
            tags.setdefault(normalize_hashtag(name), name)
            parts.append(f'<a href="{html.escape(hashtag_href(origin, name), quote=True)}" class="mention hashtag" rel="{_HASHTAG_REL}">#{html.escape(name, quote=False)}</a>')
        position = end
    parts.append(html.escape(line[position:], quote=False))
    return "".join(parts)


def render_note(text: str, *, origin: str, mention_iris: dict[str, str | None] | None = None, quote_url: str | None = None) -> RenderedNote:
    """Make the HTML of a note from its plain text (Section 5.4 rule 3).

    ``mention_iris`` gives the actor IRI of a handle that Claire knows. A mention with an IRI is a link; a mention without one is text, and the sidecar resolves it for the ``Mention`` tag. ``origin`` is the canonical origin of this server (hashtag addresses).

    ``quote_url`` is the address of the object that the note quotes (Section 5.4 rule 5, unit FP4-9Q). The HTML gets a last paragraph with a link to it (class ``quote-inline``), for a reader that does not show quotes; the paragraph stays in all quote states.

    Raises ``NoteTextError``: ``empty_content``, ``too_many_mentions``, ``too_many_tags``.
    """
    body = normalize_text(text)
    if not body:
        raise NoteTextError("empty_content")
    known = mention_iris or {}
    mentions: dict[str, None] = {}
    tags: dict[str, str] = {}
    paragraphs = []
    for block in _PARAGRAPH_BREAK.split(body):
        lines = [_line_html(line, origin, known, mentions, tags) for line in block.split("\n")]
        paragraphs.append(f"<p>{'<br>'.join(lines)}</p>")
    if len(mentions) > NOTE_MAX_MENTIONS:
        raise NoteTextError("too_many_mentions")
    if len(tags) > NOTE_MAX_TAGS:
        raise NoteTextError("too_many_tags")
    if quote_url:
        address = html.escape(quote_url, quote=True)
        paragraphs.append(f'<p class="quote-inline">RE: <a href="{address}" rel="{_URL_REL}" target="_blank">{address}</a></p>')
    # RS10: the allowlist has no element that loads a resource. Explicit rel values stay intact with link_rel=None.
    cleaned = nh3.clean("".join(paragraphs), tags={"p", "br", "a", "span"}, attributes={"a": {"href", "class", "rel", "target"}, "span": {"class"}, "p": {"class"}}, url_schemes={"http", "https"}, link_rel=None)
    return RenderedNote(html=cleaned, mentions=tuple(mentions), tags=tuple(tags.values()))
