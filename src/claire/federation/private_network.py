"""Private network federation allowlist policy, storage, and SSRF evaluation (docs/design/PRIVATE_NETWORK_FEDERATION_DESIGN.md).

This module provides:
- FQDN normalization and validation (Section 3.1).
- Allowlist matching and blocked-subdomain parent lookup (Section 3.2).
- Exact 3-way IP classification and multi-record DNS evaluation (Sections 3.3 and 3.4).
- Persistent allowlist storage in ``claire.db`` ``server_settings`` (Section 4.1).
- Ephemeral blocked-subdomain ring-buffer storage in ``data/run/federation_private_blocked.json`` (Section 4.2).
- Media proxy address check with strict no-loopback and no-IMDS enforcement for admin entries (Section 8).

No database function in this module commits. The caller owns the transaction.
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
import socket
import sqlite3
import threading
import time
import unicodedata
import urllib.parse
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from ..ingest.fetchers.http import check_ip_safety

__all__ = [
    "IPClass",
    "PRIVATE_ALLOWLIST_KEY",
    "PRIVATE_ALLOWLIST_MAX_ENTRIES",
    "PRIVATE_ALLOWLIST_NOTE_MAX_LENGTH",
    "PRIVATE_BLOCKED_CONTEXTS",
    "PRIVATE_BLOCKED_FILE",
    "PRIVATE_BLOCKED_MAX",
    "PRIVATE_BLOCKED_SOURCES",
    "PRIVATE_BLOCKED_TTL_SECONDS",
    "HostEvaluation",
    "PrivateAllowlistEntry",
    "PrivateBlockedRecord",
    "PrivateHostError",
    "add_private_allowlist_entries",
    "check_media_address",
    "check_media_host_addresses",
    "classify_ip",
    "dismiss_private_blocked",
    "evaluate_host_addresses",
    "find_blocked_parent",
    "get_private_allowlist",
    "host_matches_allowlist",
    "is_loopback_ip",
    "is_own_host",
    "normalize_private_allowlist_host",
    "parse_discovery_target",
    "prune_allowed_blocked",
    "read_private_blocked",
    "record_private_blocked",
    "record_private_blocked_batch",
    "remove_private_allowlist_entry",
    "save_private_allowlist",
    "server_rules_private_allowlist",
    "update_private_allowlist_entry",
    "validate_note",
]

IPClass = Literal["strictly_prohibited", "permitted_private", "public"]
BlockedContext = Literal["fetch", "delivery", "webfinger", "key_fetch", "media_proxy"]
BlockedSource = Literal["sidecar", "media_proxy"]
Resolver = Callable[[str], set[str]]

PRIVATE_ALLOWLIST_KEY = "federation_private_allowlist"
PRIVATE_ALLOWLIST_MAX_ENTRIES = 100
PRIVATE_ALLOWLIST_NOTE_MAX_LENGTH = 200
PRIVATE_BLOCKED_FILE = Path("run") / "federation_private_blocked.json"
PRIVATE_BLOCKED_MAX = 50
PRIVATE_BLOCKED_TTL_SECONDS = 86400.0
PRIVATE_BLOCKED_CONTEXTS: tuple[str, ...] = ("fetch", "delivery", "webfinger", "key_fetch", "media_proxy")
PRIVATE_BLOCKED_SOURCES: tuple[str, ...] = ("sidecar", "media_proxy")

_MAX_HOST_LENGTH = 253
_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_FORBIDDEN_HOST_CHARS = frozenset("/?#:@[]*")
_CONTROL_CATEGORIES = frozenset({"Cc", "Cf", "Zl", "Zp"})
_ENTRY_KEYS = frozenset({"host", "include_subdomains", "note", "created_at", "created_by", "updated_at", "updated_by"})
_BLOCKED_LOCK = threading.Lock()

# Section 3.3 exact IPv4 CIDR policy.
_PERMITTED_PRIVATE_V4: tuple[ipaddress.IPv4Network, ...] = (
    ipaddress.IPv4Network("10.0.0.0/8"),
    ipaddress.IPv4Network("172.16.0.0/12"),
    ipaddress.IPv4Network("192.168.0.0/16"),
    ipaddress.IPv4Network("100.64.0.0/10"),
)
_STRICTLY_PROHIBITED_V4: tuple[ipaddress.IPv4Network, ...] = (
    ipaddress.IPv4Network("127.0.0.0/8"),
    ipaddress.IPv4Network("169.254.0.0/16"),
    ipaddress.IPv4Network("0.0.0.0/8"),
    ipaddress.IPv4Network("224.0.0.0/4"),
    ipaddress.IPv4Network("240.0.0.0/4"),
    ipaddress.IPv4Network("192.0.0.0/24"),
    ipaddress.IPv4Network("192.0.2.0/24"),
    ipaddress.IPv4Network("198.51.100.0/24"),
    ipaddress.IPv4Network("203.0.113.0/24"),
    ipaddress.IPv4Network("198.18.0.0/15"),
)

# Section 3.3 exact IPv6 CIDR policy.
_PERMITTED_PRIVATE_V6 = ipaddress.IPv6Network("fc00::/7")
_IPV6_GLOBAL_UNICAST = ipaddress.IPv6Network("2000::/3")
_STRICTLY_PROHIBITED_V6: tuple[ipaddress.IPv6Network, ...] = (
    ipaddress.IPv6Network("::1/128"),
    ipaddress.IPv6Network("::/128"),
    ipaddress.IPv6Network("fe80::/10"),
    ipaddress.IPv6Network("ff00::/8"),
    ipaddress.IPv6Network("100::/64"),
    ipaddress.IPv6Network("2001:db8::/32"),
    ipaddress.IPv6Network("2001:2::/48"),
    ipaddress.IPv6Network("fec0::/10"),
    ipaddress.IPv6Network("::/96"),
    ipaddress.IPv6Network("64:ff9b::/96"),
    ipaddress.IPv6Network("64:ff9b:1::/48"),
    ipaddress.IPv6Network("2002::/16"),
    ipaddress.IPv6Network("2001::/32"),
)
# Cloud metadata addresses inside permitted ranges (100.64.0.0/10, fc00::/7): Alibaba Cloud and AWS IMDS over IPv6. They are strictly prohibited.
_CLOUD_METADATA: tuple[ipaddress.IPv4Address | ipaddress.IPv6Address, ...] = (
    ipaddress.IPv4Address("100.100.100.200"),
    ipaddress.IPv6Address("fd00:ec2::254"),
)
_LOOPBACK_V4 = ipaddress.IPv4Network("127.0.0.0/8")
_LOOPBACK_V6 = ipaddress.IPv6Network("::1/128")


class PrivateHostError(ValueError):
    """Validation or policy error for a private allowlist host, note, or entry."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True, slots=True)
