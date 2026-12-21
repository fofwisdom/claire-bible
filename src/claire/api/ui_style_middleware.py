"""UI style cookie helpers and zero-FOUC HTML injection middleware."""

from __future__ import annotations

import html
import re
from typing import Any

from starlette.requests import Request
from starlette.responses import Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from ..accounts.ui_style_prefs import (
    DEFAULT_UI_STYLE,
    UI_STYLE_COOKIE_MAX_AGE,
    UI_STYLE_COOKIE_NAME,
    read_server_ui_style,
    resolve_effective_ui_style,
)
from ..core.ports import RendererNotConfiguredError, get_web_ui_renderer
from .principal import PRINCIPAL_STATE_KEY, Principal

_HTML_TAG_RE = re.compile(r"<html\b([^>]*)>", re.IGNORECASE)
_DATA_UI_STYLE_ATTR_RE = re.compile(r"""\bdata-ui-style\s*=\s*(?:"[^"]*"|'[^']*'|[^\s>]+)""", re.IGNORECASE)
_HEAD_CLOSE_RE = re.compile(r"</head\s*>", re.IGNORECASE)
_STYLE_LINK_ID_RE = re.compile(r"""\bid\s*=\s*["']claire-ui-style-link["']""", re.IGNORECASE)

__all__ = [
    "UIStyleMiddleware",
    "clear_ui_style_cookie",
    "inject_ui_style_into_html",
    "set_ui_style_cookie",
]


def set_ui_style_cookie(response: Response, style_id: str, *, secure: bool) -> None:
    """Set the non-HttpOnly UI style cookie so anonymous visitors and client JS can read it."""
    response.set_cookie(
        UI_STYLE_COOKIE_NAME,
        style_id,
        max_age=UI_STYLE_COOKIE_MAX_AGE,
        path="/",
        secure=secure,
        httponly=False,
        samesite="lax",
    )


def clear_ui_style_cookie(response: Response, *, secure: bool) -> None:
    """Delete the UI style cookie."""
    response.delete_cookie(
        UI_STYLE_COOKIE_NAME,
        path="/",
        secure=secure,
        httponly=False,
        samesite="lax",
    )


def _resolve_override_href(style_id: str) -> str | None:
    if style_id == DEFAULT_UI_STYLE:
        return None
    try:
        return get_web_ui_renderer().style_override_href(style_id)
    except RendererNotConfiguredError:
        return None


def inject_ui_style_into_html(html_text: str, effective_style: str, override_href: str | None) -> str:
    """Set or replace ``data-ui-style`` on the first ``<html>`` tag and inject the override stylesheet before ``</head>`` when needed."""
    if effective_style == DEFAULT_UI_STYLE:
        return html_text
    safe_style = html.escape(effective_style, quote=True)

    def _set_html_attr(match: re.Match[str]) -> str:
        attrs = match.group(1)
        if _DATA_UI_STYLE_ATTR_RE.search(attrs):
            updated_attrs = _DATA_UI_STYLE_ATTR_RE.sub(lambda _m: f'data-ui-style="{safe_style}"', attrs, count=1)
            return f"<html{updated_attrs}>"
        return f'<html{attrs} data-ui-style="{safe_style}">'

    rewritten = _HTML_TAG_RE.sub(_set_html_attr, html_text, count=1)
    if override_href and not _STYLE_LINK_ID_RE.search(rewritten):
        safe_href = html.escape(override_href, quote=True)
        link_tag = f'<link id="claire-ui-style-link" rel="stylesheet" href="{safe_href}"/>'
        rewritten = _HEAD_CLOSE_RE.sub(lambda m: f"{link_tag}{m.group(0)}", rewritten, count=1)
    return rewritten


def _header_value(headers: list[tuple[bytes, bytes]], target: bytes) -> bytes:
    for name, value in headers:
        if name.lower() == target:
            return value
    return b""


class UIStyleMiddleware:
    """Inject ``data-ui-style`` and the active override stylesheet into HTML responses before first paint."""

    def __init__(self, app: ASGIApp, *, db_file: Any) -> None:
        self.app = app
        self.db_file = db_file

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        method = str(scope.get("method") or "GET").upper()
        if method == "HEAD" or scope.get("path") == "/ns":
            await self.app(scope, receive, send)
            return

        request = Request(scope)
        principal = scope.get("state", {}).get(PRINCIPAL_STATE_KEY)
        account_id = principal.account_id if isinstance(principal, Principal) else None
        account_style = principal.ui_style if isinstance(principal, Principal) else None
        cookie_style = request.cookies.get(UI_STYLE_COOKIE_NAME)

        start_message: Message | None = None
        passthrough = False
        body_chunks: list[bytes] = []

        async def send_with_ui_style(message: Message) -> None:
            nonlocal start_message, passthrough
            msg_type = message["type"]
            if msg_type == "http.response.start":
                raw_headers = list(message.get("headers", []))
                status = int(message.get("status", 200))
                content_type = _header_value(raw_headers, b"content-type").lower()
                content_encoding = _header_value(raw_headers, b"content-encoding").strip()
                csp = _header_value(raw_headers, b"content-security-policy").lower()
                should_rewrite = (
                    not (300 <= status < 400)
                    and status not in (204, 304)
                    and content_type.startswith(b"text/html")
                    and not content_encoding
                    and b"sandbox" not in csp
                )
                if not should_rewrite:
                    passthrough = True
                    await send(message)
                    return
                start_message = message
                return

            if msg_type != "http.response.body" or passthrough:
                await send(message)
                return

            chunk = message.get("body", b"")
            if chunk:
                body_chunks.append(chunk)
            if message.get("more_body", False):
                return

            assert start_message is not None
            raw_body = b"".join(body_chunks)
            if not raw_body:
                await send(start_message)
                await send(message)
                return

            effective = resolve_effective_ui_style(
                account_id=account_id,
                account_style=account_style,
                cookie_style=cookie_style,
                server_default=read_server_ui_style(self.db_file),
            )
            if effective == DEFAULT_UI_STYLE:
                await send(start_message)
                await send({"type": "http.response.body", "body": raw_body, "more_body": False})
                return

            try:
                html_text = raw_body.decode("utf-8")
            except UnicodeDecodeError:
                await send(start_message)
                await send({"type": "http.response.body", "body": raw_body, "more_body": False})
                return

            override_href = _resolve_override_href(effective)
            new_html = inject_ui_style_into_html(html_text, effective, override_href)
            new_body = new_html.encode("utf-8")

            if new_body == raw_body:
                await send(start_message)
                await send({"type": "http.response.body", "body": raw_body, "more_body": False})
                return

            headers = [(name, value) for name, value in start_message.get("headers", []) if name.lower() not in (b"content-length", b"etag")]
            headers.append((b"content-length", str(len(new_body)).encode("ascii")))
            await send({**start_message, "headers": headers})
            await send({"type": "http.response.body", "body": new_body, "more_body": False})

        await self.app(scope, receive, send_with_ui_style)
