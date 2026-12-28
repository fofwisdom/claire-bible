"""SSRF-safe OAuth 2.1 Client ID Metadata Document (CIMD) validation, fetch, and caching."""

from __future__ import annotations

import asyncio
from collections import OrderedDict, deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
import ipaddress
import json
import logging
import re
import socket
import threading
import time
import unicodedata
from typing import Any
from urllib.parse import unquote, urlsplit

import httpx

from ..ingest.fetchers.base import FetchError
from ..ingest.fetchers.http import ACCEPT_ENCODING, ResponseTooLarge, aread_limited, check_ip_safety, outbound_deadline, run_outbound
from ..store.auth_db import rate_limit_address_group

log = logging.getLogger("claire.api.oauth_cimd")

MAX_CIMD_URL_LENGTH = 2048
MAX_CIMD_RESPONSE_BYTES = 65536
CIMD_FETCH_TIMEOUT_SECONDS = 5.0
CIMD_CACHE_MAX_ENTRIES = 256
CIMD_CACHE_MIN_TTL_SECONDS = 300
CIMD_CACHE_MAX_TTL_SECONDS = 86400
CIMD_CACHE_DEFAULT_TTL_SECONDS = 300
CIMD_NEGATIVE_CACHE_TTL_SECONDS = 30.0
CIMD_MAX_REDIRECT_URIS = 16
CIMD_MAX_CLIENT_NAME_LENGTH = 120
# The longest redirect_uri that a client can register or use (CIMD document, RFC 7591 registration, authorization request). A real callback address is far shorter; the limit stops a registration that fills the disk with long addresses (security review RATE-3).
MAX_REDIRECT_URI_LENGTH = 2048
CIMD_RATE_LIMIT_WINDOW_SECONDS = 60.0
CIMD_RATE_LIMIT_MAX_FETCHES = 20
CIMD_RATE_LIMIT_MAX_KEYS = 10_000
CIMD_MAX_CONCURRENT_FETCHES = 4

FORBIDDEN_SYMMETRIC_AUTH_METHODS = frozenset({"client_secret_basic", "client_secret_post", "client_secret_jwt"})
DANGEROUS_REDIRECT_SCHEMES = frozenset({"javascript", "data", "vbscript", "file", "blob", "about", "filesystem"})
LOOPBACK_REDIRECT_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})
FORBIDDEN_CIMD_HOSTS = frozenset({"localhost", "localhost.localdomain"})
FORBIDDEN_CIMD_SUFFIXES = (".localhost", ".local", ".internal")

_DNS_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$", re.IGNORECASE)
_CACHE_MAX_AGE_RE = re.compile(r"(?:^|,)\s*max-age\s*=\s*\"?(\d+)\"?\s*(?:,|$)", re.IGNORECASE)

CimdFetcher = Callable[..., Awaitable[tuple[int, dict[str, str], bytes]]]


class CimdError(ValueError):
    """Error raised when a CIMD client_id, fetch, or metadata document fails validation."""

    def __init__(self, error: str, description: str, *, status_code: int = 400) -> None:
        super().__init__(description)
        self.error = error
        self.description = description
        self.status_code = status_code


@dataclass(frozen=True, slots=True)
class CimdClientMetadata:
    """Validated OAuth 2.1 client metadata loaded from a CIMD document."""

    client_id: str
    client_name: str
    redirect_uris: tuple[str, ...]
    token_endpoint_auth_method: str
    origin: str


@dataclass(frozen=True, slots=True)
class _PositiveCacheEntry:
    metadata: CimdClientMetadata
    expires_at: float


@dataclass(frozen=True, slots=True)
class _NegativeCacheEntry:
    error: CimdError
    expires_at: float


_CACHE_LOCK = threading.Lock()
_POSITIVE_CACHE: OrderedDict[str, _PositiveCacheEntry] = OrderedDict()
_NEGATIVE_CACHE: OrderedDict[str, _NegativeCacheEntry] = OrderedDict()
_FETCH_RATE_WINDOWS: OrderedDict[str, deque[float]] = OrderedDict()
_ACTIVE_UNCACHED_FETCHES = 0


