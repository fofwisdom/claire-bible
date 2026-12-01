"""Read the time zone of one account for a text that the server makes (TIME_AND_LOG_UNIFICATION_DESIGN Section 3.7, TR6).

The Telegram bot (U1) and the exports (U7) use this. ``None`` is the "no known zone" case of TR6: the caller then gives a duration or the UTC form.
"""

from __future__ import annotations

import logging
import sqlite3
from pathlib import Path
from zoneinfo import ZoneInfo

from ..core.timefmt import account_zone
from . import db as dbm
from .accounts import AccountNotFound, AccountStore

__all__ = ["stored_account_zone"]

log = logging.getLogger(__name__)


def stored_account_zone(db_file: str | Path, account_id: int | None) -> ZoneInfo | None:
    """The zone of the account ``account_id`` in ``db_file`` (``time_zone``, else ``time_zone_seen``). ``None`` for no account, an unknown account, an account without a zone, or a database that cannot be read (logged)."""
    if account_id is None:
        return None
    try:
        conn = dbm.connect_existing(db_file, readonly=True)
    except sqlite3.Error as exc:
        log.warning("Cannot read the time zone of account %s: %s", account_id, exc)
        return None
    try:
        return account_zone(AccountStore(conn).get(int(account_id)))
    except AccountNotFound:
        return None
    except sqlite3.Error as exc:
        log.warning("Cannot read the time zone of account %s: %s", account_id, exc)
        return None
    finally:
        conn.close()
