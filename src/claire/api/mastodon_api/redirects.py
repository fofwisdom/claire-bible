"""Redirect addresses of an application of the Mastodon-compatible client API (unit ``FNU5``).

An MCP client can use only ``https`` and loopback ``http`` (``oauth_cimd._is_safe_redirect_uri``). A client application on a telephone or a desktop gets the authorization code through an address with an own scheme of the application (RFC 8252 Section 7.1, for example ``app-name://callback``), so an application of this API can register such an address too. The match of a request with a registered address is exact for these addresses.
"""

from __future__ import annotations

import re
from urllib.parse import urlsplit

from ..oauth_cimd import DANGEROUS_REDIRECT_SCHEMES, _is_safe_redirect_uri, _redirect_uri_matches

__all__ = ["MAX_REDIRECT_URI_LENGTH", "OOB_REDIRECT_URI", "form_action_source", "is_application_redirect_uri", "redirect_uri_registered"]

MAX_REDIRECT_URI_LENGTH = 2048
# The documented address of the Mastodon API for a client without a redirect: the server shows the code, and the person copies it.
OOB_REDIRECT_URI = "urn:ietf:wg:oauth:2.0:oob"
_SCHEME_RE = re.compile(r"^[a-z][a-z0-9+.\-]*$")
# Known schemes that a browser or an operating system handles itself, or that start another program with data. An application cannot register them as its own scheme. The list cannot be complete (each program can register a scheme on a device): for a scheme that is not in it, the person sees the name of the application and the full redirect address on the consent page, and the browser asks before it opens another program.
_RESERVED_SCHEMES = DANGEROUS_REDIRECT_SCHEMES | frozenset({
    "http", "https", "ws", "wss", "ftp", "ftps", "sftp", "ssh", "smb", "nfs", "telnet", "ldap", "ldaps", "gopher", "news", "nntp", "irc", "ircs", "mailto", "tel", "sms", "mms", "sip", "sips", "callto", "facetime", "facetime-audio", "skype", "xmpp", "webcal", "geo", "maps", "magnet",
    "intent", "content", "android-app", "market", "itms", "itms-apps", "itms-services", "chrome", "chrome-extension", "moz-extension", "edge", "microsoft-edge", "view-source", "resource", "jar", "urn", "cid", "mid", "ws-discovery",
    "ms-settings", "ms-msdt", "ms-officecmd", "ms-excel", "ms-word", "ms-powerpoint", "ms-access", "ms-search", "search-ms", "ms-appinstaller", "ms-store", "ms-windows-store", "shell", "vscode", "vscode-insiders", "x-apple-reminder", "x-web-search", "prefs", "app-settings",
})


def _own_scheme(uri: str) -> str | None:
    """The scheme of an address with an own scheme of an application, or ``None`` when the address is not one."""
    if not isinstance(uri, str) or not uri or len(uri) > MAX_REDIRECT_URI_LENGTH or uri != uri.strip():
        return None
    if any(ord(ch) <= 0x20 or ord(ch) >= 0x7F for ch in uri) or "#" in uri or "\\" in uri:
        return None
    try:
        parsed = urlsplit(uri)
    except ValueError:
        return None
    scheme = parsed.scheme.lower()
    if not _SCHEME_RE.match(scheme) or scheme in _RESERVED_SCHEMES:
        return None
    if parsed.username is not None or parsed.password is not None:
        return None
    return scheme


def is_application_redirect_uri(uri: str) -> bool:
    """True for an address that an application can register: ``https``, loopback ``http``, an address with an own scheme, or ``OOB_REDIRECT_URI``."""
    if uri == OOB_REDIRECT_URI:
        return True
    if isinstance(uri, str) and len(uri) <= MAX_REDIRECT_URI_LENGTH and _is_safe_redirect_uri(uri):
        return True
    return _own_scheme(uri) is not None


def redirect_uri_registered(registered: tuple[str, ...] | list[str], requested: str) -> bool:
    """True when ``requested`` is an address that the application registered. ``https`` and loopback ``http`` use the rule of the MCP clients (exact, or a loopback address with a free port); each other address must be the same string."""
    if not is_application_redirect_uri(requested):
        return False
    if requested in registered:
        return True
    return any(_redirect_uri_matches(entry, requested) for entry in registered)


def form_action_source(redirect_uri: str) -> str | None:
    """The CSP ``form-action`` source that lets the consent form go to an address with an own scheme (a browser applies ``form-action`` to each redirect after a form submission), or ``None`` for each other address."""
    scheme = _own_scheme(redirect_uri)
    return None if scheme is None else f"{scheme}:"
