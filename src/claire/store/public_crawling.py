"""Server-wide public crawling and sitemap settings stored in ``claire.db`` ``server_settings`` (key ``public_crawling``)."""

from __future__ import annotations

import json
import logging
import sqlite3
import time
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import db as dbm

log = logging.getLogger(__name__)

SETTING_KEY = "public_crawling"
VALID_ROBOTS_POLICIES: frozenset[str] = frozenset({"public", "disallow_all"})
MIN_SITEMAP_CACHE_TTL = 0
MAX_SITEMAP_CACHE_TTL = 86400
MAX_CUSTOM_RULES_CHARS = 8192

AI_CRAWLER_AGENTS: tuple[str, ...] = (
    "GPTBot",
    "ChatGPT-User",
    "ClaudeBot",
    "anthropic-ai",
    "CCBot",
    "Bytespider",
    "PerplexityBot",
    "Cohere-ai",
    "Diffbot",
    "FacebookBot",
)

BASE_PUBLIC_ROBOTS_LINES: tuple[str, ...] = (
    "User-agent: *",
    "Allow: /$",
    "Allow: /silvercord/",
    "Allow: /static/",
    "Allow: /images/",
    "Allow: /p/images/",
    "Allow: /fonts/",
    "Allow: /favicon.*",
    "Disallow: /search",
    "Disallow: /ingest",
    "Disallow: /reingest",
    "Disallow: /regenerate",
    "Disallow: /document/raw",
    "Disallow: /document/regenerate",
    "Disallow: /document/presentation/generate",
    "Disallow: /document/presentation/compose",
    "Disallow: /document/presentation/compile",
    "Disallow: /document/seen",
    "Disallow: /document/pin",
    "Disallow: /document/hide",
    "Disallow: /document/title",
    "Disallow: /document/purge",
    "Disallow: /document/matrix/purge",
    "Disallow: /purge",
    "Disallow: /synthesize",
    "Disallow: /research",
    "Disallow: /dedup/",
    "Disallow: /entity/",
    "Disallow: /resolution/",
    "Disallow: /oauth/",
    "Disallow: /.well-known/oauth*",
    "Disallow: /mcp",
    "Disallow: /support/bundle",
    "Disallow: /support/graph-bundle",
    "Disallow: /whoami",
    "Disallow: /stats",
    "Disallow: /limits",
    "Disallow: /ingest-limits",
    "Disallow: /providers",
    "Disallow: /themes",
    "Disallow: /syndication",
)


class InvalidPublicCrawlingConfig(ValueError):
    """Raised when a public crawling configuration fails strict validation."""

    def __init__(self, code: str, message: str = "") -> None:
        super().__init__(message or code)
        self.code = code


