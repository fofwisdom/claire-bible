"""Scope names and the token audience of the Mastodon-compatible client API (FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md unit ``FNU5``).

The names and their order of inclusion are those of the documentation of the Mastodon API (https://docs.joinmastodon.org/api/oauth-scopes/): ``read`` and ``write`` include their ``read:*`` and ``write:*`` scopes, ``follow`` includes the block, follow, and mute scopes, and ``profile`` permits only the read of the own account. The ``admin:*`` scopes are not available: no route of that API is an administration route here.

This module imports nothing from the routes, so that ``oauth.py`` and the store can use it.
"""

from __future__ import annotations

__all__ = ["DEFAULT_SCOPE", "MastodonScopeError", "allows", "api_resource", "covered_by", "parse_scope"]

_READ = ("accounts", "blocks", "bookmarks", "favourites", "filters", "follows", "lists", "mutes", "notifications", "search", "statuses")
_WRITE = ("accounts", "blocks", "bookmarks", "conversations", "favourites", "filters", "follows", "lists", "media", "mutes", "notifications", "reports", "statuses")
_FOLLOW = frozenset({"read:blocks", "write:blocks", "read:follows", "write:follows", "read:mutes", "write:mutes"})
_TOP = ("read", "write", "follow", "push", "profile")
# The canonical order of a stored scope string.
_ORDER = (*_TOP, *(f"read:{name}" for name in _READ), *(f"write:{name}" for name in _WRITE))
_KNOWN = frozenset(_ORDER)
# The scope of a request without one (documentation of ``POST /api/v1/apps`` and of ``GET /oauth/authorize``).
DEFAULT_SCOPE = "read"
_MAX_SCOPE_LENGTH = 1024


class MastodonScopeError(ValueError):
    """A scope string with a name that this API does not have."""


def api_resource(public_origin: str) -> str:
    """The audience (RFC 8707 resource) of a token of the Mastodon-compatible client API of this server. It is an identifier, not an address of a route: the MCP resource is ``{origin}/mcp``, and a token of one audience is not valid for the other."""
    return f"{public_origin.rstrip('/')}/api/mastodon"


def parse_scope(raw: str | None) -> str:
    """Check a scope string and return it in the canonical order, without repeated names. An empty string gives ``DEFAULT_SCOPE``. The separator is a space (a ``+`` of a query is a space after decoding)."""
    text = str(raw or "")
    if len(text) > _MAX_SCOPE_LENGTH:
        raise MastodonScopeError("Scope string is too long")
    names = set(text.split())
    if not names:
        return DEFAULT_SCOPE
    unknown = sorted(names - _KNOWN)
    if unknown:
        raise MastodonScopeError(f"Unsupported scope: {unknown[0][:64]}")
    return " ".join(name for name in _ORDER if name in names)


def _includes(granted: str, needed: str) -> bool:
    """True when the one scope ``granted`` includes the one scope ``needed``."""
    if granted == needed:
        return True
    if granted in ("read", "write"):
        return needed.startswith(f"{granted}:")
    if granted == "follow":
        return needed in _FOLLOW
    return False


def allows(granted_scope: str, needed: str) -> bool:
    """True when a token with ``granted_scope`` can use a route that needs the scope ``needed`` (one name, for example ``read:statuses``)."""
    return any(_includes(granted, needed) for granted in granted_scope.split())


def covered_by(requested_scope: str, registered_scope: str) -> bool:
    """True when each scope of ``requested_scope`` is in the scopes that the application registered, or is included in one of them."""
    return all(allows(registered_scope, name) for name in requested_scope.split())