class PrivateAllowlistEntry:
    """One admin-configured private network allowlist entry."""

    host: str
    include_subdomains: bool = False
    note: str = ""
    created_at: float = 0.0
    created_by: int = 0
    updated_at: float = 0.0
    updated_by: int = 0


@dataclass(frozen=True, slots=True)
class PrivateBlockedRecord:
    """One blocked-subdomain notice stored in the ephemeral ring buffer."""

    host: str
    parent_host: str
    source: BlockedSource
    context: BlockedContext
    count: int
    first_seen_at: float
    last_seen_at: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "host": self.host,
            "parent_host": self.parent_host,
            "source": self.source,
            "context": self.context,
            "count": self.count,
            "first_seen_at": self.first_seen_at,
            "last_seen_at": self.last_seen_at,
        }


@dataclass(frozen=True, slots=True)
class HostEvaluation:
    """Result of evaluating DNS addresses for one host against the allowlist."""

    allowed: bool
    reason: Literal["dns_failure", "prohibited_ip", "blocked_private_host"] | None
    blocked_parent: PrivateAllowlistEntry | None = None


# --- FQDN normalization and matching (Sections 3.1 and 3.2) ------------------


def _has_control_char(text: str) -> bool:
    return any(ord(ch) < 32 or unicodedata.category(ch) in _CONTROL_CATEGORIES for ch in text)


def _is_ip_literal(value: str) -> bool:
    candidate = value[1:-1] if value.startswith("[") and value.endswith("]") else value
    if not candidate:
        return False
    try:
        ipaddress.ip_address(candidate)
    except ValueError:
        return False
    return True


def normalize_private_allowlist_host(raw: str) -> str:
    """Validate and normalize an allowlist FQDN to lowercase ASCII without a trailing dot.

    Raises ``PrivateHostError`` with code ``invalid_host`` or ``ip_literal_not_allowed``.
    """
    if not isinstance(raw, str):
        raise PrivateHostError("invalid_host", "Host must be a string")
    if _has_control_char(raw):
        raise PrivateHostError("invalid_host", "Host contains a control character")
    value = raw.strip().lower()
    if value.endswith("."):
        value = value[:-1]
    if not value:
        raise PrivateHostError("invalid_host", "Host is empty")
    if _is_ip_literal(value):
        raise PrivateHostError("ip_literal_not_allowed", "IP address literals are not allowed")
    if any(ch.isspace() or ch in _FORBIDDEN_HOST_CHARS for ch in value):
        raise PrivateHostError("invalid_host", "Host contains a forbidden character")
    if value.isascii() and value.isdigit():
        raise PrivateHostError("ip_literal_not_allowed", "Numeric IP literals are not allowed")
    try:
        ascii_host = value.encode("idna").decode("ascii").lower()
    except UnicodeError as exc:
        raise PrivateHostError("invalid_host", f"Host is not valid IDNA: {raw!r}") from exc
    if not ascii_host or len(ascii_host) > _MAX_HOST_LENGTH:
        raise PrivateHostError("invalid_host", "Host length is out of range")
    if _is_ip_literal(ascii_host):
        raise PrivateHostError("ip_literal_not_allowed", "IP address literals are not allowed")
    labels = ascii_host.split(".")
    if labels[-1].isascii() and labels[-1].isdigit():
        raise PrivateHostError("ip_literal_not_allowed", "Host with a numeric last label is not allowed")
    if len(labels) < 2:
        raise PrivateHostError("invalid_host", "Single-label host names are not allowed")
    if any(_LABEL_RE.fullmatch(label) is None for label in labels):
        raise PrivateHostError("invalid_host", "Host contains an invalid DNS label")
    if ascii_host == "localhost" or ascii_host.endswith(".localhost"):
        raise PrivateHostError("invalid_host", "localhost is not allowed")
    return ascii_host