def clear_cimd_cache() -> None:
    """Clear positive cache, negative cache, and rate-limit windows."""
    global _ACTIVE_UNCACHED_FETCHES
    with _CACHE_LOCK:
        _POSITIVE_CACHE.clear()
        _NEGATIVE_CACHE.clear()
        _FETCH_RATE_WINDOWS.clear()
        _ACTIVE_UNCACHED_FETCHES = 0


def is_cimd_client_id(client_id: str, *, allow_http_for_tests: bool = False) -> bool:
    """Return True when client_id uses an HTTPS CIMD URL prefix (or HTTP under test override)."""
    if not isinstance(client_id, str):
        return False
    if client_id.startswith("https://"):
        return True
    return allow_http_for_tests and client_id.startswith("http://")


def _is_valid_dns_hostname(host: str) -> bool:
    """Verify that host is an ASCII DNS hostname and not an IP literal or reserved local name."""
    if not host or len(host) > 253 or host.endswith("."):
        return False
    lowered = host.lower()
    if lowered in FORBIDDEN_CIMD_HOSTS or any(lowered.endswith(suffix) for suffix in FORBIDDEN_CIMD_SUFFIXES):
        return False
    try:
        ipaddress.ip_address(lowered)
        return False
    except ValueError:
        pass
    labels = lowered.split(".")
    if any(not _DNS_LABEL_RE.fullmatch(label) for label in labels):
        return False
    if labels[-1].isdigit():
        return False
    return True


def validate_cimd_url(client_id: str, *, allow_http_for_tests: bool = False) -> str:
    """Validate CIMD URL syntax and return the exact client_id string if valid."""
    if not isinstance(client_id, str) or not client_id:
        raise CimdError("invalid_client", "Missing CIMD client_id")
    if len(client_id) > MAX_CIMD_URL_LENGTH:
        raise CimdError("invalid_client", "CIMD client_id exceeds maximum length")
    if "\\" in client_id or any(ord(ch) <= 0x20 or ord(ch) >= 0x7F for ch in client_id):
        raise CimdError("invalid_client", "CIMD client_id must be a printable ASCII URL without spaces")
    if "#" in client_id:
        raise CimdError("invalid_client", "CIMD client_id must not contain a fragment")

    try:
        parsed = urlsplit(client_id)
        port = parsed.port
    except ValueError as exc:
        raise CimdError("invalid_client", "Malformed CIMD URL") from exc

    scheme = parsed.scheme
    if scheme != "https" and not (allow_http_for_tests and scheme == "http"):
        raise CimdError("invalid_client", "CIMD client_id must use the https scheme")
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        raise CimdError("invalid_client", "CIMD client_id must not contain userinfo")
    if port is not None and not (1 <= port <= 65535):
        raise CimdError("invalid_client", "CIMD client_id has an invalid port")

    hostname = (parsed.hostname or "").strip()
    if not _is_valid_dns_hostname(hostname):
        raise CimdError("invalid_client", "CIMD client_id host must be a public DNS hostname")

    path = parsed.path
    if not path or path == "/":
        raise CimdError("invalid_client", "CIMD client_id must include a non-root path")
    for raw_seg in path.split("/"):
        decoded_seg = unquote(raw_seg)
        if decoded_seg in (".", "..") or "\\" in decoded_seg or "/" in decoded_seg:
            raise CimdError("invalid_client", "CIMD client_id path must not contain dot-segments")
    return client_id