@dataclass(frozen=True, slots=True)
class PublicCrawlingConfig:
    """Validated public crawling and sitemap configuration."""

    robots_policy: str
    block_ai_crawlers: bool
    sitemap_enabled: bool
    sitemap_cache_ttl: int
    custom_rules: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable dictionary representation."""
        return {
            "robots_policy": self.robots_policy,
            "block_ai_crawlers": self.block_ai_crawlers,
            "sitemap_enabled": self.sitemap_enabled,
            "sitemap_cache_ttl": self.sitemap_cache_ttl,
            "custom_rules": self.custom_rules,
        }


def parse_public_crawling_config(data: Mapping[str, Any]) -> PublicCrawlingConfig:
    """Validate and construct a ``PublicCrawlingConfig`` from a mapping."""
    if not isinstance(data, Mapping):
        raise InvalidPublicCrawlingConfig("invalid_request", "Configuration must be a JSON object")

    robots_policy = data.get("robots_policy")
    if not isinstance(robots_policy, str) or robots_policy not in VALID_ROBOTS_POLICIES:
        raise InvalidPublicCrawlingConfig("invalid_robots_policy", "robots_policy must be 'public' or 'disallow_all'")

    block_ai_crawlers = data.get("block_ai_crawlers")
    if not isinstance(block_ai_crawlers, bool):
        raise InvalidPublicCrawlingConfig("invalid_block_ai_crawlers", "block_ai_crawlers must be a boolean")

    sitemap_enabled = data.get("sitemap_enabled")
    if not isinstance(sitemap_enabled, bool):
        raise InvalidPublicCrawlingConfig("invalid_sitemap_enabled", "sitemap_enabled must be a boolean")

    sitemap_cache_ttl = data.get("sitemap_cache_ttl")
    if (
        isinstance(sitemap_cache_ttl, bool)
        or not isinstance(sitemap_cache_ttl, int)
        or sitemap_cache_ttl < MIN_SITEMAP_CACHE_TTL
        or sitemap_cache_ttl > MAX_SITEMAP_CACHE_TTL
    ):
        raise InvalidPublicCrawlingConfig("invalid_sitemap_cache_ttl", f"sitemap_cache_ttl must be an integer between {MIN_SITEMAP_CACHE_TTL} and {MAX_SITEMAP_CACHE_TTL}")

    raw_custom = data.get("custom_rules", "") if "custom_rules" in data else ""
    if not isinstance(raw_custom, str):
        raise InvalidPublicCrawlingConfig("invalid_custom_rules", "custom_rules must be a string")
    normalized_custom = raw_custom.replace("\r\n", "\n").replace("\r", "\n")
    if len(normalized_custom) > MAX_CUSTOM_RULES_CHARS:
        raise InvalidPublicCrawlingConfig("invalid_custom_rules", f"custom_rules must be at most {MAX_CUSTOM_RULES_CHARS} characters")
    if any(ch not in ("\n", "\t") and unicodedata.category(ch) in {"Cc", "Cf", "Zl", "Zp"} for ch in normalized_custom):
        raise InvalidPublicCrawlingConfig("invalid_custom_rules", "custom_rules must not contain control characters")

    return PublicCrawlingConfig(
        robots_policy=robots_policy,
        block_ai_crawlers=block_ai_crawlers,
        sitemap_enabled=sitemap_enabled,
        sitemap_cache_ttl=sitemap_cache_ttl,
        custom_rules=normalized_custom,
    )


def env_defaults(settings: Any) -> PublicCrawlingConfig:
    """Build the default crawling configuration from environment settings."""
    raw_policy = str(getattr(settings, "robots_policy", "public") or "public").strip().lower()
    robots_policy = raw_policy if raw_policy in VALID_ROBOTS_POLICIES else "disallow_all"
    block_ai_crawlers = bool(getattr(settings, "block_ai_crawlers", True))
    sitemap_enabled = bool(getattr(settings, "sitemap_enabled", True))

    raw_ttl = getattr(settings, "sitemap_cache_ttl", 900)
    if isinstance(raw_ttl, bool):
        ttl = 900
    else:
        try:
            ttl = int(raw_ttl)
        except (TypeError, ValueError):
            ttl = 900
    ttl = max(MIN_SITEMAP_CACHE_TTL, min(MAX_SITEMAP_CACHE_TTL, ttl))

    return PublicCrawlingConfig(
        robots_policy=robots_policy,
        block_ai_crawlers=block_ai_crawlers,
        sitemap_enabled=sitemap_enabled,
        sitemap_cache_ttl=ttl,
        custom_rules="",
    )


def read_stored_config(conn: sqlite3.Connection) -> PublicCrawlingConfig | None:
    """Read and validate the stored ``public_crawling`` row from ``server_settings``, or return ``None`` if absent."""
    try:
        row = conn.execute("SELECT value FROM server_settings WHERE key=?", (SETTING_KEY,)).fetchone()
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc).lower():
            return None
        raise
    if row is None:
        return None
    try:
        raw = json.loads(str(row[0]))
    except (TypeError, ValueError) as exc:
        raise InvalidPublicCrawlingConfig("invalid_stored_json", "Stored public_crawling configuration is not valid JSON") from exc
    if not isinstance(raw, Mapping):
        raise InvalidPublicCrawlingConfig("invalid_stored_shape", "Stored public_crawling configuration must be a JSON object")
    return parse_public_crawling_config(raw)


def resolve_public_crawling_config(conn: sqlite3.Connection, settings: Any) -> tuple[PublicCrawlingConfig, str]:
    """Resolve the active crawling config and its source (``database``, ``environment``, or ``environment_fallback``)."""
    try:
        stored = read_stored_config(conn)
    except InvalidPublicCrawlingConfig as exc:
        log.warning("server_settings.%s is invalid; falling back to environment defaults: %s", SETTING_KEY, exc.code)
        return env_defaults(settings), "environment_fallback"
    if stored is None:
        return env_defaults(settings), "environment"
    return stored, "database"


def load_public_crawling_config(settings: Any) -> tuple[PublicCrawlingConfig, str]:
    """Open ``settings.db_file`` read-only if present and resolve the active crawling configuration."""
    db_file = getattr(settings, "db_file", None) if settings is not None else None
    if not db_file:
        return env_defaults(settings), "environment"
    db_path = Path(db_file)
    if not db_path.is_file():
        return env_defaults(settings), "environment"
    conn: sqlite3.Connection | None = None
    try:
        conn = dbm.connect_existing(db_path, readonly=True)
        return resolve_public_crawling_config(conn, settings)
    except sqlite3.Error as exc:
        log.warning("Cannot read server_settings.%s from %s; falling back to environment defaults: %s", SETTING_KEY, db_path, type(exc).__name__)
        return env_defaults(settings), "environment_fallback"
    finally:
        if conn is not None:
            conn.close()


def save_public_crawling_config(conn: sqlite3.Connection, config: PublicCrawlingConfig, *, updated_by: int | None) -> PublicCrawlingConfig:
    """Validate and persist a ``PublicCrawlingConfig`` override into ``server_settings``."""
    validated = parse_public_crawling_config(config.to_dict())
    conn.execute(
        "INSERT INTO server_settings (key, value, updated_at, updated_by) VALUES (?, ?, ?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at, updated_by=excluded.updated_by",
        (SETTING_KEY, json.dumps(validated.to_dict(), sort_keys=True), time.time(), updated_by),
    )
    conn.commit()
    return validated


def reset_public_crawling_config(conn: sqlite3.Connection) -> bool:
    """Remove the stored ``public_crawling`` override from ``server_settings``."""
    cur = conn.execute("DELETE FROM server_settings WHERE key=?", (SETTING_KEY,))
    conn.commit()
    return cur.rowcount > 0


def render_robots_txt(config: PublicCrawlingConfig, *, has_public_targets: bool, sitemap_url: str) -> str:
    """Render ``robots.txt`` text from configuration and public target availability (fail-closed)."""
    if config.robots_policy == "disallow_all" or not has_public_targets:
        return "User-agent: *\nDisallow: /\n"

    lines: list[str] = list(BASE_PUBLIC_ROBOTS_LINES)
    if config.block_ai_crawlers:
        lines.append("")
        for agent in AI_CRAWLER_AGENTS:
            lines.append(f"User-agent: {agent}")
        lines.append("Disallow: /")

    stripped_custom = config.custom_rules.strip()
    if stripped_custom:
        lines.append("")
        lines.append(stripped_custom)

    if config.sitemap_enabled:
        lines.append("")
        lines.append(f"Sitemap: {sitemap_url}")

    return "\n".join(lines) + "\n"