def _normalize_own_host(raw: str | None) -> str | None:
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None
    if "://" in text:
        try:
            host = urllib.parse.urlsplit(text).hostname
        except ValueError:
            return None
    else:
        try:
            host = urllib.parse.urlsplit(f"https://{text}").hostname
        except ValueError:
            return None
    if not host:
        return None
    cleaned = host.strip().lower().removesuffix(".")
    if not cleaned:
        return None
    try:
        return cleaned.encode("idna").decode("ascii").lower()
    except UnicodeError:
        return cleaned


def is_own_host(host: str, *, include_subdomains: bool = False, own_hosts: Iterable[str | None] = ()) -> bool:
    """Return True when ``host`` matches an own server host or covers one via ``include_subdomains``."""
    target = host.strip().lower().removesuffix(".")
    if not target:
        return False
    for raw_own in own_hosts:
        own = _normalize_own_host(raw_own)
        if own is None:
            continue
        if target == own:
            return True
        if include_subdomains and own.endswith("." + target):
            return True
    return False


def validate_note(value: Any) -> str:
    """Validate and strip an allowlist entry note. Raises ``PrivateHostError("invalid_note", ...)``."""
    if not isinstance(value, str):
        raise PrivateHostError("invalid_note", "Note must be a string")
    if _has_control_char(value):
        raise PrivateHostError("invalid_note", "Note contains a control character")
    text = value.strip()
    if len(text) > PRIVATE_ALLOWLIST_NOTE_MAX_LENGTH:
        raise PrivateHostError("invalid_note", f"Note must be at most {PRIVATE_ALLOWLIST_NOTE_MAX_LENGTH} characters")
    return text


def parse_discovery_target(raw: str, *, own_hosts: Iterable[str | None] = ()) -> tuple[str, str]:
    """Parse a discovery target (FQDN or handle) and return ``(normalized_target, seed_host)``.

    Raises ``PrivateHostError`` with code ``invalid_target``, ``ip_literal_not_allowed``, or ``own_host_not_allowed``.
    """
    if not isinstance(raw, str):
        raise PrivateHostError("invalid_target", "Target must be a string")
    if _has_control_char(raw):
        raise PrivateHostError("invalid_target", "Target contains a control character")
    target = raw.strip()
    if not target or len(target) > 512 or any(ch.isspace() for ch in target):
        raise PrivateHostError("invalid_target", "Target is empty, too long, or contains spaces")
    if "://" in target or "/" in target or "?" in target or "#" in target:
        raise PrivateHostError("invalid_target", "Target must be an FQDN or a handle")
    if "@" in target:
        if target.lower().startswith("acct:"):
            body = target[5:]
        elif target.startswith("@"):
            body = target[1:]
        else:
            body = target
        if body.count("@") != 1:
            raise PrivateHostError("invalid_target", "Handle must contain one @ separator")
        user_part, host_part = body.split("@", 1)
        if not user_part or ":" in user_part or "[" in user_part or "]" in user_part:
            raise PrivateHostError("invalid_target", "Handle user part is not valid")
        try:
            seed_host = normalize_private_allowlist_host(host_part)
        except PrivateHostError as exc:
            code = "ip_literal_not_allowed" if exc.code == "ip_literal_not_allowed" else "invalid_target"
            raise PrivateHostError(code, str(exc)) from exc
        normalized_target = f"{user_part}@{seed_host}"
    else:
        try:
            seed_host = normalize_private_allowlist_host(target)
        except PrivateHostError as exc:
            code = "ip_literal_not_allowed" if exc.code == "ip_literal_not_allowed" else "invalid_target"
            raise PrivateHostError(code, str(exc)) from exc
        normalized_target = seed_host
    if is_own_host(seed_host, include_subdomains=False, own_hosts=own_hosts):
        raise PrivateHostError("own_host_not_allowed", "Own server host is not allowed")
    return normalized_target, seed_host