def _is_safe_redirect_uri(uri: str) -> bool:
    """Verify that redirect_uri uses https or loopback http without dangerous schemes or fragments."""
    if not isinstance(uri, str) or not uri or uri != uri.strip() or len(uri) > MAX_REDIRECT_URI_LENGTH:
        return False
    if any(ord(ch) <= 0x20 or ord(ch) >= 0x7F for ch in uri) or "#" in uri or "\\" in uri:
        return False
    if uri.lower() == "null":
        return False
    try:
        parsed = urlsplit(uri)
        port = parsed.port
    except ValueError:
        return False
    scheme = parsed.scheme.lower()
    if not scheme or scheme in DANGEROUS_REDIRECT_SCHEMES:
        return False
    if parsed.username is not None or parsed.password is not None:
        return False
    if port is not None and not (1 <= port <= 65535):
        return False
    host = (parsed.hostname or "").strip().lower()
    netloc = (parsed.netloc or "").strip().lower()
    if not host or host == "null" or netloc == "null":
        return False
    if scheme == "https":
        return True
    if scheme == "http":
        return host in LOOPBACK_REDIRECT_HOSTS
    return False


def _redirect_uri_matches(registered_uri: str, requested_uri: str) -> bool:
    """Check exact redirect_uri match or a loopback match with a free port (RFC 8252 Section 7.3).

    The port rule also applies to the host name ``localhost``: native clients (Claude Code, Claude Desktop) register ``http://localhost/callback`` and listen on a free port. The registered host and the requested host must be the same loopback host.
    """
    if not _is_safe_redirect_uri(requested_uri):
        return False
    if registered_uri == requested_uri:
        return True
    try:
        reg = urlsplit(registered_uri)
        req = urlsplit(requested_uri)
        reg_port = reg.port
        req_port = req.port
    except ValueError:
        return False
    if reg.scheme.lower() != "http" or req.scheme.lower() != "http":
        return False
    reg_host = (reg.hostname or "").lower()
    req_host = (req.hostname or "").lower()
    if reg_host != req_host or reg_host not in LOOPBACK_REDIRECT_HOSTS:
        return False
    if reg.path != req.path or reg.query != req.query:
        return False
    return (reg_port is not None or req_port is not None) and (1 <= (req_port or 80) <= 65535)


def loopback_form_action_source(redirect_uri: str) -> str | None:
    """Return the CSP ``form-action`` source that lets the consent form go to an ``http`` loopback redirect_uri, or None for other URIs.

    A browser applies ``form-action`` to each redirect after a form submission. The base policy permits ``'self'`` and ``https:``, so an ``http`` loopback target needs its own source. CSP has no host source for an IPv6 literal, so ``::1`` gets the scheme source ``http:``.
    """
    if not _is_safe_redirect_uri(redirect_uri):
        return None
    parsed = urlsplit(redirect_uri)
    if parsed.scheme.lower() != "http":
        return None
    host = (parsed.hostname or "").lower()
    if host == "::1":
        return "http:"
    port_part = f":{parsed.port}" if parsed.port is not None else ""
    return f"http://{host}{port_part}"


def verify_cimd_redirect_uri(metadata: CimdClientMetadata, redirect_uri: str) -> bool:
    """Return True when redirect_uri matches a registered CIMD redirect_uri."""
    return any(_redirect_uri_matches(registered, redirect_uri) for registered in metadata.redirect_uris)


def _sanitize_client_name(raw_name: Any, client_id: str) -> str:
    """Strip control characters from client_name, cap length, and fall back to client_id netloc."""
    fallback = urlsplit(client_id).netloc[:CIMD_MAX_CLIENT_NAME_LENGTH]
    if not isinstance(raw_name, str):
        return fallback
    cleaned = "".join(ch for ch in raw_name if ord(ch) >= 0x20 and ord(ch) != 0x7F and unicodedata.category(ch) not in {"Cc", "Cf", "Zl", "Zp"}).strip()
    if not cleaned:
        return fallback
    return cleaned[:CIMD_MAX_CLIENT_NAME_LENGTH]


