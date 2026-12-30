"""안전한 HTTP 클라이언트 (SSRF 방지, 온프레미스 사설망 정책 제어, 크기 제한, 타임아웃).

The shared outbound HTTP path of Claire (docs/implementation/INGESTION.md, "Outbound HTTP guard"):

- ``PinnedTransport`` resolves the host one time, checks each address with the private network policy, and connects only to a checked address (no second DNS lookup, so no DNS rebinding). TLS keeps the host name for SNI and certificate checks, and the Host header stays.
- ``read_limited`` reads a body as a stream and stops at a limit that counts decoded bytes. It decodes ``gzip`` and ``deflate`` in steps of ``DECODE_STEP_BYTES``, so a compressed bomb cannot expand in one step.
- ``outbound_deadline`` sets a total deadline for a request with its redirects and its body. Each read, write, and connect of ``PinnedTransport`` uses the time that remains.
- ``guarded_client`` and ``SafeHttpClient`` use all three. ``run_outbound`` runs a blocking outbound fetch of the API in its own bounded thread pool, so that slow servers cannot fill the default executor.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import functools
import ipaddress
import os
import socket
import threading
import time
import urllib.parse
import zlib
from collections.abc import Callable, Generator, Iterable, Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from typing import Any, TypeVar

import httpcore
import httpx

from ...core.config import get_settings
from .base import FetchError, fetch_settings
from .http_policy import BROWSER_USER_AGENT

# 어떤 환경에서도 절대 허용되지 않는 보안 위험 대역 (클라우드 메타데이터, 링크 로컬, 멀티캐스트, 브로드캐스트)
STRICTLY_PROHIBITED_NETWORKS = (
    ipaddress.ip_network("169.254.0.0/16"),      # AWS/GCP/Azure/OpenStack IMDS (169.254.169.254)
    ipaddress.ip_network("224.0.0.0/4"),        # IPv4 Multicast
    ipaddress.ip_network("0.0.0.0/8"),          # This host on this network
    ipaddress.ip_network("255.255.255.255/32"),  # Broadcast
    ipaddress.ip_network("192.0.0.0/24"),       # IETF Protocol Assignments
    ipaddress.ip_network("198.18.0.0/15"),      # Benchmarking
    ipaddress.ip_network("240.0.0.0/4"),        # Reserved
    ipaddress.ip_network("fe80::/10"),          # IPv6 Link-Local
    ipaddress.ip_network("ff00::/8"),           # IPv6 Multicast
    ipaddress.ip_network("::/128"),             # IPv6 Unspecified
    ipaddress.ip_network("::/96"),              # IPv4-compatible IPv6 (deprecated)
    ipaddress.ip_network("::ffff:0:0:0/96"),    # SIIT IPv4-translated
    ipaddress.ip_network("64:ff9b::/96"),       # NAT64 well-known prefix
    ipaddress.ip_network("64:ff9b:1::/48"),     # NAT64 local-use prefix
    ipaddress.ip_network("100::/64"),           # Discard-Only
    ipaddress.ip_network("2001::/32"),          # Teredo
    ipaddress.ip_network("2001:2::/48"),        # Benchmarking
    ipaddress.ip_network("2001:db8::/32"),      # Documentation
    ipaddress.ip_network("2002::/16"),          # 6to4
    ipaddress.ip_network("fec0::/10"),          # Deprecated IPv6 site-local
    ipaddress.ip_network("fd00:ec2::254/128"),  # AWS IMDS over IPv6 (inside fc00::/7)
    ipaddress.ip_network("100.100.100.200/32"),  # Alibaba Cloud metadata (inside 100.64.0.0/10)
)

# Loopback is blocked also when CLAIRE_ALLOW_PRIVATE_NETWORKS=true. Only an explicit entry of CLAIRE_PRIVATE_NETWORK_ALLOWLIST permits it.
LOOPBACK_NETWORKS = (
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("::1/128"),
)

# Limits of the shared outbound client (docs/implementation/INGESTION.md, "Outbound HTTP guard").
MAX_RESPONSE_BYTES = 100 * 1024 * 1024  # decoded body of one answer of ``guarded_client`` and ``SafeHttpClient``, when the caller gives no other limit
OUTBOUND_DEADLINE_SECONDS = 120.0  # total time of one request with its redirects and its body, when the caller gives no other deadline
DECODE_STEP_BYTES = 64 * 1024  # largest output of one decompression step
OUTBOUND_FETCH_WORKERS = 8  # threads of the API for blocking outbound fetches (``run_outbound``)
MAX_REDIRECT_BODY_BYTES = 64 * 1024  # maximum decoded bytes kept for an intermediate redirect response
ACCEPT_ENCODING = "gzip, deflate"  # the content codings that ``read_limited`` decodes

# 온프레미스/사내망 사설 IP 대역 (CLAIRE_ALLOW_PRIVATE_NETWORKS=true 시 허용 가능)
PRIVATE_NETWORKS = (
    ipaddress.ip_network("10.0.0.0/8"),         # RFC 1918 Class A
    ipaddress.ip_network("172.16.0.0/12"),      # RFC 1918 Class B
    ipaddress.ip_network("192.168.0.0/16"),     # RFC 1918 Class C
    ipaddress.ip_network("127.0.0.0/8"),        # IPv4 Loopback
    ipaddress.ip_network("100.64.0.0/10"),      # Carrier-grade NAT / Tailscale
    ipaddress.ip_network("fc00::/7"),           # IPv6 Unique Local (ULA)
    ipaddress.ip_network("::1/128"),            # IPv6 Loopback
)


def _matches_allowlist(target_ip: ipaddress.IPv4Address | ipaddress.IPv6Address, hostname: str, allowlist: Sequence[str]) -> bool:
    """호스트명 또는 IP가 화이트리스트(CIDR 또는 도메인 패턴)에 부합하는지 검사."""
    h_lower = hostname.lower().strip()
    for entry in allowlist:
        entry = entry.strip()
        if not entry:
            continue
        # 1. CIDR 네트워크 형태 검사 (예: 10.20.0.0/16, 192.168.1.50)
        try:
            net = ipaddress.ip_network(entry, strict=False)
            if target_ip in net:
                return True
            continue
        except ValueError:
            pass

        # 2. 도메인/호스트명 매칭 (예: wiki.internal.corp, *.internal.net, localhost)
        e_lower = entry.lower()
        if e_lower.startswith("*.") and (h_lower.endswith(e_lower[1:]) or h_lower == e_lower[2:]):
            return True
        if h_lower == e_lower:
            return True
    return False


def check_ip_safety(
    ip_str: str,
    *,
    allow_private: bool = False,
    allowlist: Sequence[str] | None = None,
    hostname: str = "",
) -> tuple[bool, str | None]:
    """IP 주소 및 호스트의 SSRF 안전성을 검증.

    반환: (is_safe, error_reason)
    """
    try:
        ip = ipaddress.ip_address(ip_str)
    except ValueError:
        return False, f"Invalid IP address format: {ip_str}"
    # An IPv4-mapped IPv6 address (::ffff:a.b.c.d) connects to its IPv4 address: check that address.
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped

    # Check loopback before STRICTLY_PROHIBITED_NETWORKS because ::1 is inside ::/96; only an explicit allowlist entry permits loopback.
    if any(ip in net for net in LOOPBACK_NETWORKS):
        if allowlist and _matches_allowlist(ip, hostname, allowlist):
            return True, None
        return False, f"Loopback address {ip} blocked (only an entry of CLAIRE_PRIVATE_NETWORK_ALLOWLIST permits loopback)"

    # 1. 클라우드 메타데이터(IMDS) 및 링크로컬/멀티캐스트는 어떤 온프레미스 설정에서도 절대 차단
    for prohibited in STRICTLY_PROHIBITED_NETWORKS:
        if ip in prohibited:
            return False, f"Access to cloud metadata or prohibited network {ip} is strictly denied"

    # 2. 화이트리스트에 명시된 IP/CIDR/도메인이면 즉시 허용
    if allowlist and _matches_allowlist(ip, hostname, allowlist):
        return True, None

    # 4. 사설망 대역 검사
    is_private_subnet = any(ip in net for net in PRIVATE_NETWORKS) or ip.is_private or ip.is_loopback
    if is_private_subnet:
        if allow_private:
            return True, None
        return False, f"Private network address {ip} blocked (on-premise access disabled)"

    # 5. 공인 인터넷 주소는 기본 허용
    return True, None


def is_safe_ip(ip_str: str) -> bool:
    """하위 호환성을 위한 단순 불리언 검사기 (기본 설정 기준)."""
    is_safe, _ = check_ip_safety(ip_str, allow_private=False)
    return is_safe


class MediaResponseDetected(FetchError):
    """미디어 컨텐츠(video/audio) 응답이 감지되었을 때 발생하는 예외."""

    def __init__(self, message: str, url: str, content_type: str = ""):
        super().__init__(message)
        self.url = url
        self.content_type = content_type


MEDIA_CONTENT_TYPES = (
    "video/",
    "audio/",
    "application/vnd.apple.mpegurl",
    "application/x-mpegurl",
    "application/dash+xml",
    "application/ogg",
)

MEDIA_FILE_EXTENSIONS = (
    ".mp4", ".m3u8", ".mpd", ".webm", ".mov", ".mkv", ".avi", ".ts", ".m4v", ".flv",
    ".mp3", ".m4a", ".wav", ".aac", ".flac", ".ogg", ".opus", ".wma",
)


def is_media_content_type(ctype: str) -> bool:
    c = (ctype or "").lower().strip()
    return any(c.startswith(m) or m in c for m in MEDIA_CONTENT_TYPES)


def has_media_disposition(cdisp: str) -> bool:
    c = (cdisp or "").lower()
    if not c:
        return False
    return any(ext in c for ext in MEDIA_FILE_EXTENSIONS)


def _policy_from_settings(
    allow_private_networks: bool | None = None,
    private_network_allowlist: Sequence[str] | str | None = None,
) -> tuple[bool, list[str]]:
    """The private network policy of the job: ``(allow_private, allowlist)``."""
    settings = fetch_settings(None, get_settings)
    if allow_private_networks is None:
        allow_private = bool(getattr(settings, "allow_private_networks", False))
    else:
        allow_private = allow_private_networks
    raw_allowlist = getattr(settings, "private_network_allowlist", "") if private_network_allowlist is None else private_network_allowlist
    if isinstance(raw_allowlist, str):
        allowlist = [item.strip() for item in raw_allowlist.split(",") if item.strip()]
    else:
        allowlist = [str(item).strip() for item in (raw_allowlist or []) if str(item).strip()]
    return allow_private, allowlist


# --- Address policy and resolution ---------------------------------------------------------------

Resolver = Callable[[str], Iterable[str]]
# Gets the host name and all its resolved addresses. Raises ``BlockedAddressError`` when one address is not permitted.
AddressCheck = Callable[[str, Sequence[str]], None]


class BlockedAddressError(FetchError):
    """The private network policy does not permit an address of the host. The message starts with ``SSRF policy violation``."""


class ResponseTooLarge(FetchError):
    """The decoded body of an answer is larger than the limit of the request."""


def system_resolver(hostname: str) -> list[str]:
    """All addresses of ``hostname`` (``socket.getaddrinfo``), in the order of the resolver, without duplicates."""
    addresses: list[str] = []
    for item in socket.getaddrinfo(hostname, None):
        address = str(item[4][0])
        if address not in addresses:
            addresses.append(address)
    return addresses


def address_policy(*, allow_private: bool, allowlist: Sequence[str]) -> AddressCheck:
    """The ``AddressCheck`` of the fetchers: ``check_ip_safety`` for each address with the policy of the job."""
    entries = list(allowlist)

    def _check(hostname: str, addresses: Sequence[str]) -> None:
        for ip_str in addresses:
            safe, reason = check_ip_safety(ip_str, allow_private=allow_private, allowlist=entries, hostname=hostname)
            if not safe:
                raise BlockedAddressError(f"SSRF policy violation: {reason}")

    return _check


def check_url_safety(url: str, *, allow_private: bool, allowlist: Sequence[str]) -> None:
    """Resolve the host of ``url`` and check each address. Raise ``BlockedAddressError`` (a ``FetchError``) for a scheme other than http(s) or an address that is not allowed, and ``FetchError`` when the host does not resolve."""
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme not in ("http", "https"):
        raise BlockedAddressError(f"SSRF policy violation: scheme {parsed.scheme!r} is not allowed")
    hostname = parsed.hostname
    if not hostname:
        raise FetchError(f"Invalid URL: missing hostname in {url}")
    try:
        # DNS Rebinding 방어: 해석된 모든 IP 주소에 대해 안전성을 전수 검사 (the connection itself uses PinnedTransport)
        resolved_ips = system_resolver(hostname)
    except Exception as e:
        raise FetchError(f"Failed to resolve host {hostname}: {e}")
    if not resolved_ips:
        raise FetchError(f"No IP address resolved for {hostname}")
    address_policy(allow_private=allow_private, allowlist=allowlist)(hostname, resolved_ips)


# --- Total deadline ------------------------------------------------------------------------------

_DEADLINE: contextvars.ContextVar[float | None] = contextvars.ContextVar("claire_outbound_deadline", default=None)
_DEADLINE_MESSAGE = "the total deadline of the request passed"


@contextlib.contextmanager
def outbound_deadline(seconds: float) -> Generator[None]:
    """Set a total deadline of ``seconds`` for the outbound requests in the block. An outer deadline that comes first stays."""
    if seconds <= 0:
        raise ValueError("the deadline must be a positive number of seconds")
    current = _DEADLINE.get()
    deadline = time.monotonic() + seconds
    token = _DEADLINE.set(deadline if current is None else min(current, deadline))
    try:
        yield
    finally:
        _DEADLINE.reset(token)


def _remaining(timeout: float | None, exc_type: type[Exception]) -> float | None:
    """``timeout`` made shorter by the deadline of the context. Raise ``exc_type`` when the deadline passed."""
    deadline = _DEADLINE.get()
    if deadline is None:
        return timeout
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise exc_type(_DEADLINE_MESSAGE)
    return remaining if timeout is None else min(timeout, remaining)


def check_deadline(request: httpx.Request | None = None) -> None:
    """Raise ``httpx.ReadTimeout`` when the deadline of the context passed."""
    deadline = _DEADLINE.get()
    if deadline is not None and time.monotonic() >= deadline:
        raise httpx.ReadTimeout(_DEADLINE_MESSAGE, request=request)


# --- Pinned transport ----------------------------------------------------------------------------


class _DeadlineStream(httpcore.NetworkStream):
    """A network stream whose operations stop at the deadline of the context."""

    def __init__(self, inner: httpcore.NetworkStream) -> None:
        self._inner = inner

    def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
        try:
            return self._inner.read(max_bytes, _remaining(timeout, httpcore.ReadTimeout))
        except httpcore.ReadTimeout:
            _remaining(None, httpcore.ReadTimeout)  # the message tells when the deadline was the cause
            raise

    def write(self, buffer: bytes, timeout: float | None = None) -> None:
        try:
            self._inner.write(buffer, _remaining(timeout, httpcore.WriteTimeout))
        except httpcore.WriteTimeout:
            _remaining(None, httpcore.WriteTimeout)
            raise

    def close(self) -> None:
        self._inner.close()

    def start_tls(self, ssl_context: Any, server_hostname: str | None = None, timeout: float | None = None) -> httpcore.NetworkStream:
        return _DeadlineStream(self._inner.start_tls(ssl_context, server_hostname, _remaining(timeout, httpcore.ConnectTimeout)))

    def get_extra_info(self, info: str) -> Any:
        return self._inner.get_extra_info(info)


class _PinnedBackend(httpcore.NetworkBackend):
    """Resolve the host one time, check all addresses, and connect only to a checked address."""

    def __init__(self, address_check: AddressCheck, resolver: Resolver) -> None:
        self._inner = httpcore.SyncBackend()
        self._address_check = address_check
        self._resolver = resolver

    def connect_tcp(self, host: str, port: int, timeout: float | None = None, local_address: str | None = None, socket_options: Iterable[Any] | None = None) -> httpcore.NetworkStream:
        try:
            addresses = [str(address) for address in self._resolver(host)]
        except (OSError, UnicodeError) as exc:
            raise httpcore.ConnectError(f"Failed to resolve host {host}: {exc}") from exc
        if not addresses:
            raise httpcore.ConnectError(f"No IP address resolved for {host}")
        self._address_check(host, addresses)
        last_error: Exception | None = None
        for address in addresses:
            try:
                stream = self._inner.connect_tcp(address, port, _remaining(timeout, httpcore.ConnectTimeout), local_address, socket_options)
            except (httpcore.ConnectError, httpcore.ConnectTimeout) as exc:
                last_error = exc
                continue
            return _DeadlineStream(stream)
        assert last_error is not None
        raise last_error

    def connect_unix_socket(self, path: str, timeout: float | None = None, socket_options: Iterable[Any] | None = None) -> httpcore.NetworkStream:
        raise httpcore.ConnectError("the outbound client does not connect to a Unix socket")

    def sleep(self, seconds: float) -> None:
        self._inner.sleep(seconds)


class PinnedTransport(httpx.HTTPTransport):
    """``httpx.HTTPTransport`` that connects only to addresses that ``address_check`` permitted (``_PinnedBackend``). It uses no proxy."""

    def __init__(self, *, address_check: AddressCheck, resolver: Resolver | None = None, verify: Any = True, cert: Any = None, http1: bool = True, http2: bool = False, limits: httpx.Limits | None = None, retries: int = 0) -> None:
        limits = limits or httpx.Limits(max_connections=100, max_keepalive_connections=20)
        # httpx.HTTPTransport takes no network backend, and its __init__ only makes ``self._pool``: make that pool here with the pinned backend (no proxy, no Unix socket).
        self._pool = httpcore.ConnectionPool(
            ssl_context=httpx.create_ssl_context(verify=verify, cert=cert),
            max_connections=limits.max_connections,
            max_keepalive_connections=limits.max_keepalive_connections,
            keepalive_expiry=limits.keepalive_expiry,
            http1=http1,
            http2=http2,
            retries=retries,
            network_backend=_PinnedBackend(address_check, resolver or system_resolver),
        )


# --- Bounded body ---------------------------------------------------------------------------------


class _BodyDecoder:
    """Decode ``gzip`` or ``deflate`` in steps of at most ``DECODE_STEP_BYTES``. Other codings are refused."""

    def __init__(self, content_encoding: str) -> None:
        codings = [c.strip().lower() for c in content_encoding.split(",") if c.strip() and c.strip().lower() != "identity"]
        self._zlib: Any = None
        self._deflate_start = False
        self._is_gzip = False
        if not codings:
            return
        if len(codings) == 1 and codings[0] in ("gzip", "x-gzip"):
            self._zlib = zlib.decompressobj(zlib.MAX_WBITS | 16)
            self._is_gzip = True
        elif len(codings) == 1 and codings[0] == "deflate":
            self._zlib = zlib.decompressobj()
            self._deflate_start = True
        else:
            raise FetchError(f"Unsupported content encoding: {content_encoding}")

    @property
    def is_compressed(self) -> bool:
        return self._zlib is not None

    def feed(self, data: bytes) -> Iterator[bytes]:
        if self._zlib is None:
            if data:
                yield data
            return
        while data:
            if self._zlib.eof:
                if not self._is_gzip:
                    break
                leftover = self._zlib.unused_data
                self._zlib = zlib.decompressobj(zlib.MAX_WBITS | 16)
                data = leftover + data
            try:
                out = self._zlib.decompress(data, DECODE_STEP_BYTES)
            except zlib.error as exc:
                if not self._deflate_start:
                    raise FetchError(f"Failed to decode the response body: {exc}") from exc
                # "deflate" without the zlib header (as httpx accepts it).
                self._deflate_start = False
                self._zlib = zlib.decompressobj(-zlib.MAX_WBITS)
                continue
            self._deflate_start = False
            if out:
                yield out
            if self._zlib.eof and self._is_gzip and self._zlib.unused_data:
                data = self._zlib.unused_data
                self._zlib = zlib.decompressobj(zlib.MAX_WBITS | 16)
            else:
                data = self._zlib.unconsumed_tail

    def flush(self) -> bytes:
        return b"" if self._zlib is None else self._zlib.flush(DECODE_STEP_BYTES)


def _raw_wire_limit(limit: int) -> int:
    return max(limit * 2, limit + 1024 * 1024)


def _prepare_limited_read(response: httpx.Response, limit: int) -> tuple[_BodyDecoder, int]:
    encoding = response.headers.get("content-encoding", "")
    decoder = _BodyDecoder(encoding)
    raw_limit = _raw_wire_limit(limit)
    declared = response.headers.get("content-length", "")
    if declared.isdigit():
        max_declared = raw_limit if decoder.is_compressed else limit
        if int(declared) > max_declared:
            raise ResponseTooLarge(f"Response too large: {declared} bytes > {max_declared}")
    return decoder, raw_limit


def read_limited(response: httpx.Response, limit: int) -> bytes:
    """Read the body of a streamed ``response``. Raise ``ResponseTooLarge`` when the decoded body exceeds ``limit`` or raw wire bytes exceed the wire cap.

    The read stops at the limit and at the deadline of the context (``outbound_deadline``). An answer that httpx read already (its body is in memory and decoded) is only checked against the limit.
    """
    if hasattr(response, "_content"):
        if len(response.content) > limit:
            raise ResponseTooLarge(f"Response too large: more than {limit} bytes")
        return response.content
    decoder, raw_limit = _prepare_limited_read(response, limit)
    body = bytearray()
    raw_bytes = 0
    for raw in response.iter_raw():
        raw_bytes += len(raw)
        if raw_bytes > raw_limit:
            raise ResponseTooLarge(f"Response too large: raw body exceeds {raw_limit} bytes")
        for piece in decoder.feed(raw):
            body.extend(piece)
            if len(body) > limit:
                raise ResponseTooLarge(f"Response too large: more than {limit} bytes")
        check_deadline(getattr(response, "_request", None))
    body.extend(decoder.flush())
    if len(body) > limit:
        raise ResponseTooLarge(f"Response too large: more than {limit} bytes")
    return bytes(body)


async def aread_limited(response: httpx.Response, limit: int) -> bytes:
    """Async counterpart of ``read_limited`` for ``httpx.AsyncClient`` streamed responses."""
    if hasattr(response, "_content"):
        if len(response.content) > limit:
            raise ResponseTooLarge(f"Response too large: more than {limit} bytes")
        return response.content
    decoder, raw_limit = _prepare_limited_read(response, limit)
    body = bytearray()
    raw_bytes = 0
    req = getattr(response, "_request", None)
    if hasattr(response, "aiter_raw"):
        async for raw in response.aiter_raw():
            raw_bytes += len(raw)
            if raw_bytes > raw_limit:
                raise ResponseTooLarge(f"Response too large: raw body exceeds {raw_limit} bytes")
            for piece in decoder.feed(raw):
                body.extend(piece)
                if len(body) > limit:
                    raise ResponseTooLarge(f"Response too large: more than {limit} bytes")
            check_deadline(req)
        body.extend(decoder.flush())
    else:
        async for chunk in response.aiter_bytes():
            body.extend(chunk)
            if len(body) > limit:
                raise ResponseTooLarge(f"Response too large: more than {limit} bytes")
            check_deadline(req)
    if len(body) > limit:
        raise ResponseTooLarge(f"Response too large: more than {limit} bytes")
    return bytes(body)


def _buffer_response(response: httpx.Response, limit: int) -> None:
    """Read the body of ``response`` with ``read_limited`` and keep it as the content of the response (as ``Response.read`` does)."""
    if hasattr(response, "_content"):
        read_limited(response, limit)
        return
    try:
        body = read_limited(response, limit)
    finally:
        response.close()
    # httpx keeps the body of a read answer in ``_content`` (Response.read). The body is decoded already.
    response._content = body


class GuardedClient(httpx.Client):
    """``httpx.Client`` with a decoded body limit and a total deadline.

    A request without ``stream`` reads its body with ``read_limited`` in the deadline. The body of a redirect answer is read with the same limit before httpx follows it. A streamed request has the deadline until ``send`` returns; the caller reads the body (``read_limited``) in its own ``outbound_deadline``.
    """

    def __init__(self, *, max_body_bytes: int, deadline_seconds: float, **kwargs: Any) -> None:
        self._max_body_bytes = int(max_body_bytes)
        self._deadline_seconds = float(deadline_seconds)
        kwargs["trust_env"] = False
        hooks = dict(kwargs.pop("event_hooks", None) or {})
        hooks["response"] = [self._limit_redirect_body, *hooks.get("response", [])]
        super().__init__(event_hooks=hooks, **kwargs)
        self.headers["Accept-Encoding"] = ACCEPT_ENCODING

    def _limit_redirect_body(self, response: httpx.Response) -> None:
        if response.has_redirect_location:
            _buffer_response(response, min(self._max_body_bytes, MAX_REDIRECT_BODY_BYTES))

    def send(self, request: httpx.Request, *, stream: bool = False, **kwargs: Any) -> httpx.Response:  # type: ignore[override]
        with outbound_deadline(self._deadline_seconds):
            response = super().send(request, stream=True, **kwargs)
            if not stream:
                _buffer_response(response, self._max_body_bytes)
            return response


_TRANSPORT_OPTIONS = ("verify", "cert", "http1", "http2", "limits")


def guarded_client(
    *,
    allow_private_networks: bool | None = None,
    private_network_allowlist: Sequence[str] | str | None = None,
    max_body_bytes: int = MAX_RESPONSE_BYTES,
    deadline_seconds: float = OUTBOUND_DEADLINE_SECONDS,
    **kwargs: Any,
) -> httpx.Client:
    """An ``httpx.Client`` that checks the private network policy before each request, also before each redirect hop, and connects only to checked addresses.

    httpx calls the ``request`` event hooks for each request that it sends, the requests of redirects included. ``PinnedTransport`` checks the addresses again at connect time and connects only to them. A request without ``stream`` has a decoded body limit (``max_body_bytes``) and a total deadline (``deadline_seconds``); see ``GuardedClient``. Fetchers use this client for every HTTP request (FETCHER_CONTRIBUTION_AND_ONPREMISE_NETWORK_DESIGN.md decisions 4 to 6). A test can give ``transport``.
    """
    allow_private, allowlist = _policy_from_settings(allow_private_networks, private_network_allowlist)
    for key in ("proxy", "mounts"):
        if key in kwargs:
            raise TypeError(f"guarded_client does not accept {key!r}: it connects only to checked addresses")

    def _check_request(request: httpx.Request) -> None:
        check_url_safety(str(request.url), allow_private=allow_private, allowlist=allowlist)

    hooks = dict(kwargs.pop("event_hooks", None) or {})
    hooks["request"] = [_check_request, *hooks.get("request", [])]
    if "transport" not in kwargs:
        options = {key: kwargs.pop(key) for key in _TRANSPORT_OPTIONS if key in kwargs}
        kwargs["transport"] = PinnedTransport(address_check=address_policy(allow_private=allow_private, allowlist=allowlist), **options)
    return GuardedClient(max_body_bytes=max_body_bytes, deadline_seconds=deadline_seconds, event_hooks=hooks, **kwargs)


class SafeHttpClient:
    """온프레미스 사설망 정책 제어, SSRF 방지, 크기 제한, 타임아웃이 내장된 보안 HTTP 클라이언트.

    ``max_size`` counts decoded bytes; ``deadline`` is the total time of one ``get`` with its redirects and its body.
    """

    def __init__(
        self,
        timeout: float = 30.0,
        max_size: int = MAX_RESPONSE_BYTES,
        allow_private_networks: bool | None = None,
        private_network_allowlist: Sequence[str] | str | None = None,
        deadline: float = OUTBOUND_DEADLINE_SECONDS,
    ):
        self.allow_private, self.allowlist = _policy_from_settings(allow_private_networks, private_network_allowlist)

        self.timeout = timeout
        self.max_size = max_size
        self.deadline = deadline
        self.headers = {
            "User-Agent": BROWSER_USER_AGENT,
            "Accept": "application/vnd.oasis.opendocument.text, application/pdf;q=0.9, text/html;q=0.8, application/xhtml+xml, */*;q=0.1",
            "Accept-Encoding": ACCEPT_ENCODING,
        }

    def _resolve_and_check(self, url: str) -> None:
        check_url_safety(url, allow_private=self.allow_private, allowlist=self.allowlist)

    def get(self, url: str, **kwargs: Any) -> httpx.Response:
        self._resolve_and_check(url)
        client_kwargs: dict[str, Any] = {
            "follow_redirects": True,
            "timeout": self.timeout,
            "headers": self.headers,
            "max_body_bytes": self.max_size,
        }
        client_kwargs.update(kwargs)
        try:
            with outbound_deadline(self.deadline), guarded_client(
                allow_private_networks=self.allow_private,
                private_network_allowlist=self.allowlist,
                **client_kwargs,
            ) as client, client.stream("GET", url) as resp:
                ctype = resp.headers.get("content-type", "").lower()
                cdisp = resp.headers.get("content-disposition", "").lower()

                # 미디어 컨텐츠 감지 시 즉시 전용 예외 송출 (본문을 읽지 않는다)
                if is_media_content_type(ctype) or has_media_disposition(cdisp):
                    raise MediaResponseDetected(
                        f"Media response detected ({ctype or cdisp})",
                        url=str(resp.url),
                        content_type=ctype,
                    )
                _buffer_response(resp, self.max_size)
                return resp
        except MediaResponseDetected:
            raise
        except httpx.RequestError as e:
            raise FetchError(f"HTTP request failed: {e}")


# --- Bounded thread pool of the API ----------------------------------------------------------------

_T = TypeVar("_T")
_OUTBOUND_EXECUTOR: tuple[int, ThreadPoolExecutor] | None = None
_OUTBOUND_EXECUTOR_LOCK = threading.Lock()


def _outbound_executor() -> ThreadPoolExecutor:
    global _OUTBOUND_EXECUTOR
    with _OUTBOUND_EXECUTOR_LOCK:
        if _OUTBOUND_EXECUTOR is None or _OUTBOUND_EXECUTOR[0] != os.getpid():
            _OUTBOUND_EXECUTOR = (os.getpid(), ThreadPoolExecutor(max_workers=OUTBOUND_FETCH_WORKERS, thread_name_prefix="claire-outbound"))
        return _OUTBOUND_EXECUTOR[1]


async def run_outbound(fn: Callable[..., _T], /, *args: Any, **kwargs: Any) -> _T:
    """Run a blocking outbound fetch of an API route in the outbound thread pool (``OUTBOUND_FETCH_WORKERS`` threads), not in the default executor of the event loop.

    At most ``OUTBOUND_FETCH_WORKERS`` outbound fetches run at the same time; more wait in the queue of the pool. Each fetch has its own total deadline.
    """
    loop = asyncio.get_running_loop()
    context = contextvars.copy_context()
    return await loop.run_in_executor(_outbound_executor(), functools.partial(context.run, fn, *args, **kwargs))