def _normalize_lookup_host(hostname: str) -> str | None:
    if not isinstance(hostname, str):
        return None
    value = hostname.strip().lower()
    if value.endswith("."):
        value = value[:-1]
    if not value or _is_ip_literal(value):
        return None
    if any(ch.isspace() or ch in _FORBIDDEN_HOST_CHARS for ch in value) or _has_control_char(value):
        return None
    try:
        ascii_host = value.encode("idna").decode("ascii").lower()
    except UnicodeError:
        return None
    if not ascii_host or len(ascii_host) > _MAX_HOST_LENGTH or _is_ip_literal(ascii_host):
        return None
    return ascii_host


def host_matches_allowlist(hostname: str, entries: Sequence[PrivateAllowlistEntry]) -> bool:
    """Return True when ``hostname`` is not an IP literal and matches an entry in ``entries``."""
    norm = _normalize_lookup_host(hostname)
    if norm is None:
        return False
    for entry in entries:
        if norm == entry.host:
            return True
        if entry.include_subdomains and norm.endswith("." + entry.host):
            return True
    return False


def find_blocked_parent(hostname: str, entries: Sequence[PrivateAllowlistEntry]) -> PrivateAllowlistEntry | None:
    """Return the most specific ``include_subdomains=False`` parent of ``hostname``, or ``None``."""
    norm = _normalize_lookup_host(hostname)
    if norm is None:
        return None
    if host_matches_allowlist(norm, entries):
        return None
    parents = [entry for entry in entries if not entry.include_subdomains and norm.endswith("." + entry.host)]
    if not parents:
        return None
    return max(parents, key=lambda entry: len(entry.host))


# --- IP classification and DNS evaluation (Sections 3.3 and 3.4) -------------


def _parse_unwrapped_ip(ip_str: str) -> tuple[ipaddress.IPv4Address | ipaddress.IPv6Address | None, bool]:
    """Parse an IP string, unwrap IPv4-mapped IPv6, and report if a zone identifier was present."""
    if not isinstance(ip_str, str):
        return None, False
    raw = ip_str.strip()
    if raw.startswith("[") and raw.endswith("]"):
        raw = raw[1:-1]
    if not raw:
        return None, False
    if "%" in raw:
        return None, True
    try:
        ip = ipaddress.ip_address(raw)
    except ValueError:
        return None, False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return ip.ipv4_mapped, False
    return ip, False


def classify_ip(ip_str: str) -> IPClass:
    """Classify one IP address into ``strictly_prohibited``, ``permitted_private``, or ``public``."""
    ip, has_zone = _parse_unwrapped_ip(ip_str)
    if has_zone or ip is None:
        return "strictly_prohibited"
    if ip in _CLOUD_METADATA:
        return "strictly_prohibited"
    if isinstance(ip, ipaddress.IPv4Address):
        if any(ip in net for net in _PERMITTED_PRIVATE_V4):
            return "permitted_private"
        if any(ip in net for net in _STRICTLY_PROHIBITED_V4):
            return "strictly_prohibited"
        return "public"
    if ip in _PERMITTED_PRIVATE_V6:
        return "permitted_private"
    if any(ip in net for net in _STRICTLY_PROHIBITED_V6):
        return "strictly_prohibited"
    if ip in _IPV6_GLOBAL_UNICAST:
        return "public"
    return "strictly_prohibited"


def is_loopback_ip(ip_str: str) -> bool:
    """Return True when ``ip_str`` is IPv4 loopback, IPv6 loopback, or IPv4-mapped IPv6 loopback."""
    ip, has_zone = _parse_unwrapped_ip(ip_str)
    if has_zone or ip is None:
        return False
    if isinstance(ip, ipaddress.IPv4Address):
        return ip in _LOOPBACK_V4
    return ip in _LOOPBACK_V6


def evaluate_host_addresses(hostname: str, addresses: Sequence[str], allowlist: Sequence[PrivateAllowlistEntry]) -> HostEvaluation:
    """Apply the multi-record DNS evaluation rule (Section 3.4) to resolved IP addresses."""
    if not addresses:
        return HostEvaluation(allowed=False, reason="dns_failure")
    classes = [classify_ip(addr) for addr in addresses]
    if any(cls == "strictly_prohibited" for cls in classes):
        return HostEvaluation(allowed=False, reason="prohibited_ip")
    if all(cls == "public" for cls in classes):
        return HostEvaluation(allowed=True, reason=None)
    if host_matches_allowlist(hostname, allowlist):
        return HostEvaluation(allowed=True, reason=None)
    return HostEvaluation(allowed=False, reason="blocked_private_host", blocked_parent=find_blocked_parent(hostname, allowlist))


# --- Persistent allowlist storage in claire.db (Section 4.1) -----------------


