"""UI theme preferences: server default UI theme, per-account override, and anonymous cookie."""

from __future__ import annotations

from pathlib import Path
import sqlite3
import time
from typing import Any, Final

from ..core.ports import RendererNotConfiguredError, get_web_ui_renderer

DEFAULT_UI_THEME: Final = "default"
SERVER_UI_THEME_KEY: Final = "default_ui_theme"
UI_THEME_COOKIE_NAME: Final = "claire_ui_theme"
UI_THEME_COOKIE_MAX_AGE: Final = 365 * 24 * 60 * 60

_FALLBACK_DEFAULT_ENTRY: Final[dict[str, str]] = {
    "id": DEFAULT_UI_THEME,
    "name": "Default",
    "description": "Built-in Claire Bible theme.",
    "author": "Claire Bible",
    "version": "1",
}

# Cache server default UI theme by resolved DB path -> ((db_mtime_ns, db_size, wal_mtime_ns, wal_size), theme_id).
_SERVER_THEME_CACHE: dict[Path, tuple[tuple[int, int, int, int], str]] = {}

__all__ = [
    "DEFAULT_UI_THEME",
    "InvalidUITheme",
    "SERVER_UI_THEME_KEY",
    "UI_THEME_COOKIE_MAX_AGE",
    "UI_THEME_COOKIE_NAME",
    "available_ui_themes",
    "is_known_ui_theme",
    "normalize_ui_theme_id",
    "read_server_ui_theme",
    "resolve_effective_ui_theme",
    "server_ui_theme",
    "set_server_ui_theme",
]


class InvalidUITheme(ValueError):
    """Raised when a UI theme ID is malformed or not installed."""


def available_ui_themes() -> list[dict[str, str]]:
    """Return installed UI theme metadata dicts, falling back to default-only when renderer ports are not configured."""
    try:
        themes = get_web_ui_renderer().list_ui_themes()
    except RendererNotConfiguredError:
        return [dict(_FALLBACK_DEFAULT_ENTRY)]
    return [dict(item) for item in themes]


def is_known_ui_theme(theme_id: str) -> bool:
    """Return True when ``theme_id`` is ``default`` or an installed built-in UI theme slug."""
    if not isinstance(theme_id, str):
        return False
    if theme_id == DEFAULT_UI_THEME:
        return True
    try:
        return bool(get_web_ui_renderer().is_valid_ui_theme_id(theme_id))
    except RendererNotConfiguredError:
        return False


def normalize_ui_theme_id(value: Any, *, allow_none: bool = False) -> str | None:
    """Validate and normalize a UI theme ID. Raises ``InvalidUITheme`` on invalid or unknown values."""
    if value is None:
        if allow_none:
            return None
        raise InvalidUITheme("UI theme ID is required.")
    if not isinstance(value, str):
        raise InvalidUITheme(f"Invalid UI theme ID: {value!r}")
    cleaned = value.strip()
    if not cleaned:
        if allow_none:
            return None
        raise InvalidUITheme("UI theme ID must not be empty.")
    if not is_known_ui_theme(cleaned):
        raise InvalidUITheme(f"Unknown UI theme ID: {cleaned!r}")
    return cleaned


def server_ui_theme(conn: sqlite3.Connection) -> str:
    """Return ``server_settings.default_ui_theme``, falling back to ``default`` if absent or no longer installed."""
    row = conn.execute("SELECT value FROM server_settings WHERE key=?", (SERVER_UI_THEME_KEY,)).fetchone()
    if row is None or row[0] is None:
        return DEFAULT_UI_THEME
    candidate = str(row[0]).strip()
    return candidate if candidate and is_known_ui_theme(candidate) else DEFAULT_UI_THEME


def _invalidate_server_ui_theme_cache() -> None:
    _SERVER_THEME_CACHE.clear()


def set_server_ui_theme(conn: sqlite3.Connection, theme_id: str, *, updated_by: int | None) -> str:
    """Validate and persist ``server_settings.default_ui_theme``, then invalidate the read cache."""
    normalized = normalize_ui_theme_id(theme_id, allow_none=False)
    assert normalized is not None
    conn.execute(
        "INSERT INTO server_settings (key, value, updated_at, updated_by) VALUES (?, ?, ?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at, updated_by=excluded.updated_by",
        (SERVER_UI_THEME_KEY, normalized, time.time(), updated_by),
    )
    conn.commit()
    _invalidate_server_ui_theme_cache()
    return normalized


def _db_file_stamp(path: Path) -> tuple[int, int, int, int]:
    st = path.stat()
    wal_path = path.with_name(f"{path.name}-wal")
    try:
        wal_st = wal_path.stat()
        wal_stamp = (wal_st.st_mtime_ns, wal_st.st_size)
    except OSError:
        wal_stamp = (0, 0)
    return (st.st_mtime_ns, st.st_size, wal_stamp[0], wal_stamp[1])


def read_server_ui_theme(db_file: Any) -> str:
    """Read ``server_settings.default_ui_theme`` read-only with stat-keyed caching and safe fallback to ``default``."""
    if not db_file:
        return DEFAULT_UI_THEME
    path = Path(db_file)
    try:
        resolved = path.resolve()
        if not resolved.is_file():
            return DEFAULT_UI_THEME
        stamp = _db_file_stamp(resolved)
    except OSError:
        return DEFAULT_UI_THEME

    cached = _SERVER_THEME_CACHE.get(resolved)
    if cached is not None and cached[0] == stamp:
        cached_theme = cached[1]
        return cached_theme if is_known_ui_theme(cached_theme) else DEFAULT_UI_THEME

    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(f"file:{resolved}?mode=ro", uri=True, timeout=2.0)
        theme_id = server_ui_theme(conn)
    except (OSError, sqlite3.Error):
        return DEFAULT_UI_THEME
    finally:
        if conn is not None:
            conn.close()

    _SERVER_THEME_CACHE[resolved] = (stamp, theme_id)
    return theme_id


def resolve_effective_ui_theme(*, account_id: int | None, account_theme: str | None, cookie_theme: str | None, server_default: str) -> str:
    """Resolve the effective UI theme for a request.

    Signed-in accounts ignore any stale browser cookie and use their valid account preference, else the server default, else ``default``.
    Anonymous visitors use a valid cookie preference, else the server default, else ``default``.
    """
    fallback = server_default if isinstance(server_default, str) and is_known_ui_theme(server_default) else DEFAULT_UI_THEME
    if account_id is not None:
        if isinstance(account_theme, str) and is_known_ui_theme(account_theme):
            return account_theme
        return fallback
    if isinstance(cookie_theme, str) and is_known_ui_theme(cookie_theme):
        return cookie_theme
    return fallback
