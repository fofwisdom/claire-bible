"""Guarded loopback HTTP/HTTPS proxy for ``yt-dlp`` requests (SSRF isolation).

``yt-dlp`` performs its own DNS resolution and redirect following outside ``httpx``.
``ytdlp_guarded_proxy`` starts a temporary proxy bound only to ``127.0.0.1`` with a per-invocation secret, validates every HTTP and HTTPS ``CONNECT`` target against the private network policy, pins each connection to a checked IP address, and closes all sockets and worker threads on exit.
"""

from __future__ import annotations

import base64
import contextlib
import hmac
import ipaddress
import logging
import re
import secrets
import selectors
import socket
import ssl
import threading
import time
import urllib.parse
import urllib.request
from collections.abc import Generator
from typing import Any

from ...core.config import get_settings
from . import http as http_mod
from .base import fetch_settings

logger = logging.getLogger(__name__)

PROXY_BIND_HOST = "127.0.0.1"
PROXY_USERNAME = "claire"
MAX_CONCURRENT_CONNECTIONS = 32
MAX_HEADER_BYTES = 64 * 1024
MAX_HEADER_COUNT = 200
MAX_REQUEST_BODY_BYTES = 16 * 1024 * 1024
CLIENT_HEADER_TIMEOUT_SEC = 15.0
UPSTREAM_CONNECT_TIMEOUT_SEC = 15.0
UPSTREAM_IO_TIMEOUT_SEC = 60.0
ACCEPT_POLL_TIMEOUT_SEC = 0.2
TUNNEL_POLL_TIMEOUT_SEC = 0.2
SHUTDOWN_JOIN_TIMEOUT_SEC = 3.0
HTTP_STREAM_CHUNK_BYTES = 64 * 1024
TUNNEL_BUFFER_BYTES = 64 * 1024

_TOKEN_RE = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")
_METHOD_RE = re.compile(r"^[A-Z]+$")
_VALID_VERSIONS = frozenset({"HTTP/1.0", "HTTP/1.1"})
_HOP_BY_HOP_REQUEST_HEADERS = frozenset(
    {
        "connection",
        "expect",
        "host",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "proxy-connection",
        "te",
        "trailer",
        "transfer-encoding",
        "upgrade",
    }
)
_HOP_BY_HOP_RESPONSE_HEADERS = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "proxy-connection",
        "te",
        "trailer",
        "upgrade",
    }
)
_REQUEST_HEAD_SEPARATOR = b"\r\n\r\n"