def _parse_cache_ttl(headers: dict[str, str]) -> int:
    """Extract Cache-Control max-age clamped to [300, 86400] seconds."""
    raw_cc = ""
    for k, v in headers.items():
        if k.lower() == "cache-control":
            raw_cc = v
            break
    if not raw_cc:
        return CIMD_CACHE_DEFAULT_TTL_SECONDS
    match = _CACHE_MAX_AGE_RE.search(raw_cc)
    if match is None:
        return CIMD_CACHE_DEFAULT_TTL_SECONDS
    try:
        parsed_age = int(match.group(1))
    except ValueError:
        return CIMD_CACHE_DEFAULT_TTL_SECONDS
    return max(CIMD_CACHE_MIN_TTL_SECONDS, min(CIMD_CACHE_MAX_TTL_SECONDS, parsed_age))


def _header_value(headers: dict[str, str], name: str) -> str:
    target = name.lower()
    for k, v in headers.items():
        if k.lower() == target:
            return str(v)
    return ""


def _resolve_and_pin_host(hostname: str, port: int) -> str:
    """Resolve hostname via DNS, validate every IP with check_ip_safety, and return one pinned IP."""
    try:
        addr_info = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise CimdError("invalid_client", f"Failed to resolve CIMD host {hostname}") from exc
    resolved_ips: list[str] = []
    seen: set[str] = set()
    for item in addr_info:
        if len(item) > 4:
            raw_ip = str(item[4][0])
            ip_no_scope = raw_ip.split("%", 1)[0]
            if ip_no_scope not in seen:
                seen.add(ip_no_scope)
                resolved_ips.append(ip_no_scope)
    if not resolved_ips:
        raise CimdError("invalid_client", f"No IP address resolved for CIMD host {hostname}")
    for ip_str in resolved_ips:
        safe, reason = check_ip_safety(ip_str, allow_private=False, allowlist=(), hostname=hostname)
        if not safe:
            raise CimdError("invalid_client", f"CIMD SSRF policy blocked resolved address: {reason}")
    return resolved_ips[0]


async def _default_ssrf_safe_fetch(url: str) -> tuple[int, dict[str, str], bytes]:
    """Fetch a CIMD URL using DNS IP pinning, SNI/Host preservation, no redirects, and 64 KiB cap."""
    parsed = urlsplit(url)
    hostname = parsed.hostname or ""
    scheme = parsed.scheme
    port = parsed.port or (443 if scheme == "https" else 80)

    headers = {
        "Host": parsed.netloc,
        "Accept": "application/json, application/oauth-client-metadata+json",
        "Accept-Encoding": ACCEPT_ENCODING,
        "User-Agent": "Claire-OAuth-CIMD/1.0",
    }
    extensions: dict[str, Any] = {"sni_hostname": hostname} if scheme == "https" else {}

    timeout = httpx.Timeout(CIMD_FETCH_TIMEOUT_SECONDS)
    try:
        with outbound_deadline(CIMD_FETCH_TIMEOUT_SECONDS):
            async with asyncio.timeout(CIMD_FETCH_TIMEOUT_SECONDS):
                # Keep blocking DNS resolution inside the deadline and on the isolated outbound pool.
                pinned_ip = await run_outbound(_resolve_and_pin_host, hostname, port)
                ip_literal = f"[{pinned_ip}]" if ":" in pinned_ip else pinned_ip
                port_part = f":{parsed.port}" if parsed.port is not None else ""
                path_query = parsed.path or "/"
                if parsed.query:
                    path_query = f"{path_query}?{parsed.query}"
                pinned_url = f"{scheme}://{ip_literal}{port_part}{path_query}"
                async with httpx.AsyncClient(follow_redirects=False, timeout=timeout, trust_env=False) as client:
                    req = client.build_request("GET", pinned_url, headers=headers, extensions=extensions)
                    async with client.stream("GET", req.url, headers=req.headers, extensions=req.extensions) as resp:
                        resp_headers = {str(k): str(v) for k, v in resp.headers.items()}
                        body = await aread_limited(resp, MAX_CIMD_RESPONSE_BYTES)
                        return resp.status_code, resp_headers, body
    except CimdError:
        raise
    except ResponseTooLarge as exc:
        raise CimdError("invalid_client", "CIMD metadata response exceeds 64 KiB limit") from exc
    except (FetchError, httpx.HTTPError, TimeoutError) as exc:
        raise CimdError("invalid_client", f"Failed to fetch CIMD metadata: {type(exc).__name__}") from exc


