"""Effects of the moderation rules of domains that need ``claire.db`` and ``client.db`` together (FEDERATED_SERVER_MANAGEMENT_DESIGN.md Sections 8.3 and 14.2).

The rules are in ``claire.db`` (``store.federation``). The follows of the accounts are in ``client.db`` (``store.federation_client``). No function here changes a row.
"""

from __future__ import annotations

import sqlite3

from ..store import federation as federation_store
from ..store import federation_client as federation_client_store

__all__ = ["limit_hides"]


def limit_hides(conn: sqlite3.Connection, client: sqlite3.Connection, *, account_id: int | None, author_iri: str) -> bool:
    """Return ``True`` when the severity ``limit`` hides a post of ``author_iri`` from a reader.

    - ``conn`` is ``claire.db``; ``client`` is ``client.db``.
    - ``account_id`` is the account that reads, or ``None`` for a reader that is not signed in.
    - The post is hidden when a rule with ``limit`` applies to the host of the author and the account has no accepted follow of the author. A reader that is not signed in follows nobody.
    - An author address without a valid host has no rule.
    """
    host = federation_store.iri_host(author_iri)
    if host is None or federation_store.limiting_domain(conn, host) is None:
        return False
    return account_id is None or not federation_client_store.is_following(client, account_id, author_iri)
