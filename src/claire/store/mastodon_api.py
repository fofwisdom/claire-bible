"""Data of the Mastodon-compatible client API in ``client.db`` (FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md unit ``FNU5``, ``client.db`` version 22).

``mastodon_api_actors``: one number for each ActivityPub actor that an answer of the API showed to one account of this server as an account. The API of Mastodon gives each account an ``id`` that a client application puts into a path (``/api/v1/accounts/{id}``), and Claire has no table of the actors of other servers: an author is data of a timeline item. The table has no content of an actor: it joins a number, the account of this server that got it, and an actor address. A number is valid only for that account, so that no account can read from the numbers which actors another account sees. A number is never used again (``AUTOINCREMENT``). The account purge deletes the rows of the account (``client_db.purge_account``), and the purge of a server deletes the rows of its actors (``federation.server_purge``).

An actor of this server has its classic address ``{origin}/ap/actors/{public_id}`` in the table, also when an item gives its Compatible Identifier (the caller normalizes).

``mastodon_api_markers``: the read position that a client application saves for a timeline of the account (``home`` or ``notifications``), with the version number of the Mastodon API (it goes up by one with each save). The account purge deletes the rows of the account (``client_db.purge_account``).
"""

from __future__ import annotations

import logging
import sqlite3

__all__ = ["MARKER_TIMELINES", "actor_ids", "actor_iri", "ensure_schema", "markers", "save_marker"]

MARKER_TIMELINES = ("home", "notifications")
log = logging.getLogger("claire.store.mastodon_api")

SCHEMA = """
CREATE TABLE IF NOT EXISTS mastodon_api_actors (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id INTEGER NOT NULL,
    actor_iri TEXT NOT NULL,
    created_at REAL NOT NULL,
    UNIQUE (account_id, actor_iri)
);
CREATE TABLE IF NOT EXISTS mastodon_api_markers (
    account_id INTEGER NOT NULL,
    timeline TEXT NOT NULL CHECK (timeline IN ('home', 'notifications')),
    last_read_id INTEGER NOT NULL,
    version INTEGER NOT NULL,
    updated_at REAL NOT NULL,
    PRIMARY KEY (account_id, timeline)
);
"""


_ACTOR_COLUMNS = frozenset({"id", "account_id", "actor_iri", "created_at"})
# The first form of the table (numbers without an account). It was only on development databases of the day of unit FNU5, before the review of that unit.
_FIRST_FORM_ACTOR_COLUMNS = frozenset({"id", "actor_iri", "created_at"})


def ensure_schema(conn: sqlite3.Connection) -> None:
    """Idempotent (``PRINCIPLES.md`` A3). It needs no operator action.

    A ``mastodon_api_actors`` table of the first form is deleted: its numbers have no account, so no row can go into the new form, and a client application gets new numbers with its next answers. A table of this name with other columns is not deleted: it gets the name ``mastodon_api_actors_retired_v22`` (or ``..._retired_v22_<n>``), and the log gets a warning.
    """
    columns = {str(row[1]) for row in conn.execute("PRAGMA table_info(mastodon_api_actors)")}
    if columns == _FIRST_FORM_ACTOR_COLUMNS:
        conn.execute("DROP TABLE mastodon_api_actors")
        log.info("client.db v22: the first form of mastodon_api_actors (numbers without an account) was deleted")
    elif columns and not _ACTOR_COLUMNS <= columns:
        retired, suffix = "mastodon_api_actors_retired_v22", 1
        while conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (retired,)).fetchone() is not None:
            suffix += 1
            retired = f"mastodon_api_actors_retired_v22_{suffix}"
        conn.execute(f"ALTER TABLE mastodon_api_actors RENAME TO {retired}")
        log.warning("client.db v22: the table mastodon_api_actors did not have the expected columns; it now has the name %s, and a new table is made", retired)
    conn.executescript(SCHEMA)


def actor_ids(conn: sqlite3.Connection, account_id: int, iris: list[str], *, now: float) -> dict[str, int]:
    """The number of each actor address for the account. An address without a number gets one. The caller commits."""
    wanted = sorted({iri for iri in iris if iri})
    found: dict[str, int] = {}
    for start in range(0, len(wanted), 500):
        part = wanted[start:start + 500]
        conn.executemany("INSERT OR IGNORE INTO mastodon_api_actors (account_id, actor_iri, created_at) VALUES (?, ?, ?)", [(account_id, iri, now) for iri in part])
        for iri, number in conn.execute(f"SELECT actor_iri, id FROM mastodon_api_actors WHERE account_id=? AND actor_iri IN ({','.join('?' for _ in part)})", (account_id, *part)):
            found[str(iri)] = int(number)
    return found


def actor_iri(conn: sqlite3.Connection, account_id: int, actor_id: int) -> str | None:
    """The actor address of a number of the account, or ``None`` for a number that no answer gave to that account."""
    row = conn.execute("SELECT actor_iri FROM mastodon_api_actors WHERE id=? AND account_id=?", (actor_id, account_id)).fetchone()
    return None if row is None else str(row[0])



def markers(conn: sqlite3.Connection, account_id: int, timelines: list[str]) -> dict[str, tuple[int, int, float]]:
    """The saved positions of the account for the timelines: ``(last_read_id, version, updated_at)`` by timeline. A timeline without a saved position is not in the result."""
    wanted = [name for name in timelines if name in MARKER_TIMELINES]
    if not wanted:
        return {}
    rows = conn.execute(f"SELECT timeline, last_read_id, version, updated_at FROM mastodon_api_markers WHERE account_id=? AND timeline IN ({','.join('?' for _ in wanted)})", (account_id, *wanted)).fetchall()
    return {str(row[0]): (int(row[1]), int(row[2]), float(row[3])) for row in rows}


def save_marker(conn: sqlite3.Connection, account_id: int, timeline: str, last_read_id: int, *, now: float) -> None:
    """Save the position of one timeline. The version goes up by one. The caller commits."""
    if timeline not in MARKER_TIMELINES:
        raise ValueError(f"unknown marker timeline: {timeline!r}")
    conn.execute(
        "INSERT INTO mastodon_api_markers (account_id, timeline, last_read_id, version, updated_at) VALUES (?, ?, ?, 0, ?) "
        "ON CONFLICT(account_id, timeline) DO UPDATE SET last_read_id=excluded.last_read_id, version=mastodon_api_markers.version+1, updated_at=excluded.updated_at",
        (account_id, timeline, last_read_id, now),
    )