def _parse_stored_entry(raw: Any) -> PrivateAllowlistEntry:
    if not isinstance(raw, dict) or set(raw.keys()) != _ENTRY_KEYS:
        raise ValueError("allowlist entry has invalid keys")
    host = normalize_private_allowlist_host(raw["host"])
    if host != raw["host"]:
        raise ValueError("allowlist host is not normalized")
    include_subdomains = raw["include_subdomains"]
    if not isinstance(include_subdomains, bool):
        raise ValueError("include_subdomains must be a boolean")
    note = validate_note(raw["note"])
    created_at, updated_at = raw["created_at"], raw["updated_at"]
    if isinstance(created_at, bool) or not isinstance(created_at, (int, float)):
        raise ValueError("created_at must be a number")
    if isinstance(updated_at, bool) or not isinstance(updated_at, (int, float)):
        raise ValueError("updated_at must be a number")
    created_by, updated_by = raw["created_by"], raw["updated_by"]
    if isinstance(created_by, bool) or not isinstance(created_by, int):
        raise ValueError("created_by must be an integer")
    if isinstance(updated_by, bool) or not isinstance(updated_by, int):
        raise ValueError("updated_by must be an integer")
    return PrivateAllowlistEntry(
        host=host,
        include_subdomains=include_subdomains,
        note=note,
        created_at=float(created_at),
        created_by=created_by,
        updated_at=float(updated_at),
        updated_by=updated_by,
    )


def get_private_allowlist(conn: sqlite3.Connection) -> list[PrivateAllowlistEntry]:
    """Return the stored private network allowlist sorted by ``host`` ascending.

    Raises ``RuntimeError`` when the stored JSON is corrupted or invalid (Principle C1).
    """
    row = conn.execute("SELECT value FROM server_settings WHERE key=?", (PRIVATE_ALLOWLIST_KEY,)).fetchone()
    if row is None:
        return []
    try:
        payload = json.loads(str(row[0]))
        if not isinstance(payload, dict) or set(payload.keys()) != {"version", "entries"}:
            raise ValueError("top-level shape is invalid")
        if payload["version"] != 1 or isinstance(payload["version"], bool):
            raise ValueError("unsupported allowlist version")
        raw_entries = payload["entries"]
        if not isinstance(raw_entries, list) or len(raw_entries) > PRIVATE_ALLOWLIST_MAX_ENTRIES:
            raise ValueError("entries must be a bounded list")
        entries = [_parse_stored_entry(item) for item in raw_entries]
        hosts = [entry.host for entry in entries]
        if len(hosts) != len(set(hosts)):
            raise ValueError("duplicate hosts in allowlist")
    except (ValueError, TypeError) as exc:
        raise RuntimeError(f"server_settings.{PRIVATE_ALLOWLIST_KEY} is not valid: {exc}") from exc
    return sorted(entries, key=lambda entry: entry.host)


def save_private_allowlist(conn: sqlite3.Connection, entries: Sequence[PrivateAllowlistEntry], *, updated_by: int, now: float) -> list[PrivateAllowlistEntry]:
    """Persist ``entries`` sorted by ``host`` ascending into ``server_settings``. The caller commits."""
    sorted_entries = sorted(entries, key=lambda entry: entry.host)
    if len(sorted_entries) > PRIVATE_ALLOWLIST_MAX_ENTRIES:
        raise PrivateHostError("allowlist_limit_reached", f"Allowlist limit of {PRIVATE_ALLOWLIST_MAX_ENTRIES} entries reached")
    payload = {
        "version": 1,
        "entries": [
            {
                "host": entry.host,
                "include_subdomains": entry.include_subdomains,
                "note": entry.note,
                "created_at": entry.created_at,
                "created_by": entry.created_by,
                "updated_at": entry.updated_at,
                "updated_by": entry.updated_by,
            }
            for entry in sorted_entries
        ],
    }
    conn.execute(
        "INSERT INTO server_settings (key, value, updated_at, updated_by) VALUES (?, ?, ?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at, updated_by=excluded.updated_by",
        (PRIVATE_ALLOWLIST_KEY, json.dumps(payload, separators=(",", ":")), float(now), int(updated_by)),
    )
    return sorted_entries


