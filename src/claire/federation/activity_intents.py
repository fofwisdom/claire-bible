"""Activity Intents of the home server of a visitor (FEP-3b86; USER_HOME_ACTIVITYPUB_DESIGN.md Section 5.8).

A visitor without an account of this server gives a Fediverse ID. ``lookup`` reads the WebFinger document of that ID and gives the URI templates that the home server publishes: the intents (``https://w3id.org/fep/3b86/<Name>``) and the older subscribe template (``http://ostatus.org/schema/1.0/subscribe``). The page fills a template with the address of the post and opens it: the home server of the visitor does the sign-in and the activity.

The request uses the guarded HTTP client (the private network policy applies to the first request and to each redirect). A template is used only when it is ``https`` and its host is a DNS name that is not a local name (FEP-3b86 Section 6.3); the client treats each other template as absent.
"""

from __future__ import annotations

import ipaddress
import re
import time
import urllib.parse
from collections.abc import Callable
from typing import Any

__all__ = ["INTENT_NAMES", "IntentLookupError", "fetch_via_sidecar", "lookup", "parse_account", "templates_of"]

INTENT_PREFIX = "https://w3id.org/fep/3b86/"
SUBSCRIBE_REL = "http://ostatus.org/schema/1.0/subscribe"
# The intents that the pages of Claire use: the like, the boost, the reply (``Create`` with ``inReplyTo``), the view of an object on the home server, and the follow.
INTENT_NAMES = ("Like", "Announce", "Create", "Object", "Follow")
MAX_DOCUMENT_BYTES = 256 * 1024
LOOKUP_TIMEOUT_SECONDS = 6.0
CACHE_SECONDS = 600.0
_CACHE_MAX = 512
_MAX_TEMPLATE = 2048
_USER = re.compile(r"^[A-Za-z0-9_.~!$&'()*+,;=-]{1,64}$")
_HOST = re.compile(r"^(?=.{1,253}$)([A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?(:\d{1,5})?$")
_LOCAL_SUFFIXES = (".local", ".localhost", ".internal", ".lan", ".home", ".test", ".invalid", ".example")

Fetch = Callable[[str], bytes]
_cache: dict[str, tuple[float, dict[str, Any]]] = {}


