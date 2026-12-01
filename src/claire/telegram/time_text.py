"""Time texts of the Telegram bot (TIME_AND_LOG_UNIFICATION_DESIGN Section 7, U1).

The Bot API gives the language of a person, not the time zone. The bot uses the time zone of the account that owns the bot (TR6): with a zone, the text is ``local_text`` with the offset; without a zone, the text is a duration from now.
"""

from __future__ import annotations

import time
from typing import Any
from zoneinfo import ZoneInfo

from ..core.timefmt import duration_parts, local_text, parse_instant
from ..i18n import t, tn

__all__ = ["duration_text", "expiry_text", "owner_zone"]


def owner_zone(settings: Any, account_id: int) -> ZoneInfo | None:
    """The time zone of the account that owns the bot (each bot belongs to one account). ``None`` is the "no known zone" case of TR6."""
    from ..store.account_time_zone import stored_account_zone

    return stored_account_zone(settings.db_file, account_id)


def duration_text(seconds: float) -> str:
    """The largest whole unit of a duration in the active locale: ``23 hours`` / ``23시간``."""
    unit, count = duration_parts(seconds)
    return tn(f"bot.duration.{unit}", count)


def expiry_text(expires_at: float | int | str, zone: ZoneInfo | None, *, now: float | None = None) -> str:
    """The expiry phrase of a list item: ``expires 2026-11-30 22:03 (UTC+09:00)`` with a zone, else ``expires in 23 hours``. ``expires_at`` is Unix seconds or an RFC 3339 text."""
    instant = parse_instant(expires_at)
    if zone is not None:
        return t("bot.expiry.at", time=local_text(instant, zone))
    remaining = instant - (time.time() if now is None else now)
    if remaining <= 0:
        return t("bot.expiry.passed")
    return t("bot.expiry.in", duration=duration_text(remaining))