def add_private_allowlist_entries(
    conn: sqlite3.Connection,
    items: Sequence[tuple[str, bool, str]],
    *,
    by: int,
    now: float,
    own_hosts: Iterable[str | None] = (),
) -> tuple[list[str], list[str], list[PrivateAllowlistEntry]]:
    """Validate and add one or more allowlist entries. The caller commits.

    Duplicate hosts in ``items`` collapse with first occurrence winning.
    Returns ``(added_hosts, existing_hosts, all_entries)``.
    """
    validated: list[tuple[str, bool, str]] = []
    seen_in_request: set[str] = set()
    for raw_host, include_subdomains, raw_note in items:
        host = normalize_private_allowlist_host(raw_host)
        if not isinstance(include_subdomains, bool):
            raise PrivateHostError("invalid_request", "include_subdomains must be a boolean")
        note = validate_note(raw_note)
        if is_own_host(host, include_subdomains=include_subdomains, own_hosts=own_hosts):
            raise PrivateHostError("own_host_not_allowed", "Own server host cannot be allowlisted")
        if host in seen_in_request:
            continue
        seen_in_request.add(host)
        validated.append((host, include_subdomains, note))

    current = get_private_allowlist(conn)
    existing_map = {entry.host: entry for entry in current}
    added_hosts: list[str] = []
    existing_hosts: list[str] = []
    to_add: list[PrivateAllowlistEntry] = []
    for host, include_subdomains, note in validated:
        if host in existing_map:
            existing_hosts.append(host)
            continue
        added_hosts.append(host)
        to_add.append(PrivateAllowlistEntry(host=host, include_subdomains=include_subdomains, note=note, created_at=float(now), created_by=int(by), updated_at=float(now), updated_by=int(by)))

    if len(current) + len(to_add) > PRIVATE_ALLOWLIST_MAX_ENTRIES:
        raise PrivateHostError("allowlist_limit_reached", f"Allowlist limit of {PRIVATE_ALLOWLIST_MAX_ENTRIES} entries reached")
    if not to_add:
        return added_hosts, existing_hosts, current
    updated = save_private_allowlist(conn, [*current, *to_add], updated_by=by, now=now)
    return added_hosts, existing_hosts, updated


def update_private_allowlist_entry(
    conn: sqlite3.Connection,
    raw_host: str,
    *,
    include_subdomains: bool | None = None,
    note: str | None = None,
    by: int,
    now: float,
    own_hosts: Iterable[str | None] = (),
) -> tuple[PrivateAllowlistEntry, PrivateAllowlistEntry, list[PrivateAllowlistEntry]]:
    """Update an existing allowlist entry. The caller commits.

    Returns ``(before, after, all_entries)``.
    """
    host = normalize_private_allowlist_host(raw_host)
    current = get_private_allowlist(conn)
    before = next((entry for entry in current if entry.host == host), None)
    if before is None:
        raise PrivateHostError("allowlist_entry_not_found", f"Allowlist entry not found: {host}")
    next_subdomains = before.include_subdomains if include_subdomains is None else include_subdomains
    if not isinstance(next_subdomains, bool):
        raise PrivateHostError("invalid_request", "include_subdomains must be a boolean")
    next_note = before.note if note is None else validate_note(note)
    if is_own_host(host, include_subdomains=next_subdomains, own_hosts=own_hosts):
        raise PrivateHostError("own_host_not_allowed", "Entry cannot cover own server host")
    if next_subdomains == before.include_subdomains and next_note == before.note:
        return before, before, current
    after = PrivateAllowlistEntry(host=before.host, include_subdomains=next_subdomains, note=next_note, created_at=before.created_at, created_by=before.created_by, updated_at=float(now), updated_by=int(by))
    updated = save_private_allowlist(conn, [after if entry.host == host else entry for entry in current], updated_by=by, now=now)
    return before, after, updated


def remove_private_allowlist_entry(conn: sqlite3.Connection, raw_host: str, *, by: int, now: float) -> tuple[PrivateAllowlistEntry, list[PrivateAllowlistEntry]]:
    """Remove an existing allowlist entry. The caller commits.

    Returns ``(removed_entry, remaining_entries)``.
    """
    host = normalize_private_allowlist_host(raw_host)
    current = get_private_allowlist(conn)
    removed = next((entry for entry in current if entry.host == host), None)
    if removed is None:
        raise PrivateHostError("allowlist_entry_not_found", f"Allowlist entry not found: {host}")
    remaining = [entry for entry in current if entry.host != host]
    updated = save_private_allowlist(conn, remaining, updated_by=by, now=now)
    return removed, updated


