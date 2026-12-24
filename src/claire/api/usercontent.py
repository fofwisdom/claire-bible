"""Usercontent isolated sub-application and capability viewing token management.

This module implements the usercontent sub-application for rendering user-authored and LLM-generated HTML
in an isolated origin (설계 §5.1–§5.2, §15 S1, §16.4 Rev. 2.3).

Key security features:
1. Capability viewing tokens: Short-term (default 1-hour / 3600s) capability URLs signed with HMAC-SHA256
   bound to (account_id, kb_id, doc_id, visibility_epoch, exp) via SecretService. Invalidated immediately
   upon visibility changes or expiration.
2. Sanitization: All HTML in static render profiles is sanitized via nh3 (allowlist sanitizer),
   completely stripping user scripts and inline event handlers (onerror, onload, onclick, etc.).
3. Strict Content Security Policy (CSP):
   - Static profile: frame-ancestors {scheme}://{app_host}; sandbox allow-popups allow-popups-to-escape-sandbox
   - Deck profile (``deck_content_security_policy``): script-src 'nonce-{nonce}' only, the nonce only on the scripts of the converter and the HUD; frame-ancestors {app origin} {usercontent origin}.
4. Cookie boundary: No cookies are read or set; incoming Cookie headers are ignored and Set-Cookie is blocked.
5. Opaque sandbox Origin: null requests are allowed for subresources (fonts, styles, scripts).
"""

from __future__ import annotations

import hashlib
import html
from html.parser import HTMLParser
import json
import hmac
import re
import secrets
import sqlite3
import time
import urllib.parse
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

import nh3
from starlette.applications import Starlette
from starlette.responses import FileResponse, HTMLResponse, PlainTextResponse, Response
from starlette.routing import Route
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from ..core.ports import get_document_renderer, get_slide_renderer, get_web_ui_renderer
from ..extract.presentation_service import presentation_file
from ..ontology.base import is_document_id
from ..federation.lead_mentions import lead_mentions_html, split_lead_mentions
from ..i18n.catalog import t as catalog_text
from ..store import db as dbm
from ..store.media import create_media_capability_token
from ..store.secrets import SecretService, get_secret_service

__all__ = [
    "DEFAULT_VIEWING_TOKEN_TTL",
    "create_public_render_token",
    "create_usercontent_app",
    "create_remote_token",
    "create_viewing_token",
    "extract_external_links",
    "mark_bare_url_links",
    "remote_item_list_fields",
    "remote_item_response",
    "remote_item_text",
    "sanitize_remote_html",
    "sanitize_usercontent_html",
    "verify_public_render_token",
    "verify_remote_token",
    "verify_viewing_token",
]

DEFAULT_VIEWING_TOKEN_TTL = 3600
ALLOWED_STATIC_PREFIXES = ("vendor/", "css/", "fonts/", "icons/")
DISALLOWED_STATIC_PREFIXES = ("js/",)


