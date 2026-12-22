"""Internal federation API: listener, sub-application, service key, and signed requests.

Current behavior: ``docs/implementation/FEDERATION.md`` (unit FP1-1).

- The ``api`` process opens a second listener on a Unix domain socket (``data/run/federation.sock``, mode 0660).
- ``ListenerRouter`` selects the internal sub-application from the listener that accepted the connection (ASGI ``scope["server"]``). It does not read the ``Host`` header.
- The internal sub-application has its own route table. It does not use ``ROUTE_POLICY`` and it does not read a ``Principal`` credential.
- Each request must have a timestamp header, a nonce header, and a signature header. The signature is HMAC-SHA256 with the service key of the channel (``data/auth/fedify_service.key`` for the sidecar).

Signature input (UTF-8, lines divided by ``\\n``)::

    {audience}\\n{METHOD}\\n{request target}\\n{timestamp}\\n{nonce}\\n{SHA-256 of the body, lowercase hex}

The audience is the label of the channel and the direction (``AUDIENCE_*``): a request that is signed for one channel or direction is not valid on another one, also when the two channels use the same key. The request target is the path as sent on the wire. If the request has a query string, the target also contains ``?`` and the query string. The timestamp is Unix time in seconds as decimal digits. The nonce is 16 random bytes as 32 lowercase hex digits; the verifier refuses a nonce that it accepted before while the timestamp of that request is fresh (``NonceCache``). The signature header value is lowercase hex.

Each channel has its own key file: ``fedify_service.key`` (sidecar and Claire, both directions), ``media_service.key`` (Claire to the media daemon), ``bot_service.key`` (bot runner to the internal bot API). ``claire migrate`` makes each file if it does not exist.

The other direction (``FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md`` ``FN6``): Claire asks the sidecar for a lookup that Fedify makes (``GET /internal/webfinger``, ``GET /internal/lookup``). ``sidecar_endpoint`` gives the address and the key, and ``sidecar_get`` sends the request with the same signature. Each caller of the sidecar uses these two functions.
"""

from __future__ import annotations

import hashlib
import heapq
import hmac
import logging
import os
import re
import secrets
import socket
import stat
import threading
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, Literal
from urllib.parse import unquote, urlencode, urlsplit

from starlette.applications import Starlette
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import BaseRoute, Mount
from starlette.types import ASGIApp, Message, Receive, Scope, Send

__all__ = [
    "AUDIENCE_BOT_API",
    "AUDIENCE_FEDERATION_API",
    "AUDIENCE_FEDIFY_INTERNAL",
    "AUDIENCE_MEDIA_DAEMON",
    "INTERNAL_PREFIX",
    "MAX_BODY_BYTES",
    "MAX_NONCE_CACHE_ENTRIES",
    "MAX_REQUEST_AGE_SECONDS",
    "NONCE_HEADER",
    "SERVICE_KEY_BYTES",
    "SIGNATURE_HEADER",
    "TIMESTAMP_HEADER",
    "ListenerRouter",
    "NonceCache",
    "ServiceKeyError",
    "SidecarUnavailable",
    "SignedRequestMiddleware",
    "create_internal_federation_app",
    "ensure_service_key",
    "federation_socket_path",
    "load_service_key",
    "media_service_key_path",
    "new_nonce",
    "open_federation_socket",
    "remote_body_translation",
    "service_key_path",
    "SIDECAR_WAKE_PATH",
    "sidecar_endpoint",
    "sidecar_get",
    "sidecar_post",
    "sign_request",
    "signed_headers",
    "trigger_sidecar_wake",
    "wake_sidecar",
]

INTERNAL_PREFIX = "/internal/federation/v1"
SIDECAR_WAKE_PATH = "/internal/wake"
TIMESTAMP_HEADER = "x-claire-timestamp"
SIGNATURE_HEADER = "x-claire-signature"
NONCE_HEADER = "x-claire-nonce"
MAX_REQUEST_AGE_SECONDS = 60
# The verifier keeps each accepted nonce until the timestamp of its request is stale. A verifier with this number of fresh nonces refuses new requests (503) until some nonces are stale.
MAX_NONCE_CACHE_ENTRIES = 100_000
MAX_BODY_BYTES = 1024 * 1024
SERVICE_KEY_BYTES = 32
SOCKET_MODE = 0o660
_NONCE_RE = re.compile(r"[0-9a-f]{32}")