class IntentLookupError(Exception):
    """The lookup gave no document. ``code``: ``invalid_account`` or ``account_not_found``."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def parse_account(value: Any) -> tuple[str, str] | None:
    """The user and the host of a Fediverse ID (``@user@host``, ``user@host``, or ``acct:user@host``), the host in lower case, or ``None``."""
    if not isinstance(value, str) or len(value) > 320:
        return None
    text = value.strip()
    if text.lower().startswith("acct:"):
        text = text[5:]
    text = text.removeprefix("@")
    user, sep, host = text.rpartition("@")
    if not sep or not _USER.match(user) or not _HOST.match(host):
        return None
    return user, host.lower()


def _safe_template(template: Any) -> str | None:
    """The template when the address that it makes is ``https`` on a public DNS name (FEP-3b86 Section 6.3), else ``None``."""
    if not isinstance(template, str) or not template or len(template) > _MAX_TEMPLATE or any(ord(ch) < 0x21 or ord(ch) == 0x7F for ch in template):
        return None
    try:
        # The variables are not in the scheme or the host: an expression there makes the template unsafe.
        parsed = urllib.parse.urlsplit(template)
        host = parsed.hostname
    except ValueError:
        return None
    if parsed.scheme != "https" or not host or "{" in parsed.netloc or "}" in parsed.netloc or parsed.username is not None:
        return None
    try:
        ipaddress.ip_address(host)
        return None
    except ValueError:
        pass
    host = host.lower()
    if "." not in host or host == "localhost" or host.endswith(_LOCAL_SUFFIXES):
        return None
    return template


def templates_of(document: Any) -> dict[str, Any]:
    """The usable templates of a WebFinger document: ``intents`` (name to template, the names of ``INTENT_NAMES`` only) and ``subscribe`` (the older template with ``{uri}``, or ``None``). Each link needs ``rel`` and ``template``; other properties are ignored."""
    intents: dict[str, str] = {}
    subscribe: str | None = None
    links = document.get("links") if isinstance(document, dict) else None
    for link in links if isinstance(links, list) else []:
        if not isinstance(link, dict) or not isinstance(link.get("rel"), str):
            continue
        template = _safe_template(link.get("template"))
        if template is None:
            continue
        rel = link["rel"]
        if rel == SUBSCRIBE_REL:
            subscribe = subscribe or template
        elif rel.startswith(INTENT_PREFIX) and rel[len(INTENT_PREFIX):] in INTENT_NAMES:
            intents.setdefault(rel[len(INTENT_PREFIX):], template)
    return {"intents": intents, "subscribe": subscribe}


def _fetch(url: str) -> bytes:
    import httpx

    from ..ingest.fetchers.base import FetchError
    from ..ingest.fetchers.http import guarded_client

    try:
        with guarded_client(follow_redirects=True, max_redirects=3, timeout=LOOKUP_TIMEOUT_SECONDS, headers={"Accept": "application/jrd+json, application/json", "User-Agent": "Claire (WebFinger)"}) as client:
            with client.stream("GET", url) as response:
                if response.status_code != 200:
                    raise IntentLookupError("account_not_found")
                body = b""
                for chunk in response.iter_bytes():
                    body += chunk
                    if len(body) > MAX_DOCUMENT_BYTES:
                        raise IntentLookupError("account_not_found")
                return body
    except (FetchError, httpx.HTTPError) as exc:
        raise IntentLookupError("account_not_found") from exc


def fetch_via_sidecar(url_or_resource: str, *, sidecar_url: str, service_key: bytes, now: float | None = None) -> bytes:
    """Resolve one WebFinger JRD document through the Fedify sidecar (``ctx.lookupWebFinger``) over HMAC-signed ``GET /internal/webfinger``."""
    import httpx

    from ..api import federation_internal

    resource = url_or_resource
    if url_or_resource.startswith(("http://", "https://")):
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(url_or_resource).query)
        values = query.get("resource")
        if not values:
            raise IntentLookupError("account_not_found")
        resource = values[0]
    target = f"/internal/webfinger?resource={urllib.parse.quote(resource, safe='')}"
    timestamp = str(int(time.time() if now is None else now))
    signature = federation_internal.sign_request(service_key, "GET", target, timestamp, b"")
    headers = {federation_internal.TIMESTAMP_HEADER: timestamp, federation_internal.SIGNATURE_HEADER: signature}
    url = f"{sidecar_url.rstrip('/')}{target}"
    try:
        with httpx.Client(timeout=LOOKUP_TIMEOUT_SECONDS, follow_redirects=False) as client:
            with client.stream("GET", url, headers=headers) as response:
                if response.status_code != 200:
                    raise IntentLookupError("account_not_found")
                body = b""
                for chunk in response.iter_bytes():
                    body += chunk
                    if len(body) > MAX_DOCUMENT_BYTES:
                        raise IntentLookupError("account_not_found")
                return body
    except httpx.HTTPError as exc:
        raise IntentLookupError("account_not_found") from exc


def lookup(account: Any, *, fetch: Fetch | None = None, now: float | None = None) -> dict[str, Any]:
    """The templates of the home server of ``account``: ``{"account", "host", "intents", "subscribe"}``. Raises ``IntentLookupError``. An answer stays in the memory of the process for ``CACHE_SECONDS``."""
    import json

    parsed = parse_account(account)
    if parsed is None:
        raise IntentLookupError("invalid_account")
    user, host = parsed
    key = f"{user}@{host}"
    current = time.time() if now is None else now
    cached = _cache.get(key)
    if cached is not None and current - cached[0] < CACHE_SECONDS:
        return cached[1]
    url = f"https://{host}/.well-known/webfinger?resource={urllib.parse.quote(f'acct:{key}', safe='')}"
    try:
        document = json.loads((fetch or _fetch)(url))
    except ValueError as exc:
        raise IntentLookupError("account_not_found") from exc
    result = {"account": f"@{key}", "host": host, **templates_of(document)}
    if len(_cache) >= _CACHE_MAX:
        _cache.clear()
    _cache[key] = (current, result)
    return result