def _validate_cimd_response(client_id: str, status_code: int, headers: dict[str, str], body: bytes) -> CimdClientMetadata:
    """Validate HTTP status, headers, body size, and CIMD metadata fields."""
    if status_code != 200:
        raise CimdError("invalid_client", f"CIMD metadata endpoint returned HTTP {status_code}")
    if len(body) > MAX_CIMD_RESPONSE_BYTES:
        raise CimdError("invalid_client", "CIMD metadata response exceeds 64 KiB limit")

    raw_ctype = _header_value(headers, "content-type")
    media_type = raw_ctype.split(";", 1)[0].strip().lower()
    if media_type != "application/json" and not media_type.endswith("+json"):
        raise CimdError("invalid_client", "CIMD metadata response must have a JSON Content-Type")

    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CimdError("invalid_client", "CIMD metadata response is not valid UTF-8 JSON") from exc

    if not isinstance(payload, dict):
        raise CimdError("invalid_client", "CIMD metadata document must be a JSON object")
    if payload.get("client_id") != client_id:
        raise CimdError("invalid_client", "CIMD metadata client_id does not match request client_id")

    raw_redirects = payload.get("redirect_uris")
    if not isinstance(raw_redirects, list) or not raw_redirects or len(raw_redirects) > CIMD_MAX_REDIRECT_URIS:
        raise CimdError("invalid_client", "CIMD metadata must provide 1 to 16 redirect_uris")
    redirect_uris: list[str] = []
    for item in raw_redirects:
        if not isinstance(item, str) or not _is_safe_redirect_uri(item):
            raise CimdError("invalid_client", "CIMD metadata contains an invalid redirect_uri")
        redirect_uris.append(item)

    raw_auth_method = payload.get("token_endpoint_auth_method")
    auth_method = "none" if raw_auth_method is None else raw_auth_method
    if not isinstance(auth_method, str) or not auth_method:
        raise CimdError("invalid_client", "CIMD metadata token_endpoint_auth_method must be a string")
    if auth_method in FORBIDDEN_SYMMETRIC_AUTH_METHODS:
        raise CimdError("invalid_client", "CIMD clients must not use symmetric shared-secret authentication")

    parsed_id = urlsplit(client_id)
    origin = f"{parsed_id.scheme}://{parsed_id.netloc}"
    client_name = _sanitize_client_name(payload.get("client_name"), client_id)
    return CimdClientMetadata(
        client_id=client_id,
        client_name=client_name,
        redirect_uris=tuple(redirect_uris),
        token_endpoint_auth_method=auth_method,
        origin=origin,
    )


def _check_positive_cache(client_id: str, now: float) -> CimdClientMetadata | None:
    with _CACHE_LOCK:
        entry = _POSITIVE_CACHE.get(client_id)
        if entry is None:
            return None
        if entry.expires_at <= now:
            _POSITIVE_CACHE.pop(client_id, None)
            return None
        _POSITIVE_CACHE.move_to_end(client_id)
        return entry.metadata


def _check_negative_cache(client_id: str, now: float) -> CimdError | None:
    with _CACHE_LOCK:
        entry = _NEGATIVE_CACHE.get(client_id)
        if entry is None:
            return None
        if entry.expires_at <= now:
            _NEGATIVE_CACHE.pop(client_id, None)
            return None
        _NEGATIVE_CACHE.move_to_end(client_id)
        return entry.error


def _record_positive_cache(client_id: str, metadata: CimdClientMetadata, ttl_seconds: int, now: float) -> None:
    with _CACHE_LOCK:
        _NEGATIVE_CACHE.pop(client_id, None)
        _POSITIVE_CACHE[client_id] = _PositiveCacheEntry(metadata=metadata, expires_at=now + float(ttl_seconds))
        _POSITIVE_CACHE.move_to_end(client_id)
        while len(_POSITIVE_CACHE) > CIMD_CACHE_MAX_ENTRIES:
            _POSITIVE_CACHE.popitem(last=False)


