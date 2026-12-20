"""UI theme cookie helpers and zero-FOUC HTML injection middleware."""

from __future__ import annotations

import html
import re
from typing import Any

from starlette.requests import Request
from starlette.responses import Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from ..accounts.ui_theme_prefs import (
    DEFAULT_UI_THEME,
    UI_THEME_COOKIE_MAX_AGE,
    UI_THEME_COOKIE_NAME,
    read_server_ui_theme,
    resolve_effective_ui_theme,
)
from ..core.ports import RendererNotConfiguredError, get_web_ui_renderer
from .principal import PRINCIPAL_STATE_KEY, Principal

_HTML_TAG_RE = re.compile(r"<html\b([^>]*)>", re.IGNORECASE)
_DATA_UI_THEME_ATTR_RE = re.compile(r"\bdata-ui-theme\s*=", re.IGNORECASE)
_HEAD_CLOSE_RE = re.compile(r"</head\s*>", re.IGNORECASE)
_THEME_LINK_ID_RE = re.compile(r"""\bid\s*=\s*["']claire-ui-theme-link["']""", re.IGNORECASE)

__all__ = [
    "UIThemeMiddleware",
    "clear_ui_theme_cookie",
    "inject_ui_theme_into_html",
    "set_ui_theme_cookie",
]


def set_ui_theme_cookie(response: Response, theme_id: str, *, secure: bool) -> None:
    """Set the non-HttpOnly UI theme cookie so anonymous visitors and client JS can read it."""
    response.set_cookie(
        UI_THEME_COOKIE_NAME,
        theme_id,
        max_age=UI_THEME_COOKIE_MAX_AGE,
        path="/",
        secure=secure,
        httponly=False,
        samesite="lax",
    )


def clear_ui_theme_cookie(response: Response, *, secure: bool) -> None:
    """Delete the UI theme cookie."""
    response.delete_cookie(
        UI_THEME_COOKIE_NAME,
        path="/",
        secure=secure,
        httponly=False,
        samesite="lax",
    )


def _resolve_override_href(theme_id: str) -> str | None:
    if theme_id == DEFAULT_UI_THEME:
        return None
    try:
        return get_web_ui_renderer().theme_override_href(theme_id)
    except RendererNotConfiguredError:
        return None


def inject_ui_theme_into_html(html_text: str, effective_theme: str, override_href: str | None) -> str:
    """Set ``data-ui-theme`` on the first ``<html>`` tag if absent and inject the override stylesheet before ``</head>`` when needed."""
    safe_theme = html.escape(effective_theme, quote=True)

    def _add_html_attr(match: re.Match[str]) -> str:
        attrs = match.group(1)
        if _DATA_UI_THEME_ATTR_RE.search(attrs):
            return match.group(0)
        return f'<html{attrs} data-ui-theme="{safe_theme}">'

    rewritten = _HTML_TAG_RE.sub(_add_html_attr, html_text, count=1)
    if effective_theme != DEFAULT_UI_THEME and override_href and not _THEME_LINK_ID_RE.search(rewritten):
        safe_href = html.escape(override_href, quote=True)
        link_tag = f'<link id="claire-ui-theme-link" rel="stylesheet" href="{safe_href}"/>'
        rewritten = _HEAD_CLOSE_RE.sub(lambda m: f"{link_tag}{m.group(0)}", rewritten, count=1)
    return rewritten


def _header_value(headers: list[tuple[bytes, bytes]], target: bytes) -> bytes:
    for name, value in headers:
        if name.lower() == target:
            return value
    return b""


class UIThemeMiddleware:
    """Inject ``data-ui-theme`` and the active override stylesheet into HTML responses before first paint."""

    def __init__(self, app: ASGIApp, *, db_file: Any) -> None:
        self.app = app
        self.db_file = db_file

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        method = str(scope.get("method") or "GET").upper()
        if method == "HEAD":
            await self.app(scope, receive, send)
            return

        request = Request(scope)
        principal = scope.get("state", {}).get(PRINCIPAL_STATE_KEY)
        account_id = principal.account_id if isinstance(principal, Principal) else None
        account_theme = principal.ui_theme if isinstance(principal, Principal) else None
        cookie_theme = request.cookies.get(UI_THEME_COOKIE_NAME)

        start_message: Message | None = None
        passthrough = False
        body_chunks: list[bytes] = []

        async def send_with_ui_theme(message: Message) -> None:
            nonlocal start_message, passthrough
            msg_type = message["type"]
            if msg_type == "http.response.start":
                raw_headers = list(message.get("headers", []))
                status = int(message.get("status", 200))
                content_type = _header_value(raw_headers, b"content-type").lower()
                content_encoding = _header_value(raw_headers, b"content-encoding").strip()
                should_rewrite = (
                    not (300 <= status < 400)
                    and status not in (204, 304)
                    and content_type.startswith(b"text/html")
                    and not content_encoding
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

            try:
                html_text = raw_body.decode("utf-8")
            except UnicodeDecodeError:
                await send(start_message)
                await send({"type": "http.response.body", "body": raw_body, "more_body": False})
                return

            effective = resolve_effective_ui_theme(
                account_id=account_id,
                account_theme=account_theme,
                cookie_theme=cookie_theme,
                server_default=read_server_ui_theme(self.db_file),
            )
            override_href = _resolve_override_href(effective)
            new_html = inject_ui_theme_into_html(html_text, effective, override_href)
            new_body = new_html.encode("utf-8")

            headers = [(name, value) for name, value in start_message.get("headers", []) if name.lower() not in (b"content-length", b"etag")]
            if new_body == raw_body:
                headers = list(start_message.get("headers", []))
            else:
                headers.append((b"content-length", str(len(new_body)).encode("ascii")))
            await send({**start_message, "headers": headers})
            await send({"type": "http.response.body", "body": new_body, "more_body": False})

        await self.app(scope, receive, send_with_ui_theme)