def create_viewing_token(
    account_id: int,
    kb_id: int,
    doc_id: int | str,
    visibility_epoch: int,
    expires_in: int = DEFAULT_VIEWING_TOKEN_TTL,
    *,
    secret_service: SecretService | None = None,
    now: float | None = None,
) -> str:
    """Create a capability viewing token binding (account_id, kb_id, doc_id, visibility_epoch, exp)."""
    current_time = int(now if now is not None else time.time())
    exp = current_time + int(expires_in)
    svc = secret_service or get_secret_service()
    derived_key = svc.derive_hmac_key("viewing_token")
    message = f"{int(account_id)}:{int(kb_id)}:{_token_doc_id(doc_id)}:{int(visibility_epoch)}:{exp}"
    sig = hmac.new(derived_key, message.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{exp}.{sig}"


def _token_doc_id(doc_id: int | str) -> str:
    """The document part of a viewing token: an integer, or a document ID (``doc_`` and hexadecimal digits). Other text is refused, so a separator cannot be in it."""
    if isinstance(doc_id, int):
        return str(int(doc_id))
    if isinstance(doc_id, str) and is_document_id(doc_id):
        return doc_id
    raise ValueError("invalid document id for a viewing token")


def verify_viewing_token(
    token: str,
    account_id: int,
    kb_id: int,
    doc_id: int | str,
    visibility_epoch: int,
    *,
    secret_service: SecretService | None = None,
    now: float | None = None,
) -> bool:
    """Verify a capability viewing token against binding (account_id, kb_id, doc_id, visibility_epoch)."""
    if not token or not isinstance(token, str):
        return False
    # If full URL parameter string was passed
    if "token=" in token:
        token = token.split("token=")[1].split("&")[0]
    sep = "." if "." in token else ("_" if "_" in token else (":" if ":" in token else None))
    if sep is None:
        return False
    parts = token.split(sep, 1)
    if len(parts) != 2:
        return False
    exp_str, sig = parts
    try:
        exp = int(exp_str)
    except (ValueError, TypeError):
        return False
    current_time = int(now if now is not None else time.time())
    if current_time > exp:
        return False
    try:
        doc_part = _token_doc_id(doc_id)
    except ValueError:
        return False
    svc = secret_service or get_secret_service()
    derived_key = svc.derive_hmac_key("viewing_token")
    message = f"{int(account_id)}:{int(kb_id)}:{doc_part}:{int(visibility_epoch)}:{exp}"
    expected_sig = hmac.new(derived_key, message.encode("utf-8"), hashlib.sha256).hexdigest()
    return hmac.compare_digest(sig, expected_sig)


def load_presentation_binding(db_path: Path | None, doc_id: str) -> dict[str, Any] | None:
    """Presentations are sealed for redesign; return None so no presentation viewing binding is issued."""
    return None


def presentation_viewing_token(db_path: Path | None, doc_id: str, *, secret_service: SecretService | None = None, now: float | None = None, expires_in: int = DEFAULT_VIEWING_TOKEN_TTL) -> str | None:
    """Presentations are sealed for redesign; return None without issuing a viewing token."""
    return None


def deck_content_security_policy(nonce: str, *, extra_sources: str = "", media_source: str | None = None, frame_ancestors: str, sandbox: bool) -> str:
    """The content security policy of a compiled deck (security review XSS-1).

    Only a script with ``nonce`` runs: ``nonce_trusted_deck_scripts`` gives it to the scripts of the converter and the HUD, never to a script inside the slides. Inline event handlers and ``javascript:`` addresses do not run. ``sandbox`` gives the deck an opaque origin; the app origin uses it when there is no usercontent host. ``extra_sources`` is the origin of the deck files when ``'self'`` does not name it (a sandboxed page).
    """
    sources = f"'self' {extra_sources}".strip()
    media_part = f" {media_source}" if media_source else ""
    policy = (
        "default-src 'none'; "
        f"script-src 'nonce-{nonce}'; "
        f"style-src {sources} 'unsafe-inline' https://fonts.googleapis.com; "
        f"font-src {sources} data: https://fonts.gstatic.com; "
        f"img-src {sources} data: https:{media_part}; "
        f"media-src {sources} data: https:{media_part}; "
        f"connect-src {sources}; "
        f"frame-src {sources}; "
        f"manifest-src {sources}; "
        f"base-uri {sources}; "
        "form-action 'none'; "
        "object-src 'none'; "
        f"frame-ancestors {frame_ancestors}"
    )
    if sandbox:
        policy += "; sandbox allow-scripts allow-popups allow-popups-to-escape-sandbox allow-modals"
    return policy


def sanitize_usercontent_html(raw_html: str) -> str:
    """Sanitize externally generated HTML using nh3, removing all user scripts and event handlers."""
    if not raw_html:
        return ""
    custom_attrs = dict(nh3.ALLOWED_ATTRIBUTES)
    custom_attrs["*"] = {"class", "id", "title", "aria-label", "aria-hidden", "role", "lang"}
    return nh3.clean(raw_html, attributes=custom_attrs)


# --- Remote items of the federation client (FEDERATION_REMOTE_READING_DESIGN.md Section 8, unit FP4-5) ---

# Elements that load a resource. Remote media comes only through the media proxy (Section 9, unit FP4-7): the render keeps ``img`` with the proxy address and removes all other resource elements.
_REMOTE_RESOURCE_TAGS = frozenset({"img", "picture", "source", "audio", "video", "track", "map", "area"})
_REMOTE_IMG_ATTRIBUTES = frozenset({"src", "alt", "title", "width", "height"})
_REMOTE_IMG_TAG_RE = re.compile(r"<img\b[^>]*>", re.IGNORECASE)
_REMOTE_IMG_ATTR_RE = re.compile(r'\b(src|alt|title|width|height)="([^"]*)"', re.IGNORECASE)

# Gives the proxy address of a remote media URL, or ``None`` when the URL has no proxy address (then the render has no element for it).
MediaUrlFn = Callable[[str], "str | None"]


def _remote_token_message(account_id: int, item_id: int, exp: int, kind: str = "remote") -> bytes:
    return f"{kind}:{int(account_id)}:{int(item_id)}:{exp}".encode("utf-8")


def create_remote_token(account_id: int, item_id: int, expires_in: int = DEFAULT_VIEWING_TOKEN_TTL, *, secret_service: SecretService | None = None, now: float | None = None, kind: str = "remote") -> str:
    """Make a viewing token of the kind ``remote``: it binds ``(account_id, item_id, exp)`` of one timeline item (Section 8 rule 2). A token of a document is not valid for an item, and the reverse. The kind ``feed`` is for one feed item (unit FP4-F3): a token of one kind is not valid for the other kind."""
    exp = int(now if now is not None else time.time()) + int(expires_in)
    key = (secret_service or get_secret_service()).derive_hmac_key("viewing_token")
    return f"{exp}.{hmac.new(key, _remote_token_message(account_id, item_id, exp, kind), hashlib.sha256).hexdigest()}"


def verify_remote_token(token: str, account_id: int, item_id: int, *, secret_service: SecretService | None = None, now: float | None = None, kind: str = "remote") -> bool:
    if not isinstance(token, str) or token.count(".") != 1:
        return False
    exp_text, signature = token.split(".")
    if not (exp_text.isascii() and exp_text.isdigit() and len(exp_text) <= 12):
        return False
    exp = int(exp_text)
    if int(now if now is not None else time.time()) > exp:
        return False
    key = (secret_service or get_secret_service()).derive_hmac_key("viewing_token")
    return hmac.compare_digest(signature, hmac.new(key, _remote_token_message(account_id, item_id, exp, kind), hashlib.sha256).hexdigest())


_PUBLIC_RENDER_KINDS = frozenset({"remote_rendition", "opinion"})
_SHORT_KEY_RE = re.compile(r"[0-9a-f]{16}")


def _public_render_message(kind: str, key: str, object_key: str, exp: int) -> bytes:
    return f"public:{kind}:{object_key}:{key}:{exp}".encode("utf-8")


def create_public_render_token(kind: Literal["remote_rendition", "opinion"], key: str, object_key: str = "", expires_in: int = DEFAULT_VIEWING_TOKEN_TTL, *, secret_service: SecretService | None = None, now: float | None = None) -> str:
    """Create a capability token for a public remote rendition or opinion frame."""
    if kind not in _PUBLIC_RENDER_KINDS:
        raise ValueError(f"unknown public render token kind: {kind!r}")
    exp = int(now if now is not None else time.time()) + int(expires_in)
    derived_key = (secret_service or get_secret_service()).derive_hmac_key("viewing_token")
    signature = hmac.new(derived_key, _public_render_message(kind, key, object_key, exp), hashlib.sha256).hexdigest()
    return f"{exp}.{signature}"


def verify_public_render_token(token: str, kind: str, key: str, object_key: str = "", *, secret_service: SecretService | None = None, now: float | None = None) -> bool:
    """Verify a public render token against its kind, keys, and expiration time."""
    if kind not in _PUBLIC_RENDER_KINDS or not isinstance(token, str) or token.count(".") != 1:
        return False
    exp_text, signature = token.split(".")
    if not (exp_text.isascii() and exp_text.isdigit() and len(exp_text) <= 12):
        return False
    exp = int(exp_text)
    if int(now if now is not None else time.time()) > exp:
        return False
    derived_key = (secret_service or get_secret_service()).derive_hmac_key("viewing_token")
    expected = hmac.new(derived_key, _public_render_message(kind, key, object_key, exp), hashlib.sha256).hexdigest()
    return hmac.compare_digest(signature, expected)


def _proxy_image_tag(match: re.Match[str], media_url: MediaUrlFn) -> str:
    """One sanitized ``img`` element with the proxy address in place of the remote address. Without a proxy address the element becomes its ``alt`` text."""
    attrs = {name.lower(): value for name, value in _REMOTE_IMG_ATTR_RE.findall(match.group(0))}
    proxied = media_url(html.unescape(attrs.get("src", "")).strip())
    if proxied is None:
        return attrs.get("alt", "")
    kept = "".join(f' {name}="{attrs[name]}"' for name in ("alt", "title", "width", "height") if attrs.get(name))
    return f'<img src="{html.escape(proxied, quote=True)}"{kept} loading="lazy" decoding="async" referrerpolicy="no-referrer">'


def sanitize_remote_html(raw_html: str, media_url: MediaUrlFn | None = None) -> str:
    """Sanitize the HTML of a remote server (Section 8 rule 3): the allowlist of ``sanitize_usercontent_html`` without the elements that load a resource. Each link opens a new tab and gives the remote site no referrer.

    With ``media_url``, an ``img`` stays and its ``src`` becomes the address of the media proxy (Section 9.1 rule 1). All other resource elements are removed, and without ``media_url`` the ``img`` elements too.
    """
    if not raw_html:
        return ""
    resource_tags = _REMOTE_RESOURCE_TAGS - {"img"} if media_url is not None else _REMOTE_RESOURCE_TAGS
    attributes = {tag: set(names) for tag, names in nh3.ALLOWED_ATTRIBUTES.items() if tag not in _REMOTE_RESOURCE_TAGS}
    if media_url is not None:
        attributes["img"] = set(_REMOTE_IMG_ATTRIBUTES)
    # ``class`` only: an ``id`` or a ``style`` of a remote server has no use in the frame.
    attributes["*"] = {"class", "title", "lang", "dir"}
    cleaned = nh3.clean(
        raw_html,
        tags=set(nh3.ALLOWED_TAGS) - resource_tags,
        attributes=attributes,
        url_schemes={"http", "https", "mailto"},
        link_rel="nofollow noopener noreferrer",
        set_tag_attribute_values={"a": {"target": "_blank"}},
    )
    if media_url is None:
        return cleaned
    return _REMOTE_IMG_TAG_RE.sub(lambda match: _proxy_image_tag(match, media_url), cleaned)


def remote_item_text(raw_html: str, limit: int = 600) -> str:
    """The plain text of remote HTML for the timeline list (Section 8 rule 1): the list has no remote HTML."""
    text = nh3.clean(re.sub(r"<(?:br\s*/?|/p|/div|/li|/h[1-6]|/blockquote)>", " ", raw_html or "", flags=re.IGNORECASE), tags=set())
    text = re.sub(r"\s+", " ", html.unescape(text)).strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def remote_item_list_fields(raw_html: str, limit: int = 600) -> dict[str, Any]:
    """The list fields of a post: ``text`` (plain text, as ``remote_item_text``) and ``lead_mentions`` (the leading mention row, ``federation.lead_mentions``). When the first paragraph starts with mentions (also the usual reply form of Mastodon: the mentions and then the text in one paragraph), ``text`` starts after them and ``lead_mentions`` has them (``label``, ``href``); if not, ``lead_mentions`` is empty."""
    mentions, rest = split_lead_mentions(raw_html or "")
    return {"text": remote_item_text(rest, limit), "lead_mentions": mentions}


class _ExternalLinkExtractor(HTMLParser):
    def __init__(self, max_links: int) -> None:
        super().__init__(convert_charrefs=True)
        self.max_links = max_links
        self.links: list[dict[str, str]] = []
        self._seen: set[str] = set()
        self._active_url: str | None = None
        self._label_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() != "a" or len(self.links) >= self.max_links:
            return
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        classes = set(attr_map.get("class", "").lower().split())
        rels = set(attr_map.get("rel", "").lower().split())
        if "mention" in classes or "hashtag" in classes or "tag" in rels:
            return
        href = attr_map.get("href", "").strip()
        if not href or len(href) > 2048:
            return
        parsed = urllib.parse.urlsplit(href)
        if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
            return
        normalized = urllib.parse.urlunsplit((parsed.scheme.lower(), parsed.netloc, parsed.path, parsed.query, parsed.fragment))
        if normalized in self._seen:
            return
        self._active_url = normalized
        self._label_parts = []

    def handle_data(self, data: str) -> None:
        if self._active_url is not None:
            self._label_parts.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() != "a" or self._active_url is None:
            return
        url = self._active_url
        raw_label = re.sub(r"\s+", " ", "".join(self._label_parts)).strip()
        self._active_url = None
        self._label_parts = []
        if url in self._seen or len(self.links) >= self.max_links:
            return
        self._seen.add(url)
        label = raw_label[:120] if raw_label else (url[:120])
        self.links.append({"url": url, "label": label})


def extract_external_links(content_html: str, *, max_links: int = 12) -> list[dict[str, str]]:
    """Extract safe ``http://`` / ``https://`` external hyperlinks from remote post or feed HTML."""
    if not content_html or max_links <= 0:
        return []
    parser = _ExternalLinkExtractor(max_links=int(max_links))
    try:
        parser.feed(content_html)
        parser.close()
    except Exception:  # noqa: BLE001
        return parser.links[: int(max_links)]
    return parser.links[: int(max_links)]


def _attachment_list(attachments: list[dict[str, Any]], media_url: MediaUrlFn | None = None) -> str:
    """The attachments of an item. With ``media_url``, an image, a video, or an audio attachment is an element with the address of the media proxy. Each attachment has a link to the remote server: the viewer contacts the remote server only by a click (RS3)."""
    from ..store.federation_media import attachment_kind

    rows = []
    for attachment in attachments:
        url = str(attachment.get("url") or "")
        if not url.startswith(("https://", "http://")):
            continue
        label = str(attachment.get("name") or attachment.get("media_type") or url)
        kind_text = str(attachment.get("media_type") or "")
        link = f'<a href="{html.escape(url, quote=True)}" target="_blank" rel="nofollow noopener noreferrer">{html.escape(label)}</a>{" <small>" + html.escape(kind_text) + "</small>" if kind_text and kind_text != label else ""}'
        kind = attachment_kind(attachment)
        proxied = media_url(url) if media_url is not None and kind is not None else None
        element = ""
        if proxied is not None:
            src = html.escape(proxied, quote=True)
            alt = html.escape(str(attachment.get("name") or ""), quote=True)
            if kind == "image":
                element = f'<img src="{src}" alt="{alt}" loading="lazy" decoding="async" referrerpolicy="no-referrer">'
            elif kind == "video":
                element = f'<video src="{src}" controls preload="none" title="{alt}"></video>'
            else:
                element = f'<audio src="{src}" controls preload="none" title="{alt}"></audio>'
        rows.append(f'<li data-media-kind="{kind or "link"}">{element}<span class="cb-remote-attachment-link">{link}</span></li>')
    return f'<ul class="cb-remote-attachments">{"".join(rows)}</ul>' if rows else ""


_BARE_URL_TEXT_RE = re.compile(r"^(?:https?://|www\.|[a-z0-9-]+(?:\.[a-z0-9-]+)+/)", re.I)
_CLASS_ATTR_RE = re.compile(r"""(\bclass\s*=\s*)(?:"([^"]*)"|'([^']*)'|([^\s"'=<>`]+))""", re.I)
_SKIP_URL_CLASSES = frozenset({"mention", "hashtag", "xref", "cb-prose-url"})


def _append_cb_prose_url_class(start_tag: str) -> str:
    """Append ``cb-prose-url`` to an HTML ``<a>`` start tag, preserving existing attributes and classes."""
    match = _CLASS_ATTR_RE.search(start_tag)
    if match:
        prefix = match.group(1)
        if match.group(2) is not None:
            new_attr = f'{prefix}"{match.group(2)} cb-prose-url"'
        elif match.group(3) is not None:
            new_attr = f"{prefix}'{match.group(3)} cb-prose-url'"
        else:
            new_attr = f'{prefix}"{match.group(4)} cb-prose-url"'
        return start_tag[: match.start()] + new_attr + start_tag[match.end() :]
    if start_tag.endswith("/>"):
        return start_tag[:-2] + ' class="cb-prose-url"/>'
    return start_tag[:-1] + ' class="cb-prose-url">'


class _BareUrlAnchorMarker(HTMLParser):
    """Locate ``<a>`` start tags whose visible text is a single bare URL token."""

    def __init__(self, line_offsets: list[int]) -> None:
        super().__init__(convert_charrefs=True)
        self._line_offsets = line_offsets
        self._stack: list[dict[str, Any]] = []
        self.replacements: list[tuple[int, int, str]] = []

    def _char_offset(self) -> int:
        line, col = self.getpos()
        return self._line_offsets[line - 1] + col

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() != "a":
            return
        raw_tag = self.get_starttag_text() or ""
        if not raw_tag:
            return
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        classes = set(attr_map.get("class", "").lower().split())
        rels = set(attr_map.get("rel", "").lower().split())
        start = self._char_offset()
        self._stack.append({
            "start": start,
            "end": start + len(raw_tag),
            "raw_tag": raw_tag,
            "skip": bool(classes & _SKIP_URL_CLASSES) or ("tag" in rels),
            "text_parts": [],
        })

    def handle_data(self, data: str) -> None:
        if self._stack:
            self._stack[-1]["text_parts"].append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() != "a" or not self._stack:
            return
        frame = self._stack.pop()
        if frame["skip"]:
            return
        visible = "".join(frame["text_parts"]).strip()
        if not visible or re.search(r"\s", visible) or not _BARE_URL_TEXT_RE.match(visible):
            return
        self.replacements.append((frame["start"], frame["end"], _append_cb_prose_url_class(frame["raw_tag"])))


def mark_bare_url_links(raw_html: str) -> str:
    """Add ``cb-prose-url`` to ``<a>`` elements whose visible text is a bare URL so CSS can break them cleanly."""
    if not raw_html or "<a" not in raw_html.lower():
        return raw_html
    line_offsets = [0]
    for idx, ch in enumerate(raw_html):
        if ch == "\n":
            line_offsets.append(idx + 1)
    parser = _BareUrlAnchorMarker(line_offsets)
    try:
        parser.feed(raw_html)
        parser.close()
    except Exception:  # noqa: BLE001
        return raw_html
    if not parser.replacements:
        return raw_html
    out = raw_html
    for start, end, new_tag in sorted(parser.replacements, key=lambda item: item[0], reverse=True):
        out = out[:start] + new_tag + out[end:]
    return out


# One fixed light surface: the frame has an opaque origin and cannot read the theme of the page around it.
# Includes the exact .cb-prose Card B rules, [lang]/[lang=""] isolation, :is(:lang(...)) profiles, and structural exclusions synchronized with src/bible/static/css/prose.css.
_REMOTE_STYLE = (
    "body{margin:0;padding:12px 14px;font:15px/1.65 system-ui,-apple-system,'Segoe UI',sans-serif;color:#1f2328;background:#fff}"
    ".cb-prose,.cb-prose [lang]{--cb-prose-indent:0;--cb-prose-cont-indent:0;--cb-prose-hyphens:none;--cb-prose-justify:inter-word}"
    ".cb-prose{word-break:normal;overflow-wrap:break-word;line-break:strict;text-autospace:normal}"
    ".cb-prose:is(:lang(ko),:lang(ja)),.cb-prose :is(:lang(ko),:lang(ja)){--cb-prose-indent:1em;--cb-prose-cont-indent:1em;--cb-prose-hyphens:none}"
    ".cb-prose:is(:lang(zh),:lang(zh-Hans),:lang(zh-Hant)),.cb-prose :is(:lang(zh),:lang(zh-Hans),:lang(zh-Hant)){--cb-prose-indent:2em;--cb-prose-cont-indent:2em;--cb-prose-hyphens:none}"
    ".cb-prose:is(:lang(en),:lang(fr),:lang(de),:lang(es),:lang(pt),:lang(it),:lang(nl),:lang(ca),:lang(gl),:lang(da),:lang(sv),:lang(nb),:lang(nn),:lang(no),:lang(fi),:lang(is),:lang(ga),:lang(cy),:lang(eu),:lang(pl),:lang(ro),:lang(hu),:lang(cs),:lang(tr),:lang(id),:lang(vi)),.cb-prose :is(:lang(en),:lang(fr),:lang(de),:lang(es),:lang(pt),:lang(it),:lang(nl),:lang(ca),:lang(gl),:lang(da),:lang(sv),:lang(nb),:lang(nn),:lang(no),:lang(fi),:lang(is),:lang(ga),:lang(cy),:lang(eu),:lang(pl),:lang(ro),:lang(hu),:lang(cs),:lang(tr),:lang(id),:lang(vi)){--cb-prose-indent:0;--cb-prose-cont-indent:1.5em}"
    ".cb-prose:is(:lang(en),:lang(fr),:lang(de),:lang(es),:lang(pt),:lang(it),:lang(nl),:lang(ca),:lang(gl),:lang(da),:lang(sv),:lang(nb),:lang(nn),:lang(no),:lang(fi),:lang(is),:lang(ga),:lang(cy),:lang(eu),:lang(pl),:lang(ro),:lang(hu),:lang(cs),:lang(tr)),.cb-prose :is(:lang(en),:lang(fr),:lang(de),:lang(es),:lang(pt),:lang(it),:lang(nl),:lang(ca),:lang(gl),:lang(da),:lang(sv),:lang(nb),:lang(nn),:lang(no),:lang(fi),:lang(is),:lang(ga),:lang(cy),:lang(eu),:lang(pl),:lang(ro),:lang(hu),:lang(cs),:lang(tr)){--cb-prose-hyphens:auto}"
    '.cb-prose[lang=""]{--cb-prose-indent:0;--cb-prose-cont-indent:0;--cb-prose-hyphens:none;--cb-prose-justify:inter-word}'
    ".cb-prose p{text-align:justify;text-align-last:start;text-justify:var(--cb-prose-justify);text-indent:var(--cb-prose-indent);hyphens:var(--cb-prose-hyphens)}"
    ".cb-prose p+p{text-indent:var(--cb-prose-cont-indent)}"
    ".cb-prose p:has(> img:only-child)+p,.cb-prose p:has(> a:only-child > img:only-child)+p{text-indent:var(--cb-prose-indent)}"
    ":is(.cb-prose,.cb-prose>.sc-body-part,.cb-prose>article)>p:not(:has(> img:only-child)):not(:has(> a:only-child > img:only-child)):is(:lang(en),:lang(fr),:lang(de),:lang(es),:lang(pt),:lang(it),:lang(nl),:lang(ca),:lang(gl),:lang(da),:lang(sv),:lang(nb),:lang(nn),:lang(no),:lang(fi),:lang(is),:lang(ga),:lang(cy),:lang(eu),:lang(pl),:lang(ro),:lang(hu),:lang(cs),:lang(tr),:lang(id),:lang(vi)):has(+ p){margin-block-end:0}"
    ":is(.cb-prose,.cb-prose>.sc-body-part,.cb-prose>article)>p:not(:has(> img:only-child)):not(:has(> a:only-child > img:only-child))+p:not(:has(> img:only-child)):not(:has(> a:only-child > img:only-child)):is(:lang(en),:lang(fr),:lang(de),:lang(es),:lang(pt),:lang(it),:lang(nl),:lang(ca),:lang(gl),:lang(da),:lang(sv),:lang(nb),:lang(nn),:lang(no),:lang(fi),:lang(is),:lang(ga),:lang(cy),:lang(eu),:lang(pl),:lang(ro),:lang(hu),:lang(cs),:lang(tr),:lang(id),:lang(vi)){margin-block-start:0}"
    ".cb-prose.cb-prose-clamp,.cb-prose.cb-prose-clamp p{--cb-prose-indent:0;--cb-prose-cont-indent:0;text-align:justify;text-align-last:start;text-justify:var(--cb-prose-justify);text-indent:0;hyphens:var(--cb-prose-hyphens)}"
    ".cb-prose :is(h1,h2,h3,h4,h5,h6,.title,pre,code,kbd,samp,blockquote,ul,ol,li,dt,dd,table,th,td,caption,figcaption,summary),.cb-prose :is(.listingblock,.literalblock,.mathblock,.stemblock,.quoteblock,.admonitionblock,.verseblock,.colist,.katex-display,.stt-trunc-banner),.cb-prose :is(.listingblock,.literalblock,.mathblock,.stemblock,.quoteblock,.admonitionblock,.verseblock,.colist,.stt-trunc-banner) p,.cb-prose :is(blockquote,li,td,th,figcaption,dd) p,.cb-prose p:has(> img:only-child),.cb-prose p:has(> a:only-child > img:only-child),.cb-prose.stt-trunc-banner p{text-indent:0;hyphens:none}"
    ".cb-prose :is(h1,h2,h3,h4,h5,h6,.title,pre,code,kbd,samp,th,figcaption,summary,.stt-trunc-banner),.cb-prose :is(pre,code,kbd,samp,.listingblock,.literalblock,.mathblock,.stemblock,.katex-display) p{text-align:start}"
    ".cb-prose :is(pre,code,kbd,samp,.listingblock pre,.literalblock pre){line-break:auto;overflow-wrap:normal}"
    ".cb-prose a[href]{overflow-wrap:anywhere}"
    ".cb-prose a.cb-prose-url{word-break:break-all;hyphens:none}"
    "a{color:#0969da}blockquote{margin:8px 0;padding-left:12px;border-left:3px solid #d0d7de;color:#57606a}pre{overflow:auto;padding:8px;background:#f6f8fa;border-radius:6px}"
    "img,video{max-width:100%;height:auto;border-radius:6px}audio{width:100%}"
    ".cb-remote-attachments{margin:12px 0 0;padding:8px 0 0;border-top:1px solid #d0d7de;font-size:13px;list-style:none}.cb-remote-attachments li{margin:0 0 10px}.cb-remote-attachments small{color:#57606a}"
    ".cb-remote-attachment-link{display:block}"
    ".cb-mention-row{display:flex;flex-wrap:wrap;gap:6px;margin:0 0 12px}.cb-mention{display:inline-block;padding:1px 10px;border:1px solid #d0d7de;border-radius:999px;background:#f6f8fa;color:#0969da;font-size:13px;line-height:1.6;text-decoration:none}"
)


def remote_item_response(*, content_html: str, attachments: list[dict[str, Any]], language: str | None, frame_ancestors: str, extra_headers: dict[str, str] | None = None, media_url: MediaUrlFn | None = None, media_source: str | None = None) -> Response:
    """The body of one timeline item as a page for a sandbox ``iframe`` (Section 8 rules 2 and 3).

    The policy permits no script and no form. Media loads only from ``media_source`` (the origin of the media proxy, or ``'self'``); without it the page loads no resource. ``sandbox`` gives the page an opaque origin; a link opens a new tab. ``frame_ancestors`` is the app origin, or ``'self'`` for the fallback on the app origin (rule 5).
    """
    from ..translation.detect import normalize_bcp47

    lang = html.escape(normalize_bcp47(language) or "", quote=True)
    if media_source is None:
        media_url = None
    # The mentions at the start of the first paragraph show as a row of mentions above the text (owner request and decision 2026-12-02). The row goes through the same sanitizer as the post.
    mentions, rest = split_lead_mentions(content_html)
    body_html = lead_mentions_html(mentions, label=catalog_text("post.mention.row_label")) + rest if mentions else content_html
    rendered_html = mark_bare_url_links(sanitize_remote_html(body_html, media_url))
    page = (
        f'<!DOCTYPE html>\n<html lang="{lang}">\n<head>\n<meta charset="utf-8">\n<meta name="viewport" content="width=device-width, initial-scale=1">\n<meta name="referrer" content="no-referrer">\n'
        f'<title>Remote post</title>\n<style>{_REMOTE_STYLE}</style>\n</head>\n<body class="cb-prose" lang="{lang}">\n<article>{rendered_html}</article>\n{_attachment_list(attachments, media_url)}\n</body>\n</html>'
    )
    media_policy = f" img-src {media_source}; media-src {media_source};" if media_source is not None else ""
    csp = f"default-src 'none';{media_policy} style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'; frame-ancestors {frame_ancestors}; sandbox allow-popups allow-popups-to-escape-sandbox"
    return HTMLResponse(page, headers={"content-security-policy": csp, "x-content-type-options": "nosniff", "referrer-policy": "no-referrer", "cache-control": "private, no-store", **(extra_headers or {})})


def remote_media_urls(db_path: Path | None, *, account_id: int, content_html: str, attachments: list[dict[str, Any]], media_base: str, secret_service: SecretService | None = None, now: float | None = None) -> MediaUrlFn:
    """Make the entries of the media cache for the media URLs of one item, and return the function that gives the proxy address of a URL (Section 9.1 rule 1).

    ``media_base`` is the origin of the media proxy, or an empty string for a path on this origin. A URL whose last fetch failed or was above the size limit has no proxy address: the render shows only the link to the remote URL (rule 4).
    """
    from ..federation.media_proxy import create_media_token
    from ..store import client_db
    from ..store import federation_media

    when = time.time() if now is None else now
    entries: dict[str, Any] = {}
    urls = federation_media.item_media_urls(content_html, attachments)
    if db_path is not None and urls:
        # A URL whose host a moderation rule refuses gets no entry and no proxy address: the render shows only the link (FEDERATED_SERVER_MANAGEMENT_DESIGN.md Section 8.4).
        from ..federation.media_proxy import rejected_media_urls

        refused = rejected_media_urls(Path(db_path), urls)
        urls = [url for url in urls if url not in refused]
    if db_path is not None and urls and client_db.client_db_path(db_path).exists():
        conn = client_db.connect_client_existing(client_db.client_db_path(db_path))
        try:
            entries = federation_media.register_urls(conn, urls, now=when)
            conn.commit()
        finally:
            conn.close()

    def media_url(url: str) -> str | None:
        entry = entries.get(url)
        if entry is None or entry.state in ("failed", "too_large"):
            return None
        return f"{media_base}/media/remote/{entry.url_hash}?t={create_media_token(account_id, entry.url_hash, secret_service=secret_service, now=when)}"

    return media_url


def load_remote_item(db_path: Path | None, item_id: int) -> dict[str, Any] | None:
    """Read the columns that the render needs from ``client.db`` next to ``claire.db``, or ``None``."""
    from ..store import client_db

    if db_path is None:
        return None
    client_path = client_db.client_db_path(db_path)
    if not client_path.exists():
        return None
    conn = client_db.connect_client_existing(client_path, readonly=True)
    try:
        row = conn.execute("SELECT account_id, content_html, attachments_json, language FROM federation_timeline_items WHERE id=?", (item_id,)).fetchone()
    finally:
        conn.close()
    if row is None:
        return None
    return {"account_id": int(row[0]), "content_html": str(row[1]), "attachments": json.loads(row[2]), "language": row[3]}


# --- Feed items (FEDERATION_REMOTE_READING_DESIGN.md Section 1.3 rule 7, unit FP4-F3) ---

FEED_TOKEN_KIND = "feed"
_URL_ATTRIBUTE_RE = re.compile(r"""\b(href|src)(\s*=\s*)(["'])(.*?)\3""", re.IGNORECASE | re.DOTALL)


def absolute_urls(raw_html: str, base_url: str | None) -> str:
    """Make each relative ``href`` and ``src`` of feed HTML absolute against ``base_url``. The frame has an other origin, thus a relative address has no use there. The result is not safe HTML: the caller sanitizes it after this step."""
    if not raw_html or not base_url:
        return raw_html or ""

    def _join(match: re.Match[str]) -> str:
        value = html.unescape(match.group(4)).strip()
        if not value or value.startswith("#") or re.match(r"[a-zA-Z][a-zA-Z0-9+.-]*:", value):
            return match.group(0)
        try:
            joined = urllib.parse.urljoin(base_url, value)
        except ValueError:
            return match.group(0)
        return f'{match.group(1)}{match.group(2)}"{html.escape(joined, quote=True)}"'

    return _URL_ATTRIBUTE_RE.sub(_join, raw_html)


def load_feed_item(db_path: Path | None, item_id: int) -> dict[str, Any] | None:
    """Read the columns that the render of one feed item needs from ``client.db`` next to ``claire.db``, or ``None``. The body is ``content``, or ``summary`` when the item has no content."""
    from ..store import client_db

    if db_path is None:
        return None
    client_path = client_db.client_db_path(db_path)
    if not client_path.exists():
        return None
    conn = client_db.connect_client_existing(client_path, readonly=True)
    try:
        row = conn.execute("SELECT i.account_id, i.content, i.summary, i.url, f.site_url, f.url, i.language FROM feed_items i JOIN feed_subscriptions f ON f.id=i.feed_id WHERE i.id=?", (item_id,)).fetchone()
    finally:
        conn.close()
    if row is None:
        return None
    return {"account_id": int(row[0]), "content_html": absolute_urls(str(row[1] or row[2] or ""), row[3] or row[4] or row[5]), "attachments": [], "language": row[6]}


def load_public_remote_rendition(db_path: Path | None, key: str, *, now: float | None = None) -> dict[str, Any] | None:
    """Read one non-expired, non-blocked remote rendition body from ``claire.db`` by its short key."""
    from ..federation.knowledge import vocabulary
    from ..store import federation as federation_store

    if db_path is None or not db_path.exists() or not _SHORT_KEY_RE.fullmatch(key):
        return None
    when = time.time() if now is None else now
    conn = dbm.connect_existing(db_path, readonly=True)
    try:
        rows = conn.execute("SELECT iri, domain, template, body_html, language FROM remote_renditions WHERE expires_at > ? AND body_html IS NOT NULL AND cached_body_hash = body_hash", (when,)).fetchall()
        for iri, domain, template, body_html, language in rows:
            if hashlib.sha256(str(iri).encode("utf-8")).hexdigest()[:16] != key:
                continue
            if str(template) not in vocabulary.TEMPLATES or federation_store.blocking_domain(conn, str(domain)) is not None:
                return None
            return {"body_html": str(body_html), "language": language}
        return None
    finally:
        conn.close()


def load_public_opinion(db_path: Path | None, object_key: str, key: str) -> dict[str, Any] | None:
    """Read one non-hidden, non-blocked opinion from ``client.db`` by object and opinion short keys."""
    from ..store import client_db
    from ..store import federation as federation_store
    from ..store import federation_opinions as opinions_store

    if db_path is None or not db_path.exists() or not _SHORT_KEY_RE.fullmatch(object_key) or not _SHORT_KEY_RE.fullmatch(key):
        return None
    client_path = client_db.client_db_path(db_path)
    if not client_path.exists():
        return None
    client = client_db.connect_client_existing(client_path, readonly=True)
    conn = dbm.connect_existing(db_path, readonly=True)
    try:
        for obj_iri in opinions_store.object_iris(client):
            if opinions_store.opinion_key(obj_iri) != object_key:
                continue
            for opinion in opinions_store.opinions_of(client, obj_iri):
                if opinions_store.opinion_key(opinion.opinion_iri) != key:
                    continue
                hosts = [federation_store.iri_host(iri) for iri in (opinion.object_iri, opinion.opinion_iri, opinion.author_iri)]
                if any(host is None or federation_store.blocking_domain(conn, host) is not None for host in hosts):
                    return None
                return {"content_html": opinion.content_html, "attachments": opinion.attachments, "language": opinion.language}
        return None
    finally:
        conn.close()
        client.close()


class _CookielessMiddleware:
    """ASGI middleware to strip Cookie headers and prevent Set-Cookie on usercontent host."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            headers = [
                (k, v)
                for k, v in scope.get("headers", [])
                if k.lower() != b"cookie"
            ]
            clean_scope = {**scope, "headers": headers}

            async def safe_send(message: Message) -> None:
                if message["type"] == "http.response.start":
                    resp_headers = [
                        (k, v)
                        for k, v in message.get("headers", [])
                        if k.lower() != b"set-cookie"
                    ]
                    message = {**message, "headers": resp_headers}
                await send(message)

            await self.app(clean_scope, receive, safe_send)
        else:
            await self.app(scope, receive, send)


def create_usercontent_app(
    settings: Any,
    *,
    theme_manager: Any | None = None,
    secret_service: SecretService | None = None,
    roles: Any | None = None,
    now: Callable[[], float] | None = None,
) -> ASGIApp:
    """Create Starlette ASGI application for the usercontent host (설계 §5.1–§5.2)."""
    db_path_val = getattr(settings, "db_file", None) or getattr(settings, "CLAIRE_DB_PATH", "data/claire.db")
    db_path = Path(db_path_val) if db_path_val else None

    # Derive role hosts if not passed
    scheme = getattr(roles, "scheme", "http") if roles else "http"
    app_host = getattr(roles, "app", "127.0.0.1:8766") if roles else "127.0.0.1:8766"
    usercontent_host = getattr(roles, "usercontent", None) or getattr(roles, "app", "127.0.0.1:8767")
    app_origin = f"{scheme}://{app_host}"
    usercontent_origin = f"{scheme}://{usercontent_host}"

    def _sign_media_token(*, account_id: int, kb_id: int, visibility_epoch: int, key: str, expires_in: int) -> str:
        return create_media_capability_token(account_id=account_id, kb_id=kb_id, visibility_epoch=visibility_epoch, key=key, expires_in=expires_in, secret_service=secret_service)

    def _resolve_document_and_theme(doc_id_val: int | str) -> tuple[dict[str, Any], dict[str, Any]] | None:
        if not db_path or not db_path.exists():
            return None
        conn = dbm.connect_existing(db_path, readonly=True)
        try:
            conn.row_factory = sqlite3.Row
            row = conn.execute("SELECT * FROM documents WHERE id = ?", (str(doc_id_val),)).fetchone()
            if row is None and isinstance(doc_id_val, int):
                row = conn.execute("SELECT * FROM documents WHERE id = ?", (doc_id_val,)).fetchone()
            if row is None:
                return None
            doc_dict = dict(row)
            if str(doc_dict.get("extraction_status") or "extracted") == "pending":
                return None
            kb_id = doc_dict.get("kb_id", 0)
            theme_row = conn.execute("SELECT * FROM knowledge_bases WHERE id = ?", (kb_id,)).fetchone()
            if theme_row is not None:
                theme_dict = dict(theme_row)
            else:
                theme_dict = {"id": kb_id, "account_id": 1, "visibility_epoch": 1, "is_public": 1}
            return doc_dict, theme_dict
        finally:
            conn.close()

    async def static_asset_route(request: Any) -> Response:
        path = request.path_params.get("path", "").lstrip("/")
        if any(path.startswith(d) for d in DISALLOWED_STATIC_PREFIXES) or path == "js" or "/js/" in path:
            return PlainTextResponse("Not Found", status_code=404)
        if not any(path.startswith(prefix) for prefix in ALLOWED_STATIC_PREFIXES):
            return PlainTextResponse("Not Found", status_code=404)
        static_dir = get_web_ui_renderer().static_dir.resolve()
        file_path = (static_dir / path).resolve()
        if not file_path.is_relative_to(static_dir) or not file_path.is_file():
            return PlainTextResponse("Not Found", status_code=404)

        return FileResponse(
            file_path,
            headers={
                "access-control-allow-origin": "*",
                "access-control-allow-methods": "GET, HEAD, OPTIONS",
                "x-content-type-options": "nosniff",
            },
        )

    async def render_doc_route(request: Any) -> Response:
        doc_id_raw = request.path_params.get("id")
        try:
            doc_id = int(doc_id_raw)
        except (ValueError, TypeError):
            return PlainTextResponse("Bad Request", status_code=400)

        resolved = _resolve_document_and_theme(doc_id)
        if resolved is None:
            return PlainTextResponse("Document not found", status_code=404)

        doc_dict, theme_dict = resolved
        account_id = theme_dict.get("account_id") or 1
        kb_id = theme_dict.get("id") or 0
        visibility_epoch = theme_dict.get("visibility_epoch") or 1
        is_theme_public = bool(theme_dict.get("is_public", 1))
        is_hidden = bool(doc_dict.get("hidden", 0))
        is_private = (not is_theme_public) or is_hidden

        if is_private:
            token = request.query_params.get("token") or request.query_params.get("s")
            if not token and "sig" in request.query_params and "exp" in request.query_params:
                token = f"{request.query_params['exp']}.{request.query_params['sig']}"
            if not token:
                return PlainTextResponse("Forbidden: viewing token required for private content", status_code=403)
            cur_now = now() if now is not None else None
            is_valid = verify_viewing_token(
                token=token,
                account_id=account_id,
                kb_id=kb_id,
                doc_id=doc_id,
                visibility_epoch=visibility_epoch,
                secret_service=secret_service,
                now=cur_now,
            )
            if not is_valid:
                return PlainTextResponse("Forbidden: invalid or expired viewing token", status_code=403)

        raw_content = doc_dict.get("detail_html") or doc_dict.get("detail") or doc_dict.get("raw_text") or ""
        if not raw_content:
            raw_content = f"<h1>{html.escape(doc_dict.get('title') or 'Document')}</h1>"

        raw_content = get_document_renderer().transform_media_urls_in_html(
            raw_content,
            is_public=not is_private,
            account_id=account_id,
            kb_id=kb_id,
            visibility_epoch=visibility_epoch,
            roles=roles,
            token_signer=_sign_media_token,
        )
        cleaned_body = sanitize_usercontent_html(raw_content)
        title_str = html.escape(doc_dict.get("title") or "Document")
        from ..translation.detect import compatible_meta_lang, normalize_bcp47

        raw_detail_lang = doc_dict.get("detail_lang")
        doc_render_lang = normalize_bcp47(raw_detail_lang) if isinstance(raw_detail_lang, str) else None
        if doc_render_lang is None:
            lang_sample = str(doc_dict.get("detail") or doc_dict.get("raw_text") or "") or re.sub(r"<[^>]+>", " ", str(doc_dict.get("detail_html") or ""))
            raw_meta = doc_dict.get("meta")
            meta_lang: str | None = None
            if isinstance(raw_meta, str) and raw_meta.strip():
                try:
                    parsed_meta = json.loads(raw_meta)
                    if isinstance(parsed_meta, dict) and isinstance(parsed_meta.get("lang"), str):
                        meta_lang = parsed_meta["lang"]
                except ValueError:
                    meta_lang = None
            doc_render_lang = compatible_meta_lang(lang_sample, meta_lang) or compatible_meta_lang(lang_sample, doc_dict.get("lang"))
        lang_attr = html.escape(doc_render_lang or "", quote=True)
        doc_html = f"""<!DOCTYPE html>
<html lang="{lang_attr}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title_str}</title>
<link rel="stylesheet" href="/static/css/theme.css">
<link rel="stylesheet" href="/static/css/prose.css">
<link rel="stylesheet" href="/static/css/reader.css">
<link rel="stylesheet" href="/static/css/doc_view.css">
</head>
<body class="cb-static-render">
<article class="cb-document-content doc-content cb-prose" lang="{lang_attr}">
{cleaned_body}
</article>
</body>
</html>"""

        media_host = getattr(roles, "media", None) if roles else None
        media_part = f" {scheme}://{media_host}" if media_host else ""
        csp = (
            "default-src 'none'; "
            "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
            "font-src 'self' data: https://fonts.gstatic.com; "
            f"img-src 'self' data: https:{media_part}; "
            f"media-src 'self' data: https:{media_part}; "
            f"frame-ancestors {app_origin}; "
            "sandbox allow-popups allow-popups-to-escape-sandbox"
        )
        headers = {
            "content-security-policy": csp,
            "x-content-type-options": "nosniff",
            "cache-control": "private, no-store",
            "access-control-allow-origin": "*",
        }
        return HTMLResponse(doc_html, headers=headers)

    async def render_remote_route(request: Any) -> Response:
        """``GET /render/remote/{item_id}?t={token}`` (FEDERATION_REMOTE_READING_DESIGN.md Section 8 rule 2). A token that is absent, expired, or of another item or account gets the same 404 as an item that does not exist."""
        item_id = int(request.path_params["id"])
        item = load_remote_item(db_path, item_id)
        token = request.query_params.get("t", "")
        if item is None or not verify_remote_token(token, item["account_id"], item_id, secret_service=secret_service, now=now() if now is not None else None):
            return PlainTextResponse("Not Found", status_code=404)
        # Section 9.1 rule 1: the media of the body comes from the media host. A server without a media host has no media in a body on this host.
        media_origin = roles.origin("media") if roles is not None and hasattr(roles, "origin") else None
        media_url = None
        if media_origin is not None:
            media_url = remote_media_urls(db_path, account_id=item["account_id"], content_html=item["content_html"], attachments=item["attachments"], media_base=media_origin, secret_service=secret_service, now=now() if now is not None else None)
        return remote_item_response(content_html=item["content_html"], attachments=item["attachments"], language=item["language"], frame_ancestors=app_origin, media_url=media_url, media_source=media_origin)

    async def render_feed_route(request: Any) -> Response:
        """``GET /render/feed/{item_id}?t={token}`` (unit FP4-F3): the body of one feed item, with the rules of ``render_remote_route``. The token has the kind ``feed``."""
        item_id = int(request.path_params["id"])
        item = load_feed_item(db_path, item_id)
        token = request.query_params.get("t", "")
        if item is None or not verify_remote_token(token, item["account_id"], item_id, secret_service=secret_service, now=now() if now is not None else None, kind=FEED_TOKEN_KIND):
            return PlainTextResponse("Not Found", status_code=404)
        media_origin = roles.origin("media") if roles is not None and hasattr(roles, "origin") else None
        media_url = None
        if media_origin is not None:
            media_url = remote_media_urls(db_path, account_id=item["account_id"], content_html=item["content_html"], attachments=[], media_base=media_origin, secret_service=secret_service, now=now() if now is not None else None)
        return remote_item_response(content_html=item["content_html"], attachments=[], language=item["language"], frame_ancestors=app_origin, media_url=media_url, media_source=media_origin)

    async def render_remote_rendition_route(request: Any) -> Response:
        """``GET /render/remote-rendition/{key}?t={token}``: render one public cached remote rendition in a sandbox frame."""
        key = str(request.path_params.get("key", ""))
        token = request.query_params.get("t", "")
        cur_now = now() if now is not None else None
        if not _SHORT_KEY_RE.fullmatch(key) or not verify_public_render_token(token, "remote_rendition", key, secret_service=secret_service, now=cur_now):
            return PlainTextResponse("Not Found", status_code=404)
        item = load_public_remote_rendition(db_path, key, now=cur_now)
        if item is None:
            return PlainTextResponse("Not Found", status_code=404)
        media_origin = roles.origin("media") if roles is not None and hasattr(roles, "origin") else None
        media_url = remote_media_urls(db_path, account_id=0, content_html=item["body_html"], attachments=[], media_base=media_origin, secret_service=secret_service, now=cur_now) if media_origin is not None else None
        return remote_item_response(content_html=item["body_html"], attachments=[], language=item["language"], frame_ancestors=app_origin, extra_headers={"x-robots-tag": "noindex, nofollow"}, media_url=media_url, media_source=media_origin)

    async def render_opinion_route(request: Any) -> Response:
        """``GET /render/opinion/{object_key}/{key}?t={token}``: render one public non-hidden opinion in a sandbox frame."""
        object_key = str(request.path_params.get("object_key", ""))
        key = str(request.path_params.get("key", ""))
        token = request.query_params.get("t", "")
        cur_now = now() if now is not None else None
        if not _SHORT_KEY_RE.fullmatch(object_key) or not _SHORT_KEY_RE.fullmatch(key) or not verify_public_render_token(token, "opinion", key, object_key, secret_service=secret_service, now=cur_now):
            return PlainTextResponse("Not Found", status_code=404)
        item = load_public_opinion(db_path, object_key, key)
        if item is None:
            return PlainTextResponse("Not Found", status_code=404)
        media_origin = roles.origin("media") if roles is not None and hasattr(roles, "origin") else None
        media_url = remote_media_urls(db_path, account_id=0, content_html=item["content_html"], attachments=item["attachments"], media_base=media_origin, secret_service=secret_service, now=cur_now) if media_origin is not None else None
        return remote_item_response(content_html=item["content_html"], attachments=item["attachments"], language=item["language"], frame_ancestors=app_origin, extra_headers={"x-robots-tag": "noindex, nofollow"}, media_url=media_url, media_source=media_origin)

    async def presentation_route(request: Any) -> Response:
        """``GET /p/presentation``: sealed for redesign (returns 404 Not Found)."""
        return PlainTextResponse("Not Found", status_code=404, headers={"cache-control": "no-store"})

    app = Starlette(
        routes=[
            Route("/static/{path:path}", static_asset_route, methods=["GET", "HEAD"]),
            Route("/render/doc/{id:int}", render_doc_route, methods=["GET", "HEAD"]),
            Route("/render/doc/{id}", render_doc_route, methods=["GET", "HEAD"]),
            Route("/render/remote/{id:int}", render_remote_route, methods=["GET", "HEAD"]),
            Route("/render/feed/{id:int}", render_feed_route, methods=["GET", "HEAD"]),
            Route("/render/remote-rendition/{key}", render_remote_rendition_route, methods=["GET", "HEAD"]),
            Route("/render/opinion/{object_key}/{key}", render_opinion_route, methods=["GET", "HEAD"]),
            Route("/p/presentation", presentation_route, methods=["GET", "HEAD"]),
        ],
    )
    return _CookielessMiddleware(app)