def _record_negative_cache(client_id: str, error: CimdError, now: float) -> None:
    with _CACHE_LOCK:
        _NEGATIVE_CACHE[client_id] = _NegativeCacheEntry(error=error, expires_at=now + CIMD_NEGATIVE_CACHE_TTL_SECONDS)
        _NEGATIVE_CACHE.move_to_end(client_id)
        while len(_NEGATIVE_CACHE) > CIMD_CACHE_MAX_ENTRIES:
            _NEGATIVE_CACHE.popitem(last=False)


def _enforce_fetch_rate_limit(client_ip: str, now: float) -> None:
    if not client_ip:
        return
    key = rate_limit_address_group(client_ip)
    cutoff = now - CIMD_RATE_LIMIT_WINDOW_SECONDS
    with _CACHE_LOCK:
        window = _FETCH_RATE_WINDOWS.get(key)
        if window is None:
            expired_keys = [k for k, w in _FETCH_RATE_WINDOWS.items() if not w or w[-1] <= cutoff]
            for k in expired_keys:
                del _FETCH_RATE_WINDOWS[k]
            while len(_FETCH_RATE_WINDOWS) >= CIMD_RATE_LIMIT_MAX_KEYS:
                _FETCH_RATE_WINDOWS.popitem(last=False)
            window = deque()
            _FETCH_RATE_WINDOWS[key] = window
        else:
            _FETCH_RATE_WINDOWS.move_to_end(key)
        while window and window[0] <= cutoff:
            window.popleft()
        if len(window) >= CIMD_RATE_LIMIT_MAX_FETCHES:
            raise CimdError("invalid_client", "Too many uncached CIMD metadata fetches from client IP", status_code=429)
        window.append(now)


async def fetch_cimd_metadata(
    client_id: str,
    *,
    client_ip: str = "",
    allow_http_for_tests: bool = False,
    fetcher: CimdFetcher | None = None,
) -> CimdClientMetadata:
    """Validate a CIMD client_id, fetch and verify its metadata document, and cache the result."""
    validated_id = validate_cimd_url(client_id, allow_http_for_tests=allow_http_for_tests)
    now = time.monotonic()

    cached = _check_positive_cache(validated_id, now)
    if cached is not None:
        return cached

    neg_err = _check_negative_cache(validated_id, now)
    if neg_err is not None:
        raise neg_err

    _enforce_fetch_rate_limit(client_ip, now)

    global _ACTIVE_UNCACHED_FETCHES
    with _CACHE_LOCK:
        if _ACTIVE_UNCACHED_FETCHES >= CIMD_MAX_CONCURRENT_FETCHES:
            raise CimdError("invalid_client", "Too many concurrent CIMD metadata fetches", status_code=429)
        _ACTIVE_UNCACHED_FETCHES += 1

    try:
        if fetcher is not None:
            status_code, resp_headers, body = await fetcher(validated_id)
        else:
            status_code, resp_headers, body = await _default_ssrf_safe_fetch(validated_id)
        metadata = _validate_cimd_response(validated_id, status_code, resp_headers, body)
    except CimdError as exc:
        if exc.status_code != 429:
            _record_negative_cache(validated_id, exc, time.monotonic())
        raise
    except Exception as exc:
        err = CimdError("invalid_client", f"Failed to load CIMD metadata: {type(exc).__name__}")
        _record_negative_cache(validated_id, err, time.monotonic())
        raise err from exc
    finally:
        with _CACHE_LOCK:
            _ACTIVE_UNCACHED_FETCHES = max(0, _ACTIVE_UNCACHED_FETCHES - 1)

    ttl_seconds = _parse_cache_ttl(resp_headers)
    _record_positive_cache(validated_id, metadata, ttl_seconds, time.monotonic())
    return metadata
