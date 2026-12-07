"""The configuration of a new server (owner decision of 2026-12-07, docs/implementation/ACCOUNTS.md Section 2.1).

A new server starts in network mode. ``claire migrate`` writes this configuration one time, when it makes the database of a server (``cb-manuscript install`` runs it). After the deployment the server administrator can change the server to single mode on ``/admin/server``.

A database that was there before keeps its stored mode. A database with no ``mode`` row is a single mode server (``AccountStore.server_mode``); this module does not change it.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from ..store import accounts as accounts_store
from .provider_policy import ServerTier
from .server_tier import SERVER_TIER_SETTING_KEY

__all__ = ["NEW_SERVER_MODE", "configure_new_server", "new_server_requirement_error"]

NEW_SERVER_MODE: accounts_store.ServerMode = "network"


def new_server_requirement_error(settings: Any) -> str | None:
    """The reason why a new server cannot start with these settings, or None.

    Network mode in production needs the usercontent host (owner decision N5, readiness check G4): the HTML that accounts make must not come from the origin that has the session cookie.
    """
    environment = str(getattr(settings, "environment", "") or "").strip().lower()
    usercontent_fqdn = str(getattr(settings, "usercontent_fqdn", "") or "").strip()
    if environment == "production" and not usercontent_fqdn:
        return "a new server starts in network mode, and network mode in production needs CLAIRE_USERCONTENT_FQDN (the host of the HTML that accounts make)"
    return None


def configure_new_server(conn: sqlite3.Connection) -> None:
    """Write the configuration of a new server: network mode, and the server tier `none` (the server supplies no AI job for members without an own key).

    Both values are stored, thus they are the same values that the administrator can read and change on ``/admin/server``. Call this only for a database that this process made.
    """
    store = accounts_store.AccountStore(conn)
    store.set_setting("mode", NEW_SERVER_MODE, updated_by=None)
    tier = ServerTier.from_dict(ServerTier().to_dict()).to_dict()
    store.set_setting(SERVER_TIER_SETTING_KEY, json.dumps(tier, sort_keys=True), updated_by=None)