# Audience labels: one for each channel and direction. The signature input starts with the label.
AUDIENCE_FEDERATION_API = "claire-federation-api"  # sidecar -> Claire internal federation API
AUDIENCE_FEDIFY_INTERNAL = "fedify-internal"  # Claire -> sidecar /internal/*
AUDIENCE_MEDIA_DAEMON = "claire-media-daemon"  # Claire -> media daemon
AUDIENCE_BOT_API = "claire-bot-api"  # bot runner -> Claire internal bot API

_log = logging.getLogger("claire.federation.internal")


class ServiceKeyError(Exception):
    """The service key file is absent or is not valid."""


class SidecarUnavailable(Exception):
    """The sidecar gave no complete answer: no connection, a time limit, or a body that is larger than the limit."""


# --- Paths -------------------------------------------------------------------


def federation_socket_path(data_dir: str | Path) -> Path:
    """Absolute path of the internal listener socket. The listener and ``ListenerRouter`` must use the same value."""
    return Path(os.path.abspath(Path(data_dir) / "run" / "federation.sock"))


def service_key_path(data_dir: str | Path) -> Path:
    """Key of the channel between Claire and the Fedify sidecar (both directions)."""
    return Path(data_dir) / "auth" / "fedify_service.key"


def media_service_key_path(data_dir: str | Path) -> Path:
    """Key of the channel from Claire to the media daemon. The media container mounts only this key."""
    return Path(data_dir) / "auth" / "media_service.key"


# --- Service key -------------------------------------------------------------