def server_rules_private_allowlist(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Return the allowlist list for ``GET /internal/federation/v1/server-rules``."""
    return [{"host": entry.host, "include_subdomains": entry.include_subdomains} for entry in get_private_allowlist(conn)]


# --- Ephemeral blocked-subdomain store (Section 4.2) -------------------------


def _blocked_path(data_dir: Path | str) -> Path:
    return Path(data_dir) / PRIVATE_BLOCKED_FILE


def _load_blocked_unlocked(data_dir: Path | str, *, now: float) -> list[PrivateBlockedRecord]:
    path = _blocked_path(data_dir)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(payload, dict) or payload.get("version") != 1 or not isinstance(payload.get("events"), list):
        return []
    records: list[PrivateBlockedRecord] = []
    for item in payload["events"]:
        if not isinstance(item, dict):
            continue
        try:
            host = normalize_private_allowlist_host(str(item.get("host", "")))
            parent_host = normalize_private_allowlist_host(str(item.get("parent_host", "")))
        except PrivateHostError:
            continue
        source = item.get("source")
        context = item.get("context")
        count = item.get("count")
        first_seen_at = item.get("first_seen_at")
        last_seen_at = item.get("last_seen_at")
        if source not in PRIVATE_BLOCKED_SOURCES or context not in PRIVATE_BLOCKED_CONTEXTS:
            continue
        if isinstance(count, bool) or not isinstance(count, int) or count < 1:
            continue
        if isinstance(first_seen_at, bool) or not isinstance(first_seen_at, (int, float)):
            continue
        if isinstance(last_seen_at, bool) or not isinstance(last_seen_at, (int, float)):
            continue
        if now - float(last_seen_at) > PRIVATE_BLOCKED_TTL_SECONDS:
            continue
        records.append(PrivateBlockedRecord(host=host, parent_host=parent_host, source=source, context=context, count=count, first_seen_at=float(first_seen_at), last_seen_at=float(last_seen_at)))
    return _sort_and_cap_blocked(records)


def _sort_and_cap_blocked(records: Sequence[PrivateBlockedRecord]) -> list[PrivateBlockedRecord]:
    ordered = sorted(records, key=lambda rec: (-rec.last_seen_at, rec.host))
    return ordered[:PRIVATE_BLOCKED_MAX]


def _write_blocked_unlocked(data_dir: Path | str, records: Sequence[PrivateBlockedRecord]) -> None:
    path = _blocked_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    ordered = _sort_and_cap_blocked(records)
    payload = {"version": 1, "events": [rec.to_dict() for rec in ordered]}
    temporary = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    temporary.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
    os.replace(temporary, path)


def _filter_blocked_by_allowlist(records: Sequence[PrivateBlockedRecord], allowlist: Sequence[PrivateAllowlistEntry]) -> list[PrivateBlockedRecord]:
    strict_parents = {entry.host for entry in allowlist if not entry.include_subdomains}
    return [rec for rec in records if not host_matches_allowlist(rec.host, allowlist) and rec.parent_host in strict_parents]


def record_private_blocked_batch(data_dir: Path | str, items: Sequence[tuple[str, str, BlockedSource, BlockedContext, int, float]], *, now: float | None = None) -> int:
    """Merge a batch of blocked-subdomain events atomically into the ephemeral ring buffer."""
    if not items:
        return 0
    current_time = time.time() if now is None else float(now)
    with _BLOCKED_LOCK:
        existing = {rec.host: rec for rec in _load_blocked_unlocked(data_dir, now=current_time)}
        recorded = 0
        for raw_host, raw_parent, source, context, count, last_at in items:
            if source not in PRIVATE_BLOCKED_SOURCES or context not in PRIVATE_BLOCKED_CONTEXTS or count < 1:
                continue
            try:
                host = normalize_private_allowlist_host(raw_host)
                parent_host = normalize_private_allowlist_host(raw_parent)
            except PrivateHostError:
                continue
            seen_at = min(float(last_at), current_time)
            if current_time - seen_at > PRIVATE_BLOCKED_TTL_SECONDS:
                continue
            prev = existing.get(host)
            if prev is None:
                existing[host] = PrivateBlockedRecord(host=host, parent_host=parent_host, source=source, context=context, count=int(count), first_seen_at=seen_at, last_seen_at=seen_at)
            else:
                existing[host] = PrivateBlockedRecord(
                    host=host,
                    parent_host=parent_host,
                    source=source,
                    context=context,
                    count=prev.count + int(count),
                    first_seen_at=min(prev.first_seen_at, seen_at),
                    last_seen_at=max(prev.last_seen_at, seen_at),
                )
            recorded += 1
        _write_blocked_unlocked(data_dir, list(existing.values()))
        return recorded


def record_private_blocked(
    data_dir: Path | str,
    *,
    host: str,
    parent_host: str,
    source: BlockedSource,
    context: BlockedContext,
    count: int = 1,
    last_at: float | None = None,
    now: float | None = None,
) -> bool:
    """Record one blocked-subdomain event into the ephemeral ring buffer."""
    current_time = time.time() if now is None else float(now)
    seen_at = current_time if last_at is None else float(last_at)
    return record_private_blocked_batch(data_dir, [(host, parent_host, source, context, count, seen_at)], now=current_time) > 0


def read_private_blocked(data_dir: Path | str, *, allowlist: Sequence[PrivateAllowlistEntry] | None = None, now: float | None = None) -> list[dict[str, Any]]:
    """Read active blocked-subdomain events sorted by ``last_seen_at`` descending."""
    current_time = time.time() if now is None else float(now)
    with _BLOCKED_LOCK:
        records = _load_blocked_unlocked(data_dir, now=current_time)
    if allowlist is not None:
        records = _filter_blocked_by_allowlist(records, allowlist)
    return [rec.to_dict() for rec in records]


def prune_allowed_blocked(data_dir: Path | str, allowlist: Sequence[PrivateAllowlistEntry], *, now: float | None = None) -> list[dict[str, Any]]:
    """Remove expired or stale blocked-subdomain events that no longer apply to ``allowlist``."""
    current_time = time.time() if now is None else float(now)
    with _BLOCKED_LOCK:
        path = _blocked_path(data_dir)
        records = _load_blocked_unlocked(data_dir, now=current_time)
        kept = _filter_blocked_by_allowlist(records, allowlist)
        if path.exists():
            _write_blocked_unlocked(data_dir, kept)
    return [rec.to_dict() for rec in kept]


def dismiss_private_blocked(data_dir: Path | str, *, host: str | None = None, allowlist: Sequence[PrivateAllowlistEntry] | None = None, now: float | None = None) -> tuple[int, list[dict[str, Any]]]:
    """Dismiss one blocked-subdomain notice or clear all notices. Returns ``(cleared_count, remaining_events)``."""
    current_time = time.time() if now is None else float(now)
    target = None if host is None else normalize_private_allowlist_host(host)
    with _BLOCKED_LOCK:
        records = _load_blocked_unlocked(data_dir, now=current_time)
        if allowlist is not None:
            records = _filter_blocked_by_allowlist(records, allowlist)
        if target is None:
            cleared = len(records)
            remaining: list[PrivateBlockedRecord] = []
        else:
            remaining = [rec for rec in records if rec.host != target]
            cleared = len(records) - len(remaining)
        if _blocked_path(data_dir).exists() or cleared > 0:
            _write_blocked_unlocked(data_dir, remaining)
    return cleared, [rec.to_dict() for rec in remaining]


# --- Media proxy address check (Section 8) -----------------------------------


def _system_resolver(hostname: str) -> set[str]:
    return {addr for item in socket.getaddrinfo(hostname, None) if isinstance((addr := item[4][0]), str)}


def check_media_address(
    url: str,
    *,
    admin_allowlist: Sequence[PrivateAllowlistEntry] = (),
    env_allow_private: bool = False,
    env_allowlist: Sequence[str] = (),
    resolver: Resolver | None = None,
    on_blocked_subdomain: Callable[[str, str], None] | None = None,
) -> str | None:
    """Validate one media proxy URL or redirect hop against the 3-way IP policy and allowlists.

    Returns ``None`` when the address is permitted, else an error code (``invalid_url``, ``dns_failure``, or ``blocked_address``).
    Admin-configured allowlist entries never permit loopback, IMDS, link-local, multicast, unspecified, or reserved addresses. The address rule is ``check_media_host_addresses``.
    """
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return "invalid_url"
    if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
        return "invalid_url"
    hostname = parts.hostname
    resolve = resolver or _system_resolver
    try:
        addresses = resolve(hostname)
    except (OSError, UnicodeError):
        return "dns_failure"
    if not addresses:
        return "dns_failure"
    return check_media_host_addresses(hostname, list(addresses), admin_allowlist=admin_allowlist, env_allow_private=env_allow_private, env_allowlist=env_allowlist, on_blocked_subdomain=on_blocked_subdomain)


def check_media_host_addresses(
    hostname: str,
    addresses: Sequence[str],
    *,
    admin_allowlist: Sequence[PrivateAllowlistEntry] = (),
    env_allow_private: bool = False,
    env_allowlist: Sequence[str] = (),
    on_blocked_subdomain: Callable[[str, str], None] | None = None,
) -> str | None:
    """The address rule of ``check_media_address`` for the resolved ``addresses`` of ``hostname``: ``None`` or ``blocked_address``.

    The media proxy also uses it at connect time (``ingest.fetchers.http.PinnedTransport``), so that the connection goes only to an address that this rule permitted.
    """
    classified = [(addr, classify_ip(addr)) for addr in addresses]
    if all(cls == "public" for _, cls in classified):
        return None

    # Check strictly prohibited addresses first. Only an entry of CLAIRE_PRIVATE_NETWORK_ALLOWLIST may permit loopback; CLAIRE_ALLOW_PRIVATE_NETWORKS does not.
    for addr, cls in classified:
        if cls != "strictly_prohibited":
            continue
        if not is_loopback_ip(addr) or not env_allowlist:
            return "blocked_address"
        safe, _reason = check_ip_safety(addr, allow_private=False, allowlist=env_allowlist, hostname=hostname)
        if not safe:
            return "blocked_address"

    private_addrs = [addr for addr, cls in classified if cls == "permitted_private"]
    if not private_addrs:
        return None
    if host_matches_allowlist(hostname, admin_allowlist):
        return None
    if env_allow_private:
        return None
    if env_allowlist and all(check_ip_safety(addr, allow_private=False, allowlist=env_allowlist, hostname=hostname)[0] for addr in private_addrs):
        return None

    parent = find_blocked_parent(hostname, admin_allowlist)
    if parent is not None and on_blocked_subdomain is not None:
        norm = _normalize_lookup_host(hostname)
        if norm is not None:
            on_blocked_subdomain(norm, parent.host)
    return "blocked_address"
