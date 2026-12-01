"""One time form for logs, records, file names, and texts for people (docs/design/TIME_AND_LOG_UNIFICATION_DESIGN.md).

- TR1: a stored or sent time is an instant. A text is RFC 3339 in UTC with ``Z`` and milliseconds: ``2026-11-30T13:04:33.215Z``.
- TR3: a log line is ``<time> <LEVEL> [<logger>] <message>`` with the TR1 time.
- TR6: a text that the server makes for a person uses the time zone of the account with the offset, else a duration from now.
- TR7: a time input without an offset is UTC.

The project has no time zone setting (TD1). No function here reads ``TZ`` or the clock zone of the host.
"""

from __future__ import annotations

import logging
import sys
import threading
from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

__all__ = [
    "LOG_FORMAT",
    "UtcFormatter",
    "account_zone",
    "configure_process_logging",
    "duration_parts",
    "local_text",
    "parse_instant",
    "utc_file_stamp",
    "utc_text",
    "valid_zone_name",
]

LOG_FORMAT = "%(asctime)s %(levelname)-5s [%(name)s] %(message)s"

_DURATION_UNITS: tuple[tuple[str, int], ...] = (("days", 86400), ("hours", 3600), ("minutes", 60), ("seconds", 1))


def utc_text(ts: float) -> str:
    """TR1 text of Unix seconds: ``2026-11-30T13:04:33.215Z``."""
    dt = datetime.fromtimestamp(float(ts), tz=timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


def utc_file_stamp(ts: float) -> str:
    """UTC stamp for file and directory names: ``20261130T130433Z``."""
    return datetime.fromtimestamp(float(ts), tz=timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def parse_instant(text: str | float | int) -> float:
    """Unix seconds of an RFC 3339 text, of an ISO 8601 date, or of Unix seconds. A text without an offset is UTC (TR7).

    Raises ``ValueError`` for a text that is not a time.
    """
    if isinstance(text, (int, float)) and not isinstance(text, bool):
        return float(text)
    raw = str(text).strip()
    if not raw:
        raise ValueError("empty time text")
    try:
        return float(raw)
    except ValueError:
        pass
    normalized = raw[:-1] + "+00:00" if raw[-1] in "zZ" else raw
    dt = datetime.fromisoformat(normalized)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def duration_parts(seconds: float) -> tuple[str, int]:
    """The largest whole unit of a duration and its count: ``("hours", 23)``. A negative duration gives the count of its absolute value."""
    value = abs(float(seconds))
    for unit, size in _DURATION_UNITS:
        if value >= size:
            return unit, int(value // size)
    return "seconds", 0


def valid_zone_name(name: Any) -> str | None:
    """The IANA name when ``zoneinfo`` accepts it, else ``None``. ``UTC`` and ``Etc/UTC`` are valid names."""
    if not isinstance(name, str):
        return None
    candidate = name.strip()
    if not candidate or len(candidate) > 64 or candidate.startswith("/") or ".." in candidate:
        return None
    try:
        ZoneInfo(candidate)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return None
    return candidate


def account_zone(account: Any) -> ZoneInfo | None:
    """The time zone of an account (design Section 3.7): the selected ``time_zone``, else the reported ``time_zone_seen``, else ``None``."""
    if account is None:
        return None
    for field in ("time_zone", "time_zone_seen"):
        name = valid_zone_name(getattr(account, field, None) if not isinstance(account, dict) else account.get(field))
        if name is not None:
            return ZoneInfo(name)
    return None


def local_text(ts: float, zone: ZoneInfo) -> str:
    """A text for a person in ``zone`` with the offset: ``2026-11-30 22:03 (UTC+09:00)``."""
    dt = datetime.fromtimestamp(float(ts), tz=zone)
    offset = dt.strftime("%z")
    sign_hours_minutes = f"{offset[:3]}:{offset[3:]}" if offset else "+00:00"
    return f"{dt.strftime('%Y-%m-%d %H:%M')} (UTC{sign_hours_minutes})"


class UtcFormatter(logging.Formatter):
    """TR3 line form with the TR1 time. The format string is ``LOG_FORMAT`` unless the caller gives another one."""

    def __init__(self, fmt: str | None = None) -> None:
        super().__init__(fmt or LOG_FORMAT)

    def formatTime(self, record: logging.LogRecord, datefmt: str | None = None) -> str:  # noqa: N802 - name of the logging API
        return utc_text(record.created)


_configure_lock = threading.Lock()
_configured_handler: logging.Handler | None = None


def configure_process_logging(level: int = logging.INFO) -> logging.Handler:
    """Put one standard-error handler with ``UtcFormatter`` on the root logger and install the log scrubber. A second call changes nothing.

    This replaces ``logging.basicConfig`` in each service, thus ``docker logs`` and the log files show the same line form.
    """
    global _configured_handler
    from .secret_scrub import install_log_scrubber

    install_log_scrubber()
    with _configure_lock:
        root = logging.getLogger()
        if _configured_handler is not None and _configured_handler in root.handlers:
            return _configured_handler
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(UtcFormatter())
        root.addHandler(handler)
        if root.level == logging.NOTSET or root.level > level:
            root.setLevel(level)
        _configured_handler = handler
        return handler
