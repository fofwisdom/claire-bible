"""Compression of HTTP answers (gzip).

The pages and the JSON answers of the web UI are text: the workspace page and the graph of a knowledge base are each more than one megabyte. Without compression the transfer time of such an answer is larger than its server time. The edge service sends the answer of Claire without a change (``ops/edge/nginx.conf``), thus Claire compresses.

``CompressionMiddleware`` compresses an answer only when all of these are true:

- the request has ``Accept-Encoding`` with ``gzip`` (not ``gzip;q=0``) and is not ``HEAD``;
- the status is 200 and the answer has no ``Content-Encoding`` and no ``Content-Range``;
- the answer gives its ``Content-Length``, from ``MIN_BYTES`` to ``MAX_BYTES``. An answer without a length is a stream (NDJSON progress lines, an event stream): the middleware sends each of its parts at once, without a change;
- the media type is in ``COMPRESSIBLE_TYPES`` (text forms; an image, a font, or a video has its own compression).

The middleware keeps the parts of such an answer until the last part, compresses the body in a worker thread (the event loop continues), and sends one answer with ``Content-Encoding: gzip``. Each answer of a compressible type gets ``Vary: Accept-Encoding``. The ``ETag`` stays as the route made it: the routes compare ``If-None-Match`` with their own tag, character for character, and a changed tag would make each conditional request a full answer.
"""

from __future__ import annotations

import asyncio
import gzip

from starlette.types import ASGIApp, Message, Receive, Scope, Send

MIN_BYTES = 1024
MAX_BYTES = 16 * 1024 * 1024
# Level 4: the workspace page (1.6 MB) takes 15 ms and becomes 26 % of its size on the development computer; level 6 takes two times as long for 1 % less.
GZIP_LEVEL = 4
# A body smaller than this is compressed on the event loop (less than one millisecond).
_THREAD_BYTES = 32 * 1024

COMPRESSIBLE_TYPES = frozenset(
    {
        "text/html",
        "text/css",
        "text/plain",
        "text/javascript",
        "text/xml",
        "text/markdown",
        "text/asciidoc",
        "text/csv",
        "application/javascript",
        "application/json",
        "application/activity+json",
        "application/ld+json",
        "application/jrd+json",
        "application/manifest+json",
        "application/xml",
        "application/atom+xml",
        "application/rss+xml",
        "application/xhtml+xml",
        "image/svg+xml",
    }
)


def accepts_gzip(header_values: list[str]) -> bool:
    """True when the ``Accept-Encoding`` values name ``gzip`` with a quality that is not 0. ``*`` does not count: the middleware sends gzip only to a client that names it."""
    for value in header_values:
        for part in value.split(","):
            token, _, params = part.strip().partition(";")
            if token.strip().lower() != "gzip":
                continue
            quality = 1.0
            for param in params.split(";"):
                name, _, raw = param.strip().partition("=")
                if name.strip().lower() == "q":
                    try:
                        quality = float(raw.strip())
                    except ValueError:
                        quality = 0.0
            if quality > 0:
                return True
    return False


def _header(headers: list[tuple[bytes, bytes]], name: bytes) -> bytes | None:
    for key, value in headers:
        if key.lower() == name:
            return value
    return None


def _with_vary(headers: list[tuple[bytes, bytes]]) -> list[tuple[bytes, bytes]]:
    """The headers with ``Accept-Encoding`` in ``Vary``."""
    out: list[tuple[bytes, bytes]] = []
    seen = False
    for key, value in headers:
        if key.lower() == b"vary":
            seen = True
            names = [n.strip().lower() for n in value.decode("latin-1").split(",")]
            if "accept-encoding" not in names and "*" not in names:
                value = value + b", Accept-Encoding"
        out.append((key, value))
    if not seen:
        out.append((b"vary", b"Accept-Encoding"))
    return out


class CompressionMiddleware:
    """Compress the text answers of the wrapped app with gzip (the rules are in the module text)."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or str(scope.get("method", "")).upper() == "HEAD":
            await self.app(scope, receive, send)
            return
        accept = [value.decode("latin-1") for key, value in scope.get("headers") or () if key == b"accept-encoding"]
        client_takes_gzip = accepts_gzip(accept)
        # The start message of an answer that the middleware compresses. None: each message goes to the client at once.
        held: Message | None = None
        parts: list[bytes] = []

        async def send_compressed(message: Message) -> None:
            nonlocal held
            if message["type"] == "http.response.start":
                headers: list[tuple[bytes, bytes]] = list(message.get("headers") or ())
                media_type = (_header(headers, b"content-type") or b"").split(b";", 1)[0].strip().lower().decode("latin-1")
                if media_type not in COMPRESSIBLE_TYPES:
                    await send(message)
                    return
                message = {**message, "headers": _with_vary(headers)}
                try:
                    length = int(_header(headers, b"content-length") or b"")
                except ValueError:
                    length = -1
                if client_takes_gzip and int(message["status"]) == 200 and MIN_BYTES <= length <= MAX_BYTES and _header(headers, b"content-encoding") is None and _header(headers, b"content-range") is None:
                    held = message
                    return
                await send(message)
                return
            if held is None:
                await send(message)
                return
            if message["type"] != "http.response.body":
                # Not a body part (for example a file that the server sends by its path): the answer goes out without a change.
                start, held = held, None
                await send(start)
                for part in parts:
                    await send({"type": "http.response.body", "body": part, "more_body": True})
                parts.clear()
                await send(message)
                return
            parts.append(message.get("body", b""))
            if message.get("more_body", False):
                return
            body = b"".join(parts)
            parts.clear()
            start, held = held, None
            if len(body) >= _THREAD_BYTES:
                packed = await asyncio.to_thread(gzip.compress, body, GZIP_LEVEL, mtime=0)
            else:
                packed = gzip.compress(body, GZIP_LEVEL, mtime=0)
            if len(packed) >= len(body):
                await send(start)
                await send({"type": "http.response.body", "body": body, "more_body": False})
                return
            headers = [(key, value) for key, value in start["headers"] if key.lower() != b"content-length"]
            headers.append((b"content-encoding", b"gzip"))
            headers.append((b"content-length", str(len(packed)).encode("ascii")))
            await send({**start, "headers": headers})
            await send({"type": "http.response.body", "body": packed, "more_body": False})

        await self.app(scope, receive, send_compressed)