def ensure_service_key(path: Path) -> bool:
    """Make the service key file if it does not exist. Return ``True`` when this call made the file.

    An existing file is not changed, but its mode is set to 0600.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        os.chmod(path, 0o600)
        load_service_key(path)
        return False
    with open(fd, "wb") as f:
        f.write(secrets.token_bytes(SERVICE_KEY_BYTES))
    os.chmod(path, 0o600)
    return True


def load_service_key(path: Path) -> bytes:
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise ServiceKeyError(f"service key file is not readable: {path}") from exc
    if len(raw) != SERVICE_KEY_BYTES:
        raise ServiceKeyError(f"service key file must contain {SERVICE_KEY_BYTES} bytes: {path}")
    return raw


# --- Signature ---------------------------------------------------------------


def new_nonce() -> str:
    """Return a new nonce: 16 random bytes as 32 lowercase hex digits."""
    return secrets.token_hex(16)


def sign_request(key: bytes, method: str, target: str, timestamp: str, body: bytes, *, audience: str, nonce: str) -> str:
    """Return the signature header value for one request to the channel ``audience``."""
    message = "\n".join((audience, method.upper(), target, timestamp, nonce, hashlib.sha256(body).hexdigest()))
    return hmac.new(key, message.encode("utf-8"), hashlib.sha256).hexdigest()


def signed_headers(key: bytes, method: str, target: str, body: bytes, *, audience: str, now: float | None = None) -> dict[str, str]:
    """Return the timestamp, nonce, and signature headers for one request to the channel ``audience``. Each call makes a new nonce."""
    timestamp = str(int(time.time() if now is None else now))
    nonce = new_nonce()
    return {TIMESTAMP_HEADER: timestamp, NONCE_HEADER: nonce, SIGNATURE_HEADER: sign_request(key, method, target, timestamp, body, audience=audience, nonce=nonce)}


class NonceCache:
    """The nonces of the accepted requests of one verifier, each until the timestamp of its request is stale.

    A request with timestamp ``t`` is fresh while ``now <= t + max_age``. After that time the timestamp check refuses a replay, so the cache can forget the nonce.
    """

    def __init__(self, *, max_age_seconds: int = MAX_REQUEST_AGE_SECONDS, capacity: int = MAX_NONCE_CACHE_ENTRIES) -> None:
        self._max_age = max_age_seconds
        self._capacity = capacity
        self._expiry: dict[str, int] = {}
        self._heap: list[tuple[int, str]] = []
        self._lock = threading.Lock()

    def __len__(self) -> int:
        return len(self._expiry)

    def accept(self, nonce: str, timestamp: int, now: float) -> Literal["accepted", "replayed", "full"]:
        """Record ``nonce``. Return ``replayed`` when the cache has the nonce, and ``full`` when the cache has no space."""
        with self._lock:
            while self._heap and self._heap[0][0] < now:
                _expiry, old = heapq.heappop(self._heap)
                if self._expiry.get(old, -1) < now:
                    self._expiry.pop(old, None)
            if nonce in self._expiry:
                return "replayed"
            if len(self._expiry) >= self._capacity:
                return "full"
            expiry = timestamp + self._max_age
            self._expiry[nonce] = expiry
            heapq.heappush(self._heap, (expiry, nonce))
            return "accepted"


# --- Requests of Claire to the sidecar ---------------------------------------


def sidecar_endpoint(data_dir: str | Path) -> tuple[str, bytes] | None:
    """The address of the Fedify sidecar (``CLAIRE_FEDIFY_URL``) and the service key, or ``None`` when this process has no address or no key file."""
    sidecar_url = os.environ.get("CLAIRE_FEDIFY_URL", "").strip()
    key_path = service_key_path(data_dir)
    if not sidecar_url or not key_path.is_file():
        return None
    return sidecar_url, load_service_key(key_path)


def sidecar_get(target: str, *, sidecar_url: str, service_key: bytes, timeout: float, max_bytes: int, now: float | None = None) -> tuple[int, bytes]:
    """Send one signed ``GET`` to the Fedify sidecar. ``target`` is the path with the query string. Return the status and the body; the body of a status other than 200 is not read (empty). Raise ``SidecarUnavailable``."""
    import httpx

    headers = signed_headers(service_key, "GET", target, b"", audience=AUDIENCE_FEDIFY_INTERNAL, now=now)
    try:
        with httpx.Client(timeout=timeout, follow_redirects=False) as client:
            with client.stream("GET", f"{sidecar_url.rstrip('/')}{target}", headers=headers) as response:
                if response.status_code != 200:
                    return response.status_code, b""
                body = b""
                for chunk in response.iter_bytes():
                    body += chunk
                    if len(body) > max_bytes:
                        raise SidecarUnavailable("the answer of the sidecar is too large")
                return 200, body
    except httpx.HTTPError as exc:
        raise SidecarUnavailable(str(exc)) from exc


def sidecar_post(target: str, body: bytes = b"", *, sidecar_url: str, service_key: bytes, timeout: float = 1.5, now: float | None = None) -> int:
    """Send one signed ``POST`` to the Fedify sidecar and return the HTTP status code. Raise ``SidecarUnavailable`` on transport failure."""
    import httpx

    headers = signed_headers(service_key, "POST", target, body, audience=AUDIENCE_FEDIFY_INTERNAL, now=now)
    try:
        with httpx.Client(timeout=timeout, follow_redirects=False) as client:
            response = client.post(f"{sidecar_url.rstrip('/')}{target}", headers=headers, content=body)
            return response.status_code
    except httpx.HTTPError as exc:
        raise SidecarUnavailable(str(exc)) from exc


def wake_sidecar(data_dir: str | Path | None, *, timeout: float = 1.5) -> bool:
    """Ask the Fedify sidecar to poll outbound tasks immediately via signed ``POST /internal/wake``."""
    if data_dir is None:
        return False
    try:
        endpoint = sidecar_endpoint(data_dir)
    except ServiceKeyError:
        return False
    if endpoint is None:
        return False
    try:
        status = sidecar_post(SIDECAR_WAKE_PATH, b"", sidecar_url=endpoint[0], service_key=endpoint[1], timeout=timeout)
        return 200 <= status < 300
    except Exception as exc:  # noqa: BLE001 - best-effort wakeup must not disrupt callers or unrelated httpx mocks
        _log.debug("sidecar wake skipped: %s: %s", type(exc).__name__, exc)
        return False


_wake_lock = threading.Lock()
_wake_running = False
_wake_pending_dir: Path | None = None


def _run_wake_loop() -> None:
    global _wake_running, _wake_pending_dir
    while True:
        with _wake_lock:
            target_dir = _wake_pending_dir
            _wake_pending_dir = None
            if target_dir is None:
                _wake_running = False
                return
        wake_sidecar(target_dir)


def trigger_sidecar_wake(data_dir: str | Path | None) -> None:
    """Schedule a non-blocking, coalesced ``POST /internal/wake`` call to the sidecar."""
    global _wake_running, _wake_pending_dir
    if data_dir is None or not os.environ.get("CLAIRE_FEDIFY_URL", "").strip():
        return
    resolved = Path(data_dir)
    with _wake_lock:
        _wake_pending_dir = resolved
        if _wake_running:
            return
        _wake_running = True
    threading.Thread(target=_run_wake_loop, name="claire-sidecar-wake", daemon=True).start()


def remote_body_translation(
    body_iri: str,
    lang: str,
    *,
    data_dir: str | Path | None = None,
    sidecar_url: str | None = None,
    service_key: bytes | None = None,
    timeout: float = 10.0,
    max_bytes: int = 2 * 1024 * 1024,
    now: float | None = None,
) -> dict[str, Any] | None:
    """Ask the Fedify sidecar to fetch a translated rendition body via signed ``GET /internal/remote-body-translation``."""
    import json

    if sidecar_url is None or service_key is None:
        if data_dir is None:
            return None
        endpoint = sidecar_endpoint(data_dir)
        if endpoint is None:
            return None
        sidecar_url, service_key = endpoint
    target = f"/internal/remote-body-translation?{urlencode({'body_iri': body_iri, 'lang': lang})}"
    try:
        status, body = sidecar_get(target, sidecar_url=sidecar_url, service_key=service_key, timeout=timeout, max_bytes=max_bytes, now=now)
    except SidecarUnavailable:
        return None
    if status != 200 or not body:
        return None
    try:
        parsed = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _request_target(scope: Scope) -> str:
    raw_path = scope.get("raw_path")
    path = raw_path.decode("latin-1") if isinstance(raw_path, (bytes, bytearray)) else str(scope.get("path", ""))
    query = scope.get("query_string") or b""
    return f"{path}?{query.decode('latin-1')}" if query else path


def _origin_form(scope: Scope) -> Scope:
    """Return a scope whose path is in origin form.

    A client that uses the Unix socket as an HTTP proxy (the Deno HTTP client of the sidecar) sends the absolute form: ``GET http://claire.internal/internal/...``. The authority has no function here, because the listener selects this sub-application. The signature and the route table use the path only.
    """
    path = str(scope.get("path", ""))
    if not path.lower().startswith(("http://", "https://")):
        return scope
    parts = urlsplit(path)
    fixed = dict(scope)
    fixed["path"] = unquote(parts.path) or "/"
    fixed["raw_path"] = (parts.path or "/").encode("latin-1")
    return fixed


def _header(scope: Scope, name: str) -> str | None:
    """Return the value of a header that occurs one time. A header that occurs more than one time is not valid."""
    wanted = name.encode("latin-1")
    values = [value for key, value in scope.get("headers") or () if key.lower() == wanted]
    if len(values) != 1:
        return None
    return values[0].decode("latin-1")


def _error(status: int, code: str) -> JSONResponse:
    return JSONResponse({"error": code}, status_code=status, headers={"Cache-Control": "no-store"})


class SignedRequestMiddleware:
    """Refuse a request that has no valid service signature for ``audience``, or whose nonce was accepted before. The check occurs before routing."""

    def __init__(self, app: ASGIApp, key_path: Path, *, audience: str, now: Callable[[], float] = time.time) -> None:
        self.app = app
        self._key_path = key_path
        self._audience = audience
        self._now = now
        self._key: bytes | None = None
        self._nonces = NonceCache()

    def _load_key(self) -> bytes:
        if self._key is None:
            self._key = load_service_key(self._key_path)
        return self._key

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            if scope["type"] == "websocket":
                await send({"type": "websocket.close", "code": 1008})
            return
        scope = _origin_form(scope)
        try:
            key = self._load_key()
        except ServiceKeyError as exc:
            _log.error("internal federation request refused: %s", exc)
            await _error(503, "service_key_unavailable")(scope, receive, send)
            return

        timestamp = _header(scope, TIMESTAMP_HEADER)
        nonce = _header(scope, NONCE_HEADER)
        signature = _header(scope, SIGNATURE_HEADER)
        if timestamp is None or nonce is None or signature is None:
            await self._refuse(scope, receive, send, "missing_signature")
            return
        if not (timestamp.isascii() and timestamp.isdigit() and len(timestamp) <= 12):
            await self._refuse(scope, receive, send, "invalid_timestamp")
            return
        if not _NONCE_RE.fullmatch(nonce):
            await self._refuse(scope, receive, send, "invalid_nonce")
            return
        now = self._now()
        if abs(now - int(timestamp)) > MAX_REQUEST_AGE_SECONDS:
            await self._refuse(scope, receive, send, "stale_timestamp")
            return

        declared = _header(scope, "content-length")
        if declared is not None and declared.isascii() and declared.isdigit() and int(declared) > MAX_BODY_BYTES:
            await _error(413, "body_too_large")(scope, receive, send)
            return
        chunks: list[bytes] = []
        size = 0
        while True:
            message = await receive()
            if message["type"] != "http.request":
                return
            chunk = message.get("body", b"")
            size += len(chunk)
            if size > MAX_BODY_BYTES:
                await _error(413, "body_too_large")(scope, receive, send)
                return
            chunks.append(chunk)
            if not message.get("more_body", False):
                break
        body = b"".join(chunks)

        expected = sign_request(key, str(scope["method"]), _request_target(scope), timestamp, body, audience=self._audience, nonce=nonce)
        if not hmac.compare_digest(expected.encode("ascii"), signature.encode("latin-1")):
            await self._refuse(scope, receive, send, "invalid_signature")
            return
        # The nonce is recorded only after the signature is valid: only a holder of the key can fill the cache.
        verdict = self._nonces.accept(nonce, int(timestamp), now)
        if verdict == "replayed":
            await self._refuse(scope, receive, send, "replayed_nonce")
            return
        if verdict == "full":
            _log.error("internal request refused: the nonce cache is full (%s entries)", MAX_NONCE_CACHE_ENTRIES)
            await _error(503, "replay_cache_full")(scope, receive, send)
            return

        sent = False

        async def replay() -> Message:
            nonlocal sent
            if not sent:
                sent = True
                return {"type": "http.request", "body": body, "more_body": False}
            return await receive()

        await self.app(scope, replay, send)

    async def _refuse(self, scope: Scope, receive: Receive, send: Send, reason: str) -> None:
        _log.warning("internal federation request refused: %s %s (%s)", scope.get("method"), scope.get("path"), reason)
        # All signature failures have the same response body.
        await _error(401, "invalid_signature")(scope, receive, send)


# --- Sub-application ---------------------------------------------------------


async def _http_error(_request: Request, exc: Exception) -> JSONResponse:
    status = exc.status_code if isinstance(exc, HTTPException) else 500
    code = {404: "not_found", 405: "method_not_allowed"}.get(status, "error")
    return _error(status, code)


async def _server_error(_request: Request, exc: Exception) -> JSONResponse:
    _log.error("internal federation handler failed: %s", type(exc).__name__)
    return _error(500, "internal_error")


def create_internal_federation_app(
    settings: Any,
    *,
    routes: Sequence[BaseRoute] = (),
    now: Callable[[], float] = time.time,
) -> ASGIApp:
    """Make the internal sub-application.

    ``routes`` is the route table under ``INTERNAL_PREFIX``. The table is separate from ``ROUTE_POLICY``. A path that is not in the table returns 404 after the signature check.
    """
    app = Starlette(
        routes=[Mount(INTERNAL_PREFIX, routes=list(routes))],
        exception_handlers={HTTPException: _http_error, Exception: _server_error},
    )
    return SignedRequestMiddleware(app, service_key_path(settings.data_dir), audience=AUDIENCE_FEDERATION_API, now=now)


# --- Listener ----------------------------------------------------------------


class ListenerRouter:
    """Send a connection from the internal socket to the internal sub-application. Send all other connections to the public application.

    uvicorn sets ``scope["server"]`` to ``(socket path, None)`` for a Unix socket (FT7). A client cannot change this value.
    """

    def __init__(self, public: ASGIApp, internal: ASGIApp, socket_path: Path) -> None:
        self.app = public
        self.internal = internal
        self._socket_path = str(socket_path)

    def is_internal(self, scope: Scope) -> bool:
        server = scope.get("server")
        return isinstance(server, (tuple, list)) and len(server) == 2 and server[1] is None and server[0] == self._socket_path

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "lifespan" and self.is_internal(scope):
            await self.internal(scope, receive, send)
            return
        await self.app(scope, receive, send)


def open_federation_socket(path: Path) -> socket.socket:
    """Bind the internal listener socket with mode 0660. Remove a socket file that an earlier process left."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        if stat.S_ISSOCK(os.lstat(path).st_mode):
            os.unlink(path)
    except FileNotFoundError:
        pass
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    # The umask makes the mode correct at the time of the bind. No other thread runs at this time.
    previous = os.umask(0o777 & ~SOCKET_MODE)
    try:
        sock.bind(str(path))
    except OSError:
        sock.close()
        raise
    finally:
        os.umask(previous)
    os.chmod(path, SOCKET_MODE)
    sock.set_inheritable(True)
    return sock
