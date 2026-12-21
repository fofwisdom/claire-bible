"""UI style preferences: server default UI style, per-account override, and anonymous cookie."""

from __future__ import annotations

from pathlib import Path
import sqlite3
import time
from typing import Any, Final

from ..core.ports import RendererNotConfiguredError, get_web_ui_renderer

DEFAULT_UI_STYLE: Final = "default"
SERVER_UI_STYLE_KEY: Final = "default_ui_style"
UI_STYLE_COOKIE_NAME: Final = "claire_ui_style"
UI_STYLE_COOKIE_MAX_AGE: Final = 365 * 24 * 60 * 60

_FALLBACK_DEFAULT_ENTRY: Final[dict[str, str]] = {
    "id": DEFAULT_UI_STYLE,
    "name": "Default",
    "description": "Built-in Claire Bible style.",
    "author": "Claire Bible",
    "version": "1",
}

# Cache server default UI style by resolved DB path -> ((db_mtime_ns, db_size, wal_mtime_ns, wal_size), style_id).
_SERVER_STYLE_CACHE: dict[Path, tuple[tuple[int, int, int, int], str]] = {}

__all__ = [
    "DEFAULT_UI_STYLE",
    "InvalidUIStyle",
    "SERVER_UI_STYLE_KEY",
    "UI_STYLE_COOKIE_MAX_AGE",
    "UI_STYLE_COOKIE_NAME",
    "available_ui_styles",
    "is_known_ui_style",
    "normalize_ui_style_id",
    "read_server_ui_style",
    "resolve_effective_ui_style",
    "server_ui_style",
    "set_server_ui_style",
]


class InvalidUIStyle(ValueError):
    """Raised when a UI style ID is malformed or not installed."""


def available_ui_styles() -> list[dict[str, str]]:
    """Return installed UI style metadata dicts, falling back to default-only when renderer ports are not configured."""
    try:
        styles = get_web_ui_renderer().list_ui_styles()
    except RendererNotConfiguredError:
        return [dict(_FALLBACK_DEFAULT_ENTRY)]
    return [dict(item) for item in styles]


def is_known_ui_style(style_id: str) -> bool:
    """Return True when ``style_id`` is ``default`` or an installed built-in UI style slug."""
    if not isinstance(style_id, str):
        return False
    if style_id == DEFAULT_UI_STYLE:
        return True
    try:
        return bool(get_web_ui_renderer().is_valid_ui_style_id(style_id))
    except RendererNotConfiguredError:
        return False


def normalize_ui_style_id(value: Any, *, allow_none: bool = False) -> str | None:
    """Validate and normalize a UI style ID. Raises ``InvalidUIStyle`` on invalid or unknown values."""
    if value is None:
        if allow_none:
            return None
        raise InvalidUIStyle("UI style ID is required.")
    if not isinstance(value, str):
        raise InvalidUIStyle(f"Invalid UI style ID: {value!r}")
    cleaned = value.strip()
    if not cleaned:
        if allow_none:
            return None
        raise InvalidUIStyle("UI style ID must not be empty.")
    if not is_known_ui_style(cleaned):
        raise InvalidUIStyle(f"Unknown UI style ID: {cleaned!r}")
    return cleaned


def server_ui_style(conn: sqlite3.Connection) -> str:
    """Return ``server_settings.default_ui_style``, falling back to ``default`` if absent or no longer installed."""
    row = conn.execute("SELECT value FROM server_settings WHERE key=?", (SERVER_UI_STYLE_KEY,)).fetchone()
    if row is None or row[0] is None:
        return DEFAULT_UI_STYLE
    candidate = str(row[0]).strip()
    return candidate if candidate and is_known_ui_style(candidate) else DEFAULT_UI_STYLE


def _invalidate_server_ui_style_cache() -> None:
    _SERVER_STYLE_CACHE.clear()


def set_server_ui_style(conn: sqlite3.Connection, style_id: str, *, updated_by: int | None) -> str:
    """Validate and persist ``server_settings.default_ui_style``, then invalidate the read cache."""
    normalized = normalize_ui_style_id(style_id, allow_none=False)
    assert normalized is not None
    conn.execute(
        "INSERT INTO server_settings (key, value, updated_at, updated_by) VALUES (?, ?, ?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at, updated_by=excluded.updated_by",
        (SERVER_UI_STYLE_KEY, normalized, time.time(), updated_by),
    )
    conn.commit()
    _invalidate_server_ui_style_cache()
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


def read_server_ui_style(db_file: Any) -> str:
    """Read ``server_settings.default_ui_style`` read-only with stat-keyed caching and safe fallback to ``default``."""
    if not db_file:
        return DEFAULT_UI_STYLE
    path = Path(db_file)
    try:
        resolved = path.resolve()
        if not resolved.is_file():
            return DEFAULT_UI_STYLE
        stamp = _db_file_stamp(resolved)
    except OSError:
        return DEFAULT_UI_STYLE

    cached = _SERVER_STYLE_CACHE.get(resolved)
    if cached is not None and cached[0] == stamp:
        cached_style = cached[1]
        return cached_style if is_known_ui_style(cached_style) else DEFAULT_UI_STYLE

    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(f"file:{resolved}?mode=ro", uri=True, timeout=2.0)
        style_id = server_ui_style(conn)
    except (OSError, sqlite3.Error):
        return DEFAULT_UI_STYLE
    finally:
        if conn is not None:
            conn.close()

    _SERVER_STYLE_CACHE[resolved] = (stamp, style_id)
    return style_id


def resolve_effective_ui_style(*, account_id: int | None, account_style: str | None, cookie_style: str | None, server_default: str) -> str:
    """Resolve the effective UI style for a request.

    Signed-in accounts ignore any stale browser cookie and use their valid account preference, else the server default, else ``default``.
    Anonymous visitors use a valid cookie preference, else the server default, else ``default``.
    """
    fallback = server_default if isinstance(server_default, str) and is_known_ui_style(server_default) else DEFAULT_UI_STYLE
    if account_id is not None:
        if isinstance(account_style, str) and is_known_ui_style(account_style):
            return account_style
        return fallback
    if isinstance(cookie_style, str) and is_known_ui_style(cookie_style):
        return cookie_style
    return fallback