class _ProxyProtocolError(Exception):
    """Raised when a proxy client sends a malformed request."""

    def __init__(self, status: int, reason: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.reason = reason
        self.message = message


class _PolicyBlockedError(Exception):
    """Raised when the SSRF policy refuses the target host or IP."""


class _UpstreamResolutionError(Exception):
    """Raised when DNS resolution fails or returns no addresses."""


def _is_valid_header_value(value: str) -> bool:
    for char in value:
        code = ord(char)
        if code == 0x7F or (code < 0x20 and char != "\t"):
            return False
    return True


def _is_clean_host(host: str) -> bool:
    if not host or "%" in host:
        return False
    for char in host:
        code = ord(char)
        if code <= 0x20 or code == 0x7F or char in "/\\?#@[]":
            return False
    return True


def _private_network_policy(settings: Any) -> tuple[bool, list[str]]:
    from .video import _private_network_policy as video_policy

    return video_policy(settings)


def _send_error(
    sock: socket.socket,
    status: int,
    reason: str,
    message: str,
    *,
    extra_headers: list[tuple[str, str]] | None = None,
) -> None:
    body = f"{message}\n".encode("utf-8")
    lines = [f"HTTP/1.1 {status} {reason}"]
    for name, value in extra_headers or ():
        lines.append(f"{name}: {value}")
    lines.append("Content-Type: text/plain; charset=utf-8")
    lines.append(f"Content-Length: {len(body)}")
    lines.append("Connection: close")
    payload = ("\r\n".join(lines) + "\r\n\r\n").encode("ascii") + body
    try:
        sock.sendall(payload)
    except OSError:
        pass


def _read_head(sock: socket.socket, *, max_bytes: int = MAX_HEADER_BYTES) -> tuple[bytes, bytes]:
    buf = bytearray()
    while True:
        sep = buf.find(_REQUEST_HEAD_SEPARATOR)
        if sep != -1:
            if sep > max_bytes:
                raise _ProxyProtocolError(431, "Request Header Fields Too Large", "Header block exceeds limit")
            return bytes(buf[:sep]), bytes(buf[sep + 4 :])
        if len(buf) > max_bytes:
            raise _ProxyProtocolError(431, "Request Header Fields Too Large", "Header block exceeds limit")
        chunk = sock.recv(4096)
        if not chunk:
            if not buf:
                raise EOFError("Connection closed before headers")
            raise _ProxyProtocolError(400, "Bad Request", "Incomplete HTTP header block")
        buf.extend(chunk)


def _parse_headers(raw_lines: list[bytes]) -> list[tuple[str, str]]:
    if len(raw_lines) > MAX_HEADER_COUNT:
        raise _ProxyProtocolError(431, "Request Header Fields Too Large", "Too many headers")
    headers: list[tuple[str, str]] = []
    for raw_line in raw_lines:
        if b"\r" in raw_line or b"\n" in raw_line or b"\x00" in raw_line:
            raise _ProxyProtocolError(400, "Bad Request", "Invalid control byte in header line")
        line = raw_line.decode("latin-1")
        if ":" not in line:
            raise _ProxyProtocolError(400, "Bad Request", "Malformed header line")
        name, value = line.split(":", 1)
        if not name or not _TOKEN_RE.match(name):
            raise _ProxyProtocolError(400, "Bad Request", "Invalid header name")
        stripped_value = value.strip(" \t")
        if not _is_valid_header_value(stripped_value):
            raise _ProxyProtocolError(400, "Bad Request", "Invalid header value")
        headers.append((name, stripped_value))
    return headers


def _parse_request_head(head_bytes: bytes) -> tuple[str, str, str, list[tuple[str, str]]]:
    lines = head_bytes.split(b"\r\n")
    if not lines or not lines[0]:
        raise _ProxyProtocolError(400, "Bad Request", "Empty request line")
    raw_start = lines[0]
    if b"\r" in raw_start or b"\n" in raw_start or b"\x00" in raw_start:
        raise _ProxyProtocolError(400, "Bad Request", "Invalid control byte in request line")
    parts = raw_start.decode("latin-1").split(" ")
    if len(parts) != 3:
        raise _ProxyProtocolError(400, "Bad Request", "Malformed request line")
    method, target, version = parts
    if not _METHOD_RE.match(method):
        raise _ProxyProtocolError(400, "Bad Request", "Invalid HTTP method")
    if version not in _VALID_VERSIONS:
        raise _ProxyProtocolError(505, "HTTP Version Not Supported", "Only HTTP/1.0 and HTTP/1.1 are supported")
    if not target or any(ord(c) <= 0x20 or ord(c) == 0x7F for c in target):
        raise _ProxyProtocolError(400, "Bad Request", "Invalid request target")
    headers = _parse_headers(lines[1:])
    return method, target, version, headers


def _is_authorized(headers: list[tuple[str, str]], expected_b64_token: bytes) -> bool:
    auth_values = [value for name, value in headers if name.lower() == "proxy-authorization"]
    if len(auth_values) != 1:
        return False
    parts = auth_values[0].strip().split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "basic":
        return False
    try:
        provided_token = parts[1].strip().encode("ascii")
    except UnicodeEncodeError:
        return False
    return hmac.compare_digest(provided_token, expected_b64_token)


def _connection_header_tokens(headers: list[tuple[str, str]]) -> set[str]:
    tokens: set[str] = set()
    for name, value in headers:
        if name.lower() == "connection":
            for item in value.split(","):
                token = item.strip().lower()
                if token:
                    tokens.add(token)
    return tokens


def _parse_port(port_str: str) -> int:
    if not port_str or not port_str.isascii() or not port_str.isdigit():
        raise _ProxyProtocolError(400, "Bad Request", "Invalid port")
    port = int(port_str)
    if not 1 <= port <= 65535:
        raise _ProxyProtocolError(400, "Bad Request", "Port out of range")
    return port


def _parse_connect_target(target: str) -> tuple[str, int]:
    if target.startswith("["):
        end = target.find("]")
        if end == -1 or end + 1 >= len(target) or target[end + 1] != ":":
            raise _ProxyProtocolError(400, "Bad Request", "Malformed IPv6 CONNECT target")
        host = target[1:end]
        if "%" in host:
            raise _ProxyProtocolError(403, "Forbidden", "Scoped IPv6 addresses are not allowed")
        try:
            ipaddress.IPv6Address(host)
        except ValueError as exc:
            raise _ProxyProtocolError(400, "Bad Request", "Invalid IPv6 CONNECT host") from exc
        port = _parse_port(target[end + 2 :])
        return host, port

    if target.count(":") != 1:
        raise _ProxyProtocolError(400, "Bad Request", "CONNECT target must be host:port")
    host, port_str = target.split(":", 1)
    if not _is_clean_host(host):
        raise _ProxyProtocolError(400, "Bad Request", "Invalid CONNECT host")
    port = _parse_port(port_str)
    return host, port


def _parse_http_target(target: str) -> tuple[str, str, int, str]:
    parsed = urllib.parse.urlsplit(target)
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https"):
        raise _PolicyBlockedError(f"scheme {scheme!r} is not allowed")
    if not parsed.netloc:
        raise _ProxyProtocolError(400, "Bad Request", "Missing URL authority")
    host = parsed.hostname
    if not host:
        raise _ProxyProtocolError(400, "Bad Request", "Missing URL host")
    if "%" in host:
        raise _ProxyProtocolError(403, "Forbidden", "Scoped IPv6 addresses are not allowed")
    if not _is_clean_host(host):
        # Allow literal IPv6 returned by urlsplit without brackets.
        try:
            ipaddress.IPv6Address(host)
        except ValueError as exc:
            raise _ProxyProtocolError(400, "Bad Request", "Invalid URL host") from exc
    try:
        parsed_port = parsed.port
    except ValueError as exc:
        raise _ProxyProtocolError(400, "Bad Request", "Invalid URL port") from exc
    default_port = 443 if scheme == "https" else 80
    port = default_port if parsed_port is None else parsed_port
    if not 1 <= port <= 65535:
        raise _ProxyProtocolError(400, "Bad Request", "URL port out of range")
    path = parsed.path or "/"
    if not path.startswith("/"):
        path = "/" + path
    origin_target = f"{path}?{parsed.query}" if parsed.query else path
    if any(ord(c) <= 0x20 or ord(c) == 0x7F for c in origin_target):
        raise _ProxyProtocolError(400, "Bad Request", "Invalid URL path or query")
    return scheme, host, port, origin_target


def _format_host_header(scheme: str, host: str, port: int) -> str:
    try:
        is_ipv6 = isinstance(ipaddress.ip_address(host), ipaddress.IPv6Address)
    except ValueError:
        is_ipv6 = False
    rendered_host = f"[{host}]" if is_ipv6 else host
    default_port = 443 if scheme == "https" else 80
    return rendered_host if port == default_port else f"{rendered_host}:{port}"


def _resolve_and_validate_host(host: str, settings: Any) -> list[str]:
    """Resolve ``host`` once and check every address with the private network policy."""
    allow_private, allowlist = _private_network_policy(settings)
    try:
        ipaddress.ip_address(host)
        addresses = [host]
    except ValueError:
        try:
            addresses = http_mod.system_resolver(host)
        except (OSError, UnicodeError) as exc:
            raise _UpstreamResolutionError(f"Failed to resolve host {host}: {exc}") from exc
    if not addresses:
        raise _UpstreamResolutionError(f"No IP address resolved for {host}")
    for ip_str in addresses:
        is_safe, reason = http_mod.check_ip_safety(
            ip_str,
            allow_private=allow_private,
            allowlist=allowlist,
            hostname=host,
        )
        if not is_safe:
            raise _PolicyBlockedError(reason or "target address blocked by SSRF policy")
    return addresses


def _connect_pinned_ip(pinned_ip: str, port: int, timeout: float) -> socket.socket:
    """Open a TCP socket directly to a validated IP literal without DNS lookup."""
    addr = ipaddress.ip_address(pinned_ip)
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    family = socket.AF_INET6 if isinstance(addr, ipaddress.IPv6Address) else socket.AF_INET
    sock = socket.socket(family, socket.SOCK_STREAM)
    try:
        sock.settimeout(timeout)
        sock.connect((str(addr), port))
        return sock
    except BaseException:
        sock.close()
        raise


def _connect_validated(addresses: list[str], port: int, timeout: float) -> socket.socket:
    last_error: Exception | None = None
    for ip_str in addresses:
        try:
            return _connect_pinned_ip(ip_str, port, timeout)
        except OSError as exc:
            last_error = exc
    if last_error is not None:
        raise last_error
    raise OSError("No validated IP address available")


def _read_exact(sock: socket.socket, leftover: bytes, length: int) -> bytes:
    if length == 0:
        return b""
    buf = bytearray(leftover[:length])
    while len(buf) < length:
        chunk = sock.recv(min(HTTP_STREAM_CHUNK_BYTES, length - len(buf)))
        if not chunk:
            raise _ProxyProtocolError(400, "Bad Request", "Truncated request body")
        buf.extend(chunk)
    return bytes(buf)


def _read_chunked_body(sock: socket.socket, leftover: bytes) -> bytes:
    raw = bytearray(leftover)
    decoded = bytearray()

    def _ensure_bytes(min_len: int) -> None:
        while len(raw) < min_len:
            chunk = sock.recv(HTTP_STREAM_CHUNK_BYTES)
            if not chunk:
                raise _ProxyProtocolError(400, "Bad Request", "Truncated chunked request body")
            raw.extend(chunk)

    def _read_line() -> bytes:
        while True:
            idx = raw.find(b"\r\n")
            if idx != -1:
                line = bytes(raw[:idx])
                del raw[: idx + 2]
                return line
            if len(raw) > MAX_HEADER_BYTES:
                raise _ProxyProtocolError(400, "Bad Request", "Chunk header exceeds limit")
            chunk = sock.recv(4096)
            if not chunk:
                raise _ProxyProtocolError(400, "Bad Request", "Truncated chunk line")
            raw.extend(chunk)

    while True:
        size_line = _read_line().split(b";", 1)[0].strip()
        if not size_line or not all(chr(b) in "0123456789abcdefABCDEF" for b in size_line):
            raise _ProxyProtocolError(400, "Bad Request", "Invalid chunk size")
        size = int(size_line, 16)
        if size == 0:
            # Consume optional trailing headers until empty line.
            while _read_line():
                pass
            return bytes(decoded)
        if len(decoded) + size > MAX_REQUEST_BODY_BYTES:
            raise _ProxyProtocolError(413, "Content Too Large", "Request body exceeds limit")
        _ensure_bytes(size + 2)
        decoded.extend(raw[:size])
        if raw[size : size + 2] != b"\r\n":
            raise _ProxyProtocolError(400, "Bad Request", "Missing CRLF after chunk")
        del raw[: size + 2]


def _read_request_body(
    sock: socket.socket,
    headers: list[tuple[str, str]],
    leftover: bytes,
) -> bytes:
    te_values = [value for name, value in headers if name.lower() == "transfer-encoding"]
    cl_values = [value for name, value in headers if name.lower() == "content-length"]
    if te_values and cl_values:
        raise _ProxyProtocolError(400, "Bad Request", "Conflicting Transfer-Encoding and Content-Length headers")
    if te_values:
        if len(te_values) != 1 or te_values[0].strip().lower() != "chunked":
            raise _ProxyProtocolError(501, "Not Implemented", "Unsupported Transfer-Encoding")
        return _read_chunked_body(sock, leftover)
    if cl_values:
        parsed_lengths: set[int] = set()
        for raw_cl in cl_values:
            val = raw_cl.strip()
            if not val or not val.isascii() or not val.isdigit():
                raise _ProxyProtocolError(400, "Bad Request", "Invalid Content-Length")
            parsed_lengths.add(int(val))
        if len(parsed_lengths) != 1:
            raise _ProxyProtocolError(400, "Bad Request", "Conflicting Content-Length headers")
        length = next(iter(parsed_lengths))
        if length > MAX_REQUEST_BODY_BYTES:
            raise _ProxyProtocolError(413, "Content Too Large", "Request body exceeds limit")
        return _read_exact(sock, leftover, length)
    return b""


def _sanitize_response_head(head_bytes: bytes) -> bytes:
    lines = head_bytes.split(b"\r\n")
    if not lines or not lines[0]:
        raise _ProxyProtocolError(502, "Bad Gateway", "Empty upstream response")
    status_line_bytes = lines[0]
    if b"\r" in status_line_bytes or b"\n" in status_line_bytes or b"\x00" in status_line_bytes:
        raise _ProxyProtocolError(502, "Bad Gateway", "Invalid upstream status line")
    status_line = status_line_bytes.decode("latin-1")
    if not status_line.startswith(("HTTP/1.0 ", "HTTP/1.1 ")):
        raise _ProxyProtocolError(502, "Bad Gateway", "Unsupported upstream HTTP version")
    headers = _parse_headers(lines[1:])
    dynamic_hop = _connection_header_tokens(headers)
    out = [status_line]
    for name, value in headers:
        lower = name.lower()
        if lower in _HOP_BY_HOP_RESPONSE_HEADERS or (
            lower in dynamic_hop and lower not in ("content-length", "transfer-encoding")
        ):
            continue
        out.append(f"{name}: {value}")
    out.append("Connection: close")
    return ("\r\n".join(out) + "\r\n\r\n").encode("latin-1")


class _GuardedProxyServer:
    """Bounded loopback HTTP/CONNECT proxy that closes all sockets on shutdown."""

    def __init__(self, settings: Any, *, max_connections: int = MAX_CONCURRENT_CONNECTIONS) -> None:
        self._settings = settings
        self._secret = secrets.token_urlsafe(24)
        self._expected_b64_token = base64.b64encode(
            f"{PROXY_USERNAME}:{self._secret}".encode("utf-8")
        )
        self._stop_event = threading.Event()
        self._lock = threading.Lock()
        self._active_sockets: set[socket.socket] = set()
        self._worker_threads: set[threading.Thread] = set()
        self._conn_sem = threading.BoundedSemaphore(max_connections)

        self._listen_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            self._listen_sock.bind((PROXY_BIND_HOST, 0))
            self._listen_sock.listen(64)
            self._listen_sock.settimeout(ACCEPT_POLL_TIMEOUT_SEC)
            self.port = int(self._listen_sock.getsockname()[1])
        except BaseException:
            self._listen_sock.close()
            raise

        self._accept_thread = threading.Thread(
            target=self._accept_loop,
            name="claire-ytdlp-proxy-accept",
            daemon=True,
        )

    @property
    def proxy_url(self) -> str:
        return f"http://{PROXY_USERNAME}:{self._secret}@{PROXY_BIND_HOST}:{self.port}"

    def start(self) -> None:
        self._accept_thread.start()

    def _track_socket(self, sock: socket.socket) -> None:
        with self._lock:
            self._active_sockets.add(sock)

    def _untrack_and_close(self, sock: socket.socket) -> None:
        with self._lock:
            self._active_sockets.discard(sock)
        try:
            sock.close()
        except OSError:
            pass

    def _accept_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                client_sock, _ = self._listen_sock.accept()
            except TimeoutError:
                continue
            except OSError:
                break

            if self._stop_event.is_set():
                try:
                    client_sock.close()
                except OSError:
                    pass
                break

            if not self._conn_sem.acquire(blocking=False):
                client_sock.settimeout(1.0)
                _send_error(client_sock, 503, "Service Unavailable", "Proxy connection limit reached")
                try:
                    client_sock.shutdown(socket.SHUT_WR)
                    client_sock.settimeout(0.1)
                    client_sock.recv(4096)
                except OSError:
                    pass
                try:
                    client_sock.close()
                except OSError:
                    pass
                continue

            self._track_socket(client_sock)
            worker = threading.Thread(
                target=self._handle_client,
                args=(client_sock,),
                name="claire-ytdlp-proxy-worker",
                daemon=True,
            )
            with self._lock:
                self._worker_threads.add(worker)
            worker.start()

    def _handle_client(self, client_sock: socket.socket) -> None:
        current = threading.current_thread()
        try:
            client_sock.settimeout(CLIENT_HEADER_TIMEOUT_SEC)
            try:
                head_bytes, leftover = _read_head(client_sock)
                method, target, _version, headers = _parse_request_head(head_bytes)
            except EOFError:
                return
            except _ProxyProtocolError as exc:
                _send_error(client_sock, exc.status, exc.reason, exc.message)
                return

            if not _is_authorized(headers, self._expected_b64_token):
                _send_error(
                    client_sock,
                    407,
                    "Proxy Authentication Required",
                    "Missing or invalid proxy credentials",
                    extra_headers=[("Proxy-Authenticate", 'Basic realm="claire-ytdlp"')],
                )
                return

            if method == "CONNECT":
                self._handle_connect(client_sock, target, leftover)
            else:
                self._handle_http(client_sock, method, target, headers, leftover)
        except OSError:
            pass
        finally:
            self._untrack_and_close(client_sock)
            with self._lock:
                self._worker_threads.discard(current)
            self._conn_sem.release()

    def _handle_connect(self, client_sock: socket.socket, target: str, leftover: bytes) -> None:
        try:
            host, port = _parse_connect_target(target)
            addresses = _resolve_and_validate_host(host, self._settings)
        except _ProxyProtocolError as exc:
            _send_error(client_sock, exc.status, exc.reason, exc.message)
            return
        except _PolicyBlockedError as exc:
            logger.warning("yt-dlp proxy blocked CONNECT target %s: %s", target, exc)
            _send_error(client_sock, 403, "Forbidden", "Target blocked by SSRF policy")
            return
        except _UpstreamResolutionError:
            _send_error(client_sock, 502, "Bad Gateway", "Upstream host resolution failed")
            return

        if self._stop_event.is_set():
            return

        try:
            upstream_sock = _connect_validated(addresses, port, UPSTREAM_CONNECT_TIMEOUT_SEC)
        except OSError:
            _send_error(client_sock, 502, "Bad Gateway", "Upstream connection failed")
            return

        self._track_socket(upstream_sock)
        try:
            upstream_sock.settimeout(UPSTREAM_IO_TIMEOUT_SEC)
            client_sock.settimeout(UPSTREAM_IO_TIMEOUT_SEC)
            client_sock.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            if leftover:
                upstream_sock.sendall(leftover)
            self._tunnel(client_sock, upstream_sock)
        except OSError:
            pass
        finally:
            self._untrack_and_close(upstream_sock)

    def _tunnel(self, client_sock: socket.socket, upstream_sock: socket.socket) -> None:
        selector = selectors.DefaultSelector()
        try:
            selector.register(client_sock, selectors.EVENT_READ, upstream_sock)
            selector.register(upstream_sock, selectors.EVENT_READ, client_sock)
            last_activity = time.monotonic()

            while not self._stop_event.is_set() and selector.get_map():
                events = selector.select(timeout=TUNNEL_POLL_TIMEOUT_SEC)
                if not events:
                    if time.monotonic() - last_activity >= UPSTREAM_IO_TIMEOUT_SEC:
                        break
                    continue
                for key, _ in events:
                    src = key.fileobj
                    dst = key.data
                    assert isinstance(src, socket.socket) and isinstance(dst, socket.socket)
                    try:
                        data = src.recv(TUNNEL_BUFFER_BYTES)
                    except TimeoutError:
                        return
                    except OSError:
                        return
                    if not data:
                        selector.unregister(src)
                        try:
                            dst.shutdown(socket.SHUT_WR)
                        except OSError:
                            return
                        continue
                    try:
                        dst.sendall(data)
                    except OSError:
                        return
                    last_activity = time.monotonic()
        finally:
            selector.close()

    def _handle_http(
        self,
        client_sock: socket.socket,
        method: str,
        target: str,
        headers: list[tuple[str, str]],
        leftover: bytes,
    ) -> None:
        try:
            scheme, host, port, origin_target = _parse_http_target(target)
            addresses = _resolve_and_validate_host(host, self._settings)
            body = _read_request_body(client_sock, headers, leftover)
        except _ProxyProtocolError as exc:
            _send_error(client_sock, exc.status, exc.reason, exc.message)
            return
        except _PolicyBlockedError as exc:
            logger.warning("yt-dlp proxy blocked HTTP target %s: %s", target, exc)
            _send_error(client_sock, 403, "Forbidden", "Target blocked by SSRF policy")
            return
        except _UpstreamResolutionError:
            _send_error(client_sock, 502, "Bad Gateway", "Upstream host resolution failed")
            return

        if self._stop_event.is_set():
            return

        try:
            raw_upstream = _connect_validated(addresses, port, UPSTREAM_CONNECT_TIMEOUT_SEC)
        except OSError:
            _send_error(client_sock, 502, "Bad Gateway", "Upstream connection failed")
            return

        upstream_sock: socket.socket = raw_upstream
        self._track_socket(upstream_sock)
        try:
            if scheme == "https":
                ssl_ctx = ssl.create_default_context()
                tls_sock = ssl_ctx.wrap_socket(raw_upstream, server_hostname=host)
                with self._lock:
                    self._active_sockets.discard(raw_upstream)
                    self._active_sockets.add(tls_sock)
                upstream_sock = tls_sock

            upstream_sock.settimeout(UPSTREAM_IO_TIMEOUT_SEC)
            client_sock.settimeout(UPSTREAM_IO_TIMEOUT_SEC)

            dynamic_hop = _connection_header_tokens(headers)
            out_lines = [
                f"{method} {origin_target} HTTP/1.1",
                f"Host: {_format_host_header(scheme, host, port)}",
            ]
            for name, value in headers:
                lower = name.lower()
                if lower in _HOP_BY_HOP_REQUEST_HEADERS or lower in dynamic_hop or lower == "content-length":
                    continue
                out_lines.append(f"{name}: {value}")
            if body or method in ("POST", "PUT", "PATCH"):
                out_lines.append(f"Content-Length: {len(body)}")
            out_lines.append("Connection: close")
            request_head = ("\r\n".join(out_lines) + "\r\n\r\n").encode("latin-1")
            try:
                upstream_sock.sendall(request_head)
                if body:
                    upstream_sock.sendall(body)
                resp_head, resp_leftover = _read_head(upstream_sock)
                sanitized_head = _sanitize_response_head(resp_head)
            except (EOFError, _ProxyProtocolError, OSError):
                _send_error(client_sock, 502, "Bad Gateway", "Invalid or incomplete upstream response")
                return
            client_sock.sendall(sanitized_head)
            if resp_leftover:
                client_sock.sendall(resp_leftover)
            while not self._stop_event.is_set():
                chunk = upstream_sock.recv(HTTP_STREAM_CHUNK_BYTES)
                if not chunk:
                    break
                client_sock.sendall(chunk)
        except OSError:
            pass
        finally:
            self._untrack_and_close(upstream_sock)

    def close(self) -> None:
        self._stop_event.set()
        try:
            self._listen_sock.close()
        except OSError:
            pass
        with self._lock:
            sockets = list(self._active_sockets)
        for sock in sockets:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass

        deadline = time.monotonic() + SHUTDOWN_JOIN_TIMEOUT_SEC
        if self._accept_thread.is_alive():
            self._accept_thread.join(timeout=max(0.0, deadline - time.monotonic()))
        with self._lock:
            workers = list(self._worker_threads)
        for worker in workers:
            if worker.is_alive():
                worker.join(timeout=max(0.0, deadline - time.monotonic()))


class _StrictUrllibProxyHandler(urllib.request.BaseHandler):
    """``urllib`` proxy handler that never consults ``NO_PROXY`` or system bypass rules."""

    handler_order = 100

    def __init__(self, proxy_url: str) -> None:
        parsed = urllib.parse.urlsplit(proxy_url)
        self._proxy_type = parsed.scheme.lower()
        self._hostport = f"{parsed.hostname}:{parsed.port}"
        user = urllib.parse.unquote(parsed.username or "")
        password = urllib.parse.unquote(parsed.password or "")
        self._auth_header = "Basic " + base64.b64encode(f"{user}:{password}".encode("utf-8")).decode("ascii")

    def http_open(self, req: Any) -> Any:
        return self._apply(req)

    def https_open(self, req: Any) -> Any:
        return self._apply(req)

    def _apply(self, req: Any) -> Any:
        orig_type = req.type
        req.add_header("Proxy-authorization", self._auth_header)
        req.set_proxy(self._hostport, self._proxy_type)
        if orig_type == self._proxy_type or orig_type == "https":
            return None
        return self.parent.open(req, timeout=req.timeout)


def harden_ytdlp_proxy(ydl: Any, proxy_url: str) -> None:
    """Prevent ``yt-dlp`` networking backends from bypassing ``proxy_url`` via ``NO_PROXY``.

    Safe to call with fake ``YoutubeDL`` instances in tests (no-op when ``_request_director`` is absent).
    """
    director = getattr(ydl, "_request_director", None)
    handlers = getattr(director, "handlers", None)
    if not isinstance(handlers, dict):
        return

    curl_rh = handlers.get("CurlCFFI")
    if curl_rh is not None:
        curl_rh.proxies = {"all": proxy_url, "no": ""}
        orig_curl_get_proxies = curl_rh._get_proxies

        def _strict_curl_get_proxies(request: Any, _orig: Any = orig_curl_get_proxies) -> dict[str, Any]:
            proxies = dict(_orig(request) or {})
            proxies.setdefault("all", proxy_url)
            proxies["no"] = ""
            return proxies

        curl_rh._get_proxies = _strict_curl_get_proxies

    requests_rh = handlers.get("Requests")
    if requests_rh is not None:
        # Keep RequestsRH isolated from CurlCFFIRH's dict because select_proxy honors NO_PROXY when 'no' is present.
        requests_rh.proxies = {"all": proxy_url}
        orig_req_get_proxies = requests_rh._get_proxies

        def _strict_req_get_proxies(request: Any, _orig: Any = orig_req_get_proxies) -> dict[str, Any]:
            proxies = dict(_orig(request) or {})
            proxies.pop("no", None)
            proxies.setdefault("all", proxy_url)
            return proxies

        requests_rh._get_proxies = _strict_req_get_proxies

    urllib_rh = handlers.get("Urllib")
    if urllib_rh is not None:
        orig_create = urllib_rh._create_instance

        def _strict_create_instance(*args: Any, _orig: Any = orig_create, **kwargs: Any) -> Any:
            orig_opener = _orig(*args, **kwargs)
            opener = urllib.request.OpenerDirector()
            strict_handler = _StrictUrllibProxyHandler(proxy_url)
            for handler in orig_opener.handlers:
                handler_name = type(handler).__name__
                if handler_name == "FTPHandler":
                    continue
                if handler_name == "ProxyHandler":
                    opener.add_handler(strict_handler)
                else:
                    opener.add_handler(handler)
            opener.addheaders = []
            return opener

        urllib_rh._create_instance = _strict_create_instance


@contextlib.contextmanager
def ytdlp_guarded_proxy(settings: Any) -> Generator[str]:
    """Run a loopback SSRF-guarding HTTP/CONNECT proxy for ``yt-dlp``.

    Returns ``http://claire:<ephemeral_secret>@127.0.0.1:<port>``.
    All HTTP and HTTPS ``CONNECT`` targets are resolved once, validated with ``http.check_ip_safety`` using the private network policy of ``settings``, and connected directly to the validated IP address.
    """
    resolved_settings = fetch_settings(settings, get_settings)
    server = _GuardedProxyServer(resolved_settings)
    server.start()
    try:
        yield server.proxy_url
    finally:
        server.close()
