"""``client.db``: the communication data of accounts (DATA_STORE_LAYOUT_DESIGN.md Section 3, RD27).

The file is ``client.db`` in the folder of ``claire.db`` (``client_db_path``), one file for all accounts. The folder of ``claire.db`` is the rule, not ``data_dir``, so that a changed ``CLAIRE_DB_PATH`` keeps both files together. It has its own schema version in ``client_meta`` (``CLIENT_SCHEMA_VERSION``); a change of this file does not change the version of ``claire.db``.

Rules:

- No transaction crosses files. A client action and its task are both in this file (``federation_client_outbox``).
- ``account_id`` and other IDs of ``claire.db`` are values, not foreign keys. The account purge deletes the rows of an account here (``purge_account``).
- ``connect_client_db`` makes the file and runs the migration, as ``auth_db.connect_auth_db`` does. Request paths use ``connect_client_existing``, which never makes a file.

Versions:

- 1 (FP4-2, 2026-11-13): feed tables (moved from ``claire.db`` version 21), ``federation_following``, ``federation_account_settings`` (removed in version 8), ``federation_client_outbox``.
- 2 (FP4-4, 2026-11-15): ``federation_timeline_items`` (FEDERATION_REMOTE_READING_DESIGN.md Section 7.1).
- 3 (FP4-7, 2026-11-15): ``federation_media_cache`` (FEDERATION_REMOTE_READING_DESIGN.md Section 7.2).
- 4 (FP4-8, 2026-11-15): ``federation_object_reactions`` and ``federation_auto_replies`` (FEDERATION_REMOTE_READING_DESIGN.md Section 7.1).
- 5 (FP4-9, 2026-11-15): ``federation_notes`` (FEDERATION_REMOTE_READING_DESIGN.md Sections 5.4 and 7.1). The quote columns of the design come with unit FP4-9Q (``ALTER TABLE ... ADD COLUMN``, no rebuild).
- 6 (FP4-9Q, 2026-11-15): the quote columns of ``federation_notes`` and ``federation_quote_authorizations`` (FEDERATION_REMOTE_READING_DESIGN.md Sections 5.4 rules 5 and 6, 6.6 rule 5, and 7.1).
- 7: the column ``linked_theme_id`` becomes ``linked_kb_id`` (SHARED_KNOWLEDGE_BASES_AND_THEMES_DESIGN.md Section 5.1).
- 8 (2026-11-18): ``federation_account_settings`` goes. The retention of received posts is a right of the server admin only (owner decision); the retention run uses the server value for each account.
- 9 (PN1, 2026-11-22): ``notifications``, ``push_subscriptions``, ``push_queue``, ``notification_push_off``, and ``notification_scan_seen`` (PWA_NOTIFICATION_DESIGN.md PN1; functions in ``store/notifications.py``).
"""

from __future__ import annotations

import logging
import sqlite3
import time
from pathlib import Path

__all__ = [
    "CLIENT_DB_FILENAME",
    "CLIENT_OUTBOX_KINDS",
    "CLIENT_SCHEMA_LINEAGE",
    "CLIENT_SCHEMA_VERSION",
    "QUOTE_POLICIES",
    "QUOTE_STATES",
    "client_db_path",
    "connect_client_db",
    "connect_client_existing",
    "init_client_db",
    "purge_account",
    "purge_account_of_claire_db",
    "stored_client_version",
]

logger = logging.getLogger(__name__)

CLIENT_DB_FILENAME = "client.db"
CLIENT_SCHEMA_VERSION = 28
CLIENT_SCHEMA_LINEAGE = "claire-client"
# FEDERATION_REMOTE_READING_DESIGN.md Section 5.2: the kinds of the client outbox. The publish kinds (create, update, delete, update_actor, delete_actor) stay in the publish outbox of claire.db.
CLIENT_OUTBOX_KINDS: tuple[str, ...] = (
    "follow", "undo_follow", "reject_follow", "fetch_context",
    "note", "update_note", "auto_reply", "delete_note",
    "like", "undo_like", "announce", "undo_announce",
    "quote_request", "quote_authorize", "quote_reject", "quote_revoke",
    "block", "unblock", "flag", "vote",
)
# FEDERATION_REMOTE_READING_DESIGN.md Section 5.4 rules 5 and 6: the states of a quote and the quote policies of an own object.
QUOTE_STATES: tuple[str, ...] = ("pending", "approved", "refused", "revoked")
QUOTE_POLICIES: tuple[str, ...] = ("public", "followers", "manual", "nobody")


def client_db_path(claire_db_file: Path | str) -> Path:
    """``client.db`` next to ``claire.db``."""
    return Path(claire_db_file).parent / CLIENT_DB_FILENAME


def _configure(conn: sqlite3.Connection) -> None:
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON;")
    conn.execute("PRAGMA busy_timeout=30000;")


def connect_client_db(path: Path | str) -> sqlite3.Connection:
    """Open ``client.db`` (make the file when it is absent) and bring the schema to ``CLIENT_SCHEMA_VERSION``. A newer schema raises ``RuntimeError`` (no downgrade)."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(p), timeout=30.0)
    try:
        conn.execute("PRAGMA journal_mode=WAL;")
        _configure(conn)
        init_client_db(conn)
    except BaseException:
        conn.close()
        raise
    return conn


def connect_client_existing(path: Path | str, *, readonly: bool = False) -> sqlite3.Connection:
    """Open a prepared ``client.db``. A file that is absent is an error: the start of the process prepares it."""
    mode = "ro" if readonly else "rw"
    conn = sqlite3.connect(Path(path).resolve().as_uri() + f"?mode={mode}", uri=True, timeout=30.0)
    _configure(conn)
    if readonly:
        conn.execute("PRAGMA query_only=ON;")
    return conn


def stored_client_version(conn: sqlite3.Connection) -> int | None:
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='client_meta'").fetchone() is None:
        return None
    row = conn.execute("SELECT value FROM client_meta WHERE key='schema_version'").fetchone()
    return None if row is None else int(row[0])


def init_client_db(conn: sqlite3.Connection) -> None:
    """Idempotent (A3). Each version step adds tables or columns, except version 8, which removes one table."""
    version = stored_client_version(conn)
    if version is not None and version > CLIENT_SCHEMA_VERSION:
        raise RuntimeError(f"client.db schema is newer than this code: actual={version}, expected<={CLIENT_SCHEMA_VERSION}")
    conn.execute("CREATE TABLE IF NOT EXISTS client_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    _migrate_v7_linked_kb_id(conn)
    _migrate_v1(conn)
    _migrate_v2(conn)
    _migrate_v3(conn)
    _migrate_v4(conn)
    _migrate_v5(conn)
    _migrate_v6(conn)
    _migrate_v8_drop_account_settings(conn)
    _migrate_v9(conn)
    _migrate_v10(conn)
    _migrate_v11(conn)
    _migrate_v12(conn)
    _migrate_v13(conn)
    _migrate_v14(conn)
    _migrate_v15(conn)
    _migrate_v16(conn)
    _migrate_v17(conn)
    _migrate_v18(conn)
    _migrate_v19(conn)
    _migrate_v20(conn)
    _migrate_v21(conn)
    _migrate_v22(conn)
    _migrate_v23(conn)
    _migrate_v24(conn)
    _migrate_v25(conn)
    _migrate_v26(conn)
    _migrate_v27(conn)
    _migrate_v28(conn)
    conn.execute("INSERT INTO client_meta (key, value) VALUES ('schema_version', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (str(CLIENT_SCHEMA_VERSION),))
    conn.execute("INSERT INTO client_meta (key, value) VALUES ('schema_lineage', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (CLIENT_SCHEMA_LINEAGE,))
    conn.commit()


def _migrate_v7_linked_kb_id(conn: sqlite3.Connection) -> None:
    """v7 (SHARED_KNOWLEDGE_BASES_AND_THEMES_DESIGN.md Section 5.1): the column ``linked_theme_id`` becomes ``linked_kb_id`` with its values. Idempotent (A3).

    The step runs first, because the later steps already use the new name.
    """
    tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchall()]
    for table in tables:
        cols = {r[1] for r in conn.execute(f'PRAGMA table_info("{table}")')}
        if "linked_theme_id" in cols and "linked_kb_id" not in cols:
            conn.execute(f'ALTER TABLE "{table}" RENAME COLUMN linked_theme_id TO linked_kb_id')


def _migrate_v8_drop_account_settings(conn: sqlite3.Connection) -> None:
    """v8: remove ``federation_account_settings`` (the retention of an account). Idempotent (A3).

    The retention of received posts is a right of the server admin only (owner decision 2026-11-18). A row of the table was only a shorter retention that an account chose; the server value replaces it, thus the step removes the table and logs the count of the values that it removes.
    """
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='federation_account_settings'").fetchone() is None:
        return
    count = int(conn.execute("SELECT COUNT(*) FROM federation_account_settings WHERE retention_days IS NOT NULL").fetchone()[0])
    conn.execute("DROP TABLE federation_account_settings")
    if count:
        logger.warning("client.db v8: removed %d account retention values; the server retention applies to each account", count)


def _migrate_v1(conn: sqlite3.Connection) -> None:
    # Feeds (FEDERATION_REMOTE_READING_DESIGN.md Section 1.3 rule 7). Same columns and IDs as claire.db version 21; account_id is a value.
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS feed_subscriptions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            account_id INTEGER NOT NULL,
            url TEXT NOT NULL,
            site_url TEXT,
            title TEXT NOT NULL DEFAULT '',
            folder TEXT NOT NULL DEFAULT '',
            format TEXT CHECK (format IS NULL OR format IN ('rss', 'atom', 'json')),
            etag TEXT,
            last_modified TEXT,
            websub_hub TEXT,
            websub_topic TEXT,
            last_polled_at REAL,
            last_success_at REAL,
            next_poll_at REAL,
            last_status INTEGER,
            last_error TEXT,
            failure_count INTEGER NOT NULL DEFAULT 0,
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL,
            UNIQUE (account_id, url)
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_feed_subscriptions_next_poll ON feed_subscriptions(next_poll_at)")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS feed_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            account_id INTEGER NOT NULL,
            feed_id INTEGER NOT NULL REFERENCES feed_subscriptions(id) ON DELETE CASCADE,
            item_key TEXT NOT NULL,
            url TEXT,
            title TEXT NOT NULL DEFAULT '',
            author TEXT,
            summary TEXT,
            content TEXT,
            categories TEXT NOT NULL DEFAULT '[]',
            language TEXT,
            published_at REAL,
            modified_at REAL,
            fetched_at REAL NOT NULL,
            unread INTEGER NOT NULL DEFAULT 1 CHECK (unread IN (0, 1)),
            starred INTEGER NOT NULL DEFAULT 0 CHECK (starred IN (0, 1)),
            linked_kb_id INTEGER,
            linked_doc_id TEXT,
            UNIQUE (feed_id, item_key)
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_feed_items_account ON feed_items(account_id, id)")
    # Follows (Section 7.1).
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS federation_following (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            account_id INTEGER NOT NULL,
            request TEXT NOT NULL,
            actor_iri TEXT,
            actor_type TEXT,
            inbox_iri TEXT,
            shared_inbox_iri TEXT,
            display_name TEXT,
            state TEXT NOT NULL CHECK (state IN ('pending', 'accepted', 'rejected')),
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL,
            UNIQUE (account_id, actor_iri)
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_federation_following_actor ON federation_following(actor_iri)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_federation_following_account ON federation_following(account_id, id)")
    kinds = ", ".join(f"'{k}'" for k in CLIENT_OUTBOX_KINDS)
    conn.execute(
        f"""
        CREATE TABLE IF NOT EXISTS federation_client_outbox (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            account_id INTEGER NOT NULL,
            kind TEXT NOT NULL CHECK (kind IN ({kinds})),
            target_iri TEXT,
            ref_id INTEGER,
            status TEXT NOT NULL CHECK (status IN ('pending', 'handed_off', 'rejected')),
            lease_until REAL,
            error_code TEXT,
            created_at REAL NOT NULL,
            handed_off_at REAL,
            payload_json TEXT
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_federation_client_outbox_ready ON federation_client_outbox(status, id)")


def _timeline_items_ddl(table_name: str, *, if_not_exists: bool = False) -> str:
    clause = "CREATE TABLE IF NOT EXISTS" if if_not_exists else "CREATE TABLE"
    return f"""
        {clause} {table_name} (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            account_id INTEGER NOT NULL,
            object_iri TEXT NOT NULL,
            url TEXT,
            object_type TEXT NOT NULL,
            author_iri TEXT NOT NULL,
            author_json TEXT NOT NULL,
            announced_by_iri TEXT,
            announced_by_json TEXT,
            name TEXT,
            summary TEXT,
            sensitive INTEGER NOT NULL DEFAULT 0,
            content_html TEXT NOT NULL,
            language TEXT,
            attachments_json TEXT NOT NULL DEFAULT '[]',
            context_iri TEXT,
            in_reply_to_iri TEXT,
            in_timeline INTEGER NOT NULL DEFAULT 1,
            published_at REAL,
            updated_at REAL,
            received_at REAL NOT NULL,
            unread INTEGER NOT NULL DEFAULT 1,
            starred INTEGER NOT NULL DEFAULT 0,
            linked_kb_id INTEGER,
            linked_doc_id TEXT,
            mention INTEGER NOT NULL DEFAULT 0,
            quote_of_iri TEXT,
            favourited INTEGER NOT NULL DEFAULT 0,
            boosted INTEGER NOT NULL DEFAULT 0,
            filled INTEGER NOT NULL DEFAULT 0,
            quote_authorized INTEGER CHECK (quote_authorized IS NULL OR quote_authorized IN (0, 1)),
            poll_json TEXT,
            visibility TEXT NOT NULL DEFAULT 'public' CHECK (visibility IN ('public','unlisted','followers','direct','kb')),
            target_kb_iri TEXT,
            direct_recipients_json TEXT NOT NULL DEFAULT '[]',
            tags_json TEXT NOT NULL DEFAULT '[]',
            UNIQUE (account_id, object_iri)
        )
        """


def _ensure_timeline_indexes(conn: sqlite3.Connection) -> None:
    conn.execute("CREATE INDEX IF NOT EXISTS idx_federation_timeline_account ON federation_timeline_items(account_id, received_at DESC)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_federation_timeline_object ON federation_timeline_items(object_iri)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_federation_timeline_thread ON federation_timeline_items(account_id, context_iri)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_federation_timeline_reply ON federation_timeline_items(in_reply_to_iri)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_federation_timeline_visibility ON federation_timeline_items(account_id, visibility, id DESC)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_federation_timeline_kb ON federation_timeline_items(account_id, target_kb_iri, id DESC)")


def _federation_notes_ddl(table_name: str, *, if_not_exists: bool = False) -> str:
    clause = "CREATE TABLE IF NOT EXISTS" if if_not_exists else "CREATE TABLE"
    states = ", ".join(f"'{s}'" for s in QUOTE_STATES)
    policies = ", ".join(f"'{p}'" for p in QUOTE_POLICIES)
    return f"""
        {clause} {table_name} (
            public_id INTEGER PRIMARY KEY,
            account_id INTEGER NOT NULL,
            in_reply_to_iri TEXT,
            audience_iri TEXT,
            content_text TEXT NOT NULL,
            content_html TEXT NOT NULL,
            mentions_json TEXT NOT NULL DEFAULT '[]',
            summary TEXT,
            sensitive INTEGER NOT NULL DEFAULT 0,
            language TEXT,
            tags_json TEXT NOT NULL DEFAULT '[]',
            edited_at REAL,
            published_at REAL NOT NULL,
            updated_at REAL NOT NULL,
            deleted_at REAL,
            quote_of_iri TEXT,
            quote_author_iri TEXT,
            quote_state TEXT CHECK (quote_state IS NULL OR quote_state IN ({states})),
            quote_authorization_iri TEXT,
            quote_policy TEXT NOT NULL DEFAULT 'public' CHECK (quote_policy IN ({policies})),
            attachments_json TEXT NOT NULL DEFAULT '[]',
            poll_json TEXT,
            portable_path TEXT,
            visibility TEXT NOT NULL DEFAULT 'public' CHECK (visibility IN ('public','unlisted','followers','direct','kb')),
            target_kb_id INTEGER,
            target_kb_iri TEXT,
            direct_recipients_json TEXT NOT NULL DEFAULT '[]',
            pinned_at REAL
        )
        """


def _ensure_note_indexes(conn: sqlite3.Connection) -> None:
    conn.execute("CREATE INDEX IF NOT EXISTS idx_federation_notes_account ON federation_notes(account_id, public_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_federation_notes_reply ON federation_notes(in_reply_to_iri)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_federation_notes_portable_path ON federation_notes(account_id, portable_path) WHERE portable_path IS NOT NULL")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_federation_notes_pinned ON federation_notes(account_id, pinned_at)")


def _migrate_v2(conn: sqlite3.Connection) -> None:
    # Received posts of an account (Section 7.1). The key is (account_id, object_iri) (Section 6.4 rule 3). content_html is raw: only the render route sanitizes it (Section 8).
    conn.execute(_timeline_items_ddl("federation_timeline_items", if_not_exists=True))
    conn.execute("CREATE INDEX IF NOT EXISTS idx_federation_timeline_account ON federation_timeline_items(account_id, received_at DESC)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_federation_timeline_object ON federation_timeline_items(object_iri)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_federation_timeline_thread ON federation_timeline_items(account_id, context_iri)")


def _migrate_v3(conn: sqlite3.Connection) -> None:
    # Records of the media cache (Section 7.2, unit FP4-7). One row for each remote URL, for all accounts: the media of one post goes to many accounts. The file is in the media store under ``remote/{url_hash}``.
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS federation_media_cache (
            url_hash TEXT PRIMARY KEY,
            remote_url TEXT NOT NULL,
            store_key TEXT,
            media_type TEXT,
            byte_size INTEGER,
            state TEXT NOT NULL CHECK (state IN ('new', 'stored', 'failed', 'too_large')),
            fetched_at REAL,
            last_access_at REAL,
            fallback_gateways_json TEXT NOT NULL DEFAULT '[]'
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_federation_media_cache_access ON federation_media_cache(last_access_at)")


def _migrate_v4(conn: sqlite3.Connection) -> None:
    # Reactions of remote actors to an object of an account (Section 6.6 rule 3, unit FP4-8). One row for each actor and kind, so that an Undo removes it. The counter of an object is the number of its rows.
    # account_id is the owner of the object: the account purge deletes by it, and the object tables are in claire.db.
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS federation_object_reactions (
            object_public_id INTEGER NOT NULL,
            account_id INTEGER NOT NULL,
            kind TEXT NOT NULL CHECK (kind IN ('like', 'announce', 'quote')),
            actor_iri TEXT NOT NULL,
            activity_iri TEXT NOT NULL,
            received_at REAL NOT NULL,
            PRIMARY KEY (object_public_id, kind, actor_iri)
        )
        """
    )
    # Automatic notices for non-public messages (Section 6.2 rule 4). Claire keeps the sender and the time of the last notice only, and no content. count is the number of non-public messages of the sender.
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS federation_auto_replies (
            account_id INTEGER NOT NULL,
            sender_iri TEXT NOT NULL,
            last_sent_at REAL NOT NULL,
            count INTEGER NOT NULL DEFAULT 1,
            PRIMARY KEY (account_id, sender_iri)
        )
        """
    )


def _migrate_v5(conn: sqlite3.Connection) -> None:
    # Own notes of an account (Section 5.4, unit FP4-9). public_id is in the number space of the published documents of claire.db (RT7): the object path is /ap/objects/{public_id} for the two.
    # content_html is made and sanitized by Claire from content_text. deleted_at is the tombstone of the note: the row stays without content, and the object path gives 410.
    conn.execute(_federation_notes_ddl("federation_notes", if_not_exists=True))
    conn.execute("CREATE INDEX IF NOT EXISTS idx_federation_notes_account ON federation_notes(account_id, public_id)")


def _migrate_v6(conn: sqlite3.Connection) -> None:
    # Quotes (FEP-044f, Section 5.4 rules 5 and 6, unit FP4-9Q). Each column is added only when it is absent, so that a second run changes nothing (A3). The rows of version 5 get no quote and the policy ``public``.
    # quote_of_iri, quote_author_iri: the quoted object and its author (the only actor whose answer changes quote_state). quote_authorization_iri: the QuoteAuthorization of an approved quote; a Delete of it by the author makes the quote ``revoked``.
    states = ", ".join(f"'{s}'" for s in QUOTE_STATES)
    policies = ", ".join(f"'{p}'" for p in QUOTE_POLICIES)
    present = {row[1] for row in conn.execute("PRAGMA table_info(federation_notes)")}
    for column, definition in (
        ("quote_of_iri", "TEXT"),
        ("quote_author_iri", "TEXT"),
        ("quote_state", f"TEXT CHECK (quote_state IS NULL OR quote_state IN ({states}))"),
        ("quote_authorization_iri", "TEXT"),
        ("quote_policy", f"TEXT NOT NULL DEFAULT 'public' CHECK (quote_policy IN ({policies}))"),
    ):
        if column not in present:
            conn.execute(f"ALTER TABLE federation_notes ADD COLUMN {column} {definition}")
    # Requests of remote actors to quote an own object (a note or a published document), and their results (Section 6.6 rule 5). The row of an approved request is the QuoteAuthorization at /ap/quote-authorizations/{id}.
    # account_id is the owner of the object: the account purge deletes by it. request_iri is the ID of the QuoteRequest: the Accept or the Reject refers to it.
    conn.execute(
        f"""
        CREATE TABLE IF NOT EXISTS federation_quote_authorizations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            account_id INTEGER NOT NULL,
            object_public_id INTEGER NOT NULL,
            quoting_object_iri TEXT NOT NULL,
            quoting_actor_iri TEXT NOT NULL,
            request_iri TEXT NOT NULL,
            state TEXT NOT NULL CHECK (state IN ({states})),
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL,
            UNIQUE (object_public_id, quoting_object_iri)
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_federation_quote_authorizations_account ON federation_quote_authorizations(account_id, state, id)")


def _migrate_v15(conn: sqlite3.Connection) -> None:
    """v15 (FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md FNU2a): add ``quote_authorized`` to ``federation_timeline_items``. Idempotent."""
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='federation_timeline_items'").fetchone() is None:
        return
    cols = {str(row[1]) for row in conn.execute("PRAGMA table_info(federation_timeline_items)")}
    if "quote_authorized" not in cols:
        conn.execute("ALTER TABLE federation_timeline_items ADD COLUMN quote_authorized INTEGER CHECK (quote_authorized IS NULL OR quote_authorized IN (0, 1))")


def _migrate_v16(conn: sqlite3.Connection) -> None:
    """v16 (FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md FNU2b): add ``federation_account_blocks`` and extend ``federation_client_outbox`` with ``block``, ``unblock``, ``flag``, and ``payload_json``. Idempotent."""
    row = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='federation_client_outbox'").fetchone()
    if row is not None:
        outbox_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(federation_client_outbox)")}
        if "'flag'" not in str(row[0]) or "payload_json" not in outbox_cols:
            kinds = ", ".join(f"'{k}'" for k in CLIENT_OUTBOX_KINDS)
            payload_select = "payload_json" if "payload_json" in outbox_cols else "NULL"
            conn.execute("DROP TABLE IF EXISTS federation_client_outbox_v16_new")
            conn.execute(
                f"""
                CREATE TABLE federation_client_outbox_v16_new (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    account_id INTEGER NOT NULL,
                    kind TEXT NOT NULL CHECK (kind IN ({kinds})),
                    target_iri TEXT,
                    ref_id INTEGER,
                    status TEXT NOT NULL CHECK (status IN ('pending', 'handed_off', 'rejected')),
                    lease_until REAL,
                    error_code TEXT,
                    created_at REAL NOT NULL,
                    handed_off_at REAL,
                    payload_json TEXT
                )
                """
            )
            base_cols = "id, account_id, kind, target_iri, ref_id, status, lease_until, error_code, created_at, handed_off_at"
            conn.execute(f"INSERT INTO federation_client_outbox_v16_new ({base_cols}, payload_json) SELECT {base_cols}, {payload_select} FROM federation_client_outbox")
            conn.execute("DROP TABLE federation_client_outbox")
            conn.execute("ALTER TABLE federation_client_outbox_v16_new RENAME TO federation_client_outbox")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_federation_client_outbox_ready ON federation_client_outbox(status, id)")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS federation_account_blocks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            account_id INTEGER NOT NULL,
            request TEXT NOT NULL,
            actor_iri TEXT,
            display_name TEXT,
            created_at REAL NOT NULL
        )
        """
    )
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_federation_account_blocks_actor ON federation_account_blocks(account_id, actor_iri) WHERE actor_iri IS NOT NULL")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_federation_account_blocks_request ON federation_account_blocks(account_id, request)")


def _migrate_v17(conn: sqlite3.Connection) -> None:
    """v17 (FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md FNU2c-1): add federation_media_uploads and federation_notes.attachments_json. Idempotent."""
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='federation_notes'").fetchone() is not None:
        note_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(federation_notes)")}
        if "attachments_json" not in note_cols:
            conn.execute("ALTER TABLE federation_notes ADD COLUMN attachments_json TEXT NOT NULL DEFAULT '[]'")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS federation_media_uploads (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            public_id TEXT NOT NULL UNIQUE,
            account_id INTEGER NOT NULL,
            kind TEXT NOT NULL CHECK (kind IN ('image', 'video', 'audio')),
            status TEXT NOT NULL CHECK (status IN ('queued', 'processing', 'ready', 'failed')),
            store_key TEXT,
            poster_key TEXT,
            media_type TEXT,
            byte_size INTEGER,
            width INTEGER,
            height INTEGER,
            duration_seconds REAL,
            blurhash TEXT,
            alt_text TEXT NOT NULL DEFAULT '',
            focal_x REAL,
            focal_y REAL,
            note_public_id INTEGER,
            error_code TEXT,
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_federation_media_uploads_account ON federation_media_uploads(account_id, id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_federation_media_uploads_note ON federation_media_uploads(note_public_id)")


def _migrate_v18(conn: sqlite3.Connection) -> None:
    """v18 (FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md FNU2d): add poll_json columns, federation_poll_votes table, and vote outbox kind. Idempotent."""
    row = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='federation_client_outbox'").fetchone()
    if row is not None and "'vote'" not in str(row[0]):
        kinds = ", ".join(f"'{k}'" for k in CLIENT_OUTBOX_KINDS)
        conn.execute("DROP TABLE IF EXISTS federation_client_outbox_v18_new")
        conn.execute(
            f"""
            CREATE TABLE federation_client_outbox_v18_new (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                account_id INTEGER NOT NULL,
                kind TEXT NOT NULL CHECK (kind IN ({kinds})),
                target_iri TEXT,
                ref_id INTEGER,
                status TEXT NOT NULL CHECK (status IN ('pending', 'handed_off', 'rejected')),
                lease_until REAL,
                error_code TEXT,
                created_at REAL NOT NULL,
                handed_off_at REAL,
                payload_json TEXT
            )
            """
        )
        cols = "id, account_id, kind, target_iri, ref_id, status, lease_until, error_code, created_at, handed_off_at, payload_json"
        conn.execute(f"INSERT INTO federation_client_outbox_v18_new ({cols}) SELECT {cols} FROM federation_client_outbox")
        conn.execute("DROP TABLE federation_client_outbox")
        conn.execute("ALTER TABLE federation_client_outbox_v18_new RENAME TO federation_client_outbox")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_federation_client_outbox_ready ON federation_client_outbox(status, id)")
    for table in ("federation_timeline_items", "federation_notes"):
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is not None:
            t_cols = {str(r[1]) for r in conn.execute(f"PRAGMA table_info({table})")}
            if "poll_json" not in t_cols:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN poll_json TEXT")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS federation_poll_votes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            account_id INTEGER NOT NULL,
            note_public_id INTEGER,
            object_iri TEXT NOT NULL,
            voter_iri TEXT NOT NULL,
            option_index INTEGER NOT NULL CHECK (option_index >= 0),
            activity_iri TEXT,
            created_at REAL NOT NULL,
            UNIQUE (account_id, object_iri, voter_iri, option_index)
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_federation_poll_votes_note ON federation_poll_votes(note_public_id, option_index)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_federation_poll_votes_voter ON federation_poll_votes(account_id, object_iri, voter_iri)")


def _migrate_v19(conn: sqlite3.Connection) -> None:
    """v19 (FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md FNU3a): add portable_path to federation_notes. Idempotent."""
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='federation_notes'").fetchone() is not None:
        note_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(federation_notes)")}
        if "portable_path" not in note_cols:
            conn.execute("ALTER TABLE federation_notes ADD COLUMN portable_path TEXT")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_federation_notes_portable_path ON federation_notes(account_id, portable_path) WHERE portable_path IS NOT NULL")


def _migrate_v20(conn: sqlite3.Connection) -> None:
    """v20 (FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md FNU3b): add digest_multibase and poster_digest_multibase to federation_media_uploads. Idempotent."""
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='federation_media_uploads'").fetchone() is not None:
        cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(federation_media_uploads)")}
        if "digest_multibase" not in cols:
            conn.execute("ALTER TABLE federation_media_uploads ADD COLUMN digest_multibase TEXT")
        if "poster_digest_multibase" not in cols:
            conn.execute("ALTER TABLE federation_media_uploads ADD COLUMN poster_digest_multibase TEXT")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_federation_media_uploads_digest ON federation_media_uploads(digest_multibase) WHERE digest_multibase IS NOT NULL")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_federation_media_uploads_poster_digest ON federation_media_uploads(poster_digest_multibase) WHERE poster_digest_multibase IS NOT NULL")


def _migrate_v21(conn: sqlite3.Connection) -> None:
    """v21 (FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md FNU4): add ``translation_usage`` and ``translation_account_settings`` (``store.translations``). The table ``translation_cache`` of this version is not made any more: version 23 replaces it. Idempotent."""
    from . import translations

    translations.ensure_schema(conn)


def _migrate_v22(conn: sqlite3.Connection) -> None:
    """v22 (FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md FNU5): add ``mastodon_api_actors`` and ``mastodon_api_markers`` (``store.mastodon_api``). Idempotent."""
    from . import mastodon_api

    mastodon_api.ensure_schema(conn)


def _migrate_v23(conn: sqlite3.Connection) -> None:
    """v23 (FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md FNU4, owner instruction 2026-12-13): add ``stored_translations`` (the translation of an object, kept while the object is on this server) and remove ``translation_cache`` of version 21 (``store.translations.ensure_stored_schema``). Idempotent."""
    from . import translations

    translations.ensure_stored_schema(conn)


def _migrate_v24(conn: sqlite3.Connection) -> None:
    """v24: add ``federation_remote_actors`` canonical remote actor profile cache (``store.federation_actors.ensure_schema``). Idempotent."""
    from . import federation_actors

    federation_actors.ensure_schema(conn)


def _migrate_v25(conn: sqlite3.Connection) -> None:
    """v25 (FNU6): add audience/visibility columns to ``federation_notes`` and ``federation_timeline_items``, and add Wave 3 translation schema (``stored_translations.source_updated_at``, ``private_translations``, ``remote_object_translations``). Idempotent."""
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='federation_notes'").fetchone() is not None:
        note_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(federation_notes)")}
        for column, definition in (
            ("visibility", "TEXT NOT NULL DEFAULT 'public' CHECK (visibility IN ('public','followers','direct','kb'))"),
            ("target_kb_id", "INTEGER"),
            ("target_kb_iri", "TEXT"),
            ("direct_recipients_json", "TEXT NOT NULL DEFAULT '[]'"),
        ):
            if column not in note_cols:
                conn.execute(f"ALTER TABLE federation_notes ADD COLUMN {column} {definition}")
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='federation_timeline_items'").fetchone() is not None:
        tl_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(federation_timeline_items)")}
        for column, definition in (
            ("visibility", "TEXT NOT NULL DEFAULT 'public' CHECK (visibility IN ('public','followers','direct','kb'))"),
            ("target_kb_iri", "TEXT"),
            ("direct_recipients_json", "TEXT NOT NULL DEFAULT '[]'"),
        ):
            if column not in tl_cols:
                conn.execute(f"ALTER TABLE federation_timeline_items ADD COLUMN {column} {definition}")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_federation_timeline_visibility ON federation_timeline_items(account_id, visibility, id DESC)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_federation_timeline_kb ON federation_timeline_items(account_id, target_kb_iri, id DESC)")
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='stored_translations'").fetchone() is not None:
        st_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(stored_translations)")}
        if "source_updated_at" not in st_cols:
            conn.execute("ALTER TABLE stored_translations ADD COLUMN source_updated_at REAL")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS private_translations (
            account_id INTEGER NOT NULL,
            object_iri TEXT NOT NULL,
            part TEXT NOT NULL,
            target_language TEXT NOT NULL,
            source_hash TEXT NOT NULL,
            source_language TEXT,
            provider TEXT,
            texts_json TEXT NOT NULL,
            characters INTEGER NOT NULL,
            created_at REAL NOT NULL,
            last_used_at REAL NOT NULL,
            PRIMARY KEY (account_id, object_iri, part, target_language)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS remote_object_translations (
            scope_key TEXT NOT NULL,
            object_iri TEXT NOT NULL,
            target_language TEXT NOT NULL,
            origin TEXT NOT NULL CHECK (origin IN ('fep22cd','langmap')),
            source_updated TEXT,
            translator_iri TEXT,
            name TEXT,
            summary TEXT,
            content_html TEXT NOT NULL DEFAULT '',
            poll_options_json TEXT NOT NULL DEFAULT '[]',
            attachment_names_json TEXT NOT NULL DEFAULT '[]',
            updated_at REAL NOT NULL,
            PRIMARY KEY (scope_key, object_iri, target_language)
        )
        """
    )


def _migrate_v26(conn: sqlite3.Connection) -> None:
    """v26 (FNU7): expand visibility CHECK with 'unlisted', add federation_notes.pinned_at, federation_media_cache.fallback_gateways_json, and federation_remote_actors.gateways_json. Idempotent."""
    note_row = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='federation_notes'").fetchone()
    if note_row is not None:
        note_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(federation_notes)")}
        if "'unlisted'" not in str(note_row[0]) or "pinned_at" not in note_cols:
            conn.execute("DROP TABLE IF EXISTS federation_notes_v26_new")
            conn.execute(_federation_notes_ddl("federation_notes_v26_new"))
            note_target_cols = (
                "public_id", "account_id", "in_reply_to_iri", "audience_iri", "content_text", "content_html",
                "mentions_json", "summary", "sensitive", "language", "tags_json", "edited_at", "published_at",
                "updated_at", "deleted_at", "quote_of_iri", "quote_author_iri", "quote_state",
                "quote_authorization_iri", "quote_policy", "attachments_json", "poll_json", "portable_path",
                "visibility", "target_kb_id", "target_kb_iri", "direct_recipients_json", "pinned_at",
            )
            defaults = {
                "mentions_json": "'[]'", "sensitive": "0", "tags_json": "'[]'", "quote_policy": "'public'",
                "attachments_json": "'[]'", "visibility": "'public'", "direct_recipients_json": "'[]'",
            }
            select_exprs = ", ".join(col if col in note_cols else defaults.get(col, "NULL") for col in note_target_cols)
            cols_sql = ", ".join(note_target_cols)
            conn.execute(f"INSERT INTO federation_notes_v26_new ({cols_sql}) SELECT {select_exprs} FROM federation_notes")
            conn.execute("DROP TABLE federation_notes")
            conn.execute("ALTER TABLE federation_notes_v26_new RENAME TO federation_notes")
        _ensure_note_indexes(conn)

    tl_row = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='federation_timeline_items'").fetchone()
    if tl_row is not None:
        tl_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(federation_timeline_items)")}
        if "'unlisted'" not in str(tl_row[0]):
            conn.execute("DROP TABLE IF EXISTS federation_timeline_items_v26_new")
            conn.execute(_timeline_items_ddl("federation_timeline_items_v26_new"))
            tl_target_cols = (
                "id", "account_id", "object_iri", "url", "object_type", "author_iri", "author_json",
                "announced_by_iri", "announced_by_json", "name", "summary", "sensitive", "content_html",
                "language", "attachments_json", "context_iri", "in_reply_to_iri", "in_timeline",
                "published_at", "updated_at", "received_at", "unread", "starred", "linked_kb_id",
                "linked_doc_id", "mention", "quote_of_iri", "favourited", "boosted", "filled",
                "quote_authorized", "poll_json", "visibility", "target_kb_iri", "direct_recipients_json", "tags_json",
            )
            tl_defaults = {
                "sensitive": "0", "attachments_json": "'[]'", "in_timeline": "1", "unread": "1",
                "starred": "0", "mention": "0", "favourited": "0", "boosted": "0", "filled": "0",
                "visibility": "'public'", "direct_recipients_json": "'[]'", "tags_json": "'[]'",
            }
            select_exprs = ", ".join(col if col in tl_cols else tl_defaults.get(col, "NULL") for col in tl_target_cols)
            cols_sql = ", ".join(tl_target_cols)
            conn.execute(f"INSERT INTO federation_timeline_items_v26_new ({cols_sql}) SELECT {select_exprs} FROM federation_timeline_items")
            conn.execute("DROP TABLE federation_timeline_items")
            conn.execute("ALTER TABLE federation_timeline_items_v26_new RENAME TO federation_timeline_items")
        _ensure_timeline_indexes(conn)

    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='federation_media_cache'").fetchone() is not None:
        media_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(federation_media_cache)")}
        if "fallback_gateways_json" not in media_cols:
            conn.execute("ALTER TABLE federation_media_cache ADD COLUMN fallback_gateways_json TEXT NOT NULL DEFAULT '[]'")

    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='federation_remote_actors'").fetchone() is not None:
        actor_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(federation_remote_actors)")}
        if "gateways_json" not in actor_cols:
            conn.execute("ALTER TABLE federation_remote_actors ADD COLUMN gateways_json TEXT NOT NULL DEFAULT '[]'")


def _migrate_v27(conn: sqlite3.Connection) -> None:
    """v27: add ``federation_lists``, ``federation_list_members``, ``federation_saved_views``, and ``federation_timeline_items.tags_json``. Idempotent."""
    import json
    from . import federation_client as client_store
    from . import federation_lists

    federation_lists.ensure_schema(conn)
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='federation_timeline_items'").fetchone() is not None:
        tl_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(federation_timeline_items)")}
        added_tags = "tags_json" not in tl_cols
        if added_tags:
            conn.execute("ALTER TABLE federation_timeline_items ADD COLUMN tags_json TEXT NOT NULL DEFAULT '[]'")
        if added_tags:
            note_tags: dict[str, list[str]] = {}
            if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='federation_notes'").fetchone() is not None:
                for pid, raw_tags in conn.execute("SELECT public_id, tags_json FROM federation_notes WHERE deleted_at IS NULL AND tags_json != '[]'").fetchall():
                    try:
                        parsed = json.loads(str(raw_tags))
                    except ValueError:
                        continue
                    if isinstance(parsed, list) and parsed:
                        note_tags[f"/ap/objects/{int(pid)}"] = [str(t) for t in parsed if isinstance(t, str)]
            rows = conn.execute("SELECT id, object_iri, content_html FROM federation_timeline_items WHERE tags_json='[]'").fetchall()
            for item_id, obj_iri, content_html in rows:
                explicit: list[str] | None = None
                iri_str = str(obj_iri or "")
                idx = iri_str.find("/ap/objects/")
                if idx >= 0:
                    explicit = note_tags.get(iri_str[idx:])
                extracted = client_store.normalize_tags(explicit, str(content_html or ""))
                if extracted:
                    conn.execute("UPDATE federation_timeline_items SET tags_json=? WHERE id=?", (json.dumps(extracted, ensure_ascii=False), int(item_id)))


def _migrate_v28(conn: sqlite3.Connection) -> None:
    """v28: add nullable ``feed_items.language`` with strict zero backfill. Idempotent."""
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='feed_items'").fetchone() is not None:
        cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(feed_items)")}
        if "language" not in cols:
            conn.execute("ALTER TABLE feed_items ADD COLUMN language TEXT")


def _migrate_v14(conn: sqlite3.Connection) -> None:
    """v14 (USER_HOME_THREADS_DESIGN.md Section 3.1): add ``ancestor`` to ``federation_opinions.kind``. Idempotent."""
    row = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='federation_opinions'").fetchone()
    if row is None or "'ancestor'" in str(row[0]):
        return
    cols = "object_iri, opinion_iri, parent_iri, kind, source, author_iri, author_name, author_handle, url, content_html, attachments_json, language, summary, sensitive, published, updated, fetched_at, hidden_at, hidden_by"
    conn.execute("DROP TABLE IF EXISTS federation_opinions_v14_new")
    conn.execute(
        """
        CREATE TABLE federation_opinions_v14_new (
            object_iri TEXT NOT NULL,
            opinion_iri TEXT NOT NULL,
            parent_iri TEXT NOT NULL,
            kind TEXT NOT NULL CHECK (kind IN ('reply', 'quote', 'ancestor')),
            source TEXT NOT NULL CHECK (source IN ('delivered', 'fetched')),
            author_iri TEXT NOT NULL,
            author_name TEXT,
            author_handle TEXT,
            url TEXT,
            content_html TEXT NOT NULL,
            attachments_json TEXT NOT NULL DEFAULT '[]',
            language TEXT,
            summary TEXT,
            sensitive INTEGER NOT NULL DEFAULT 0,
            published REAL,
            updated REAL,
            fetched_at REAL NOT NULL,
            hidden_at REAL,
            hidden_by INTEGER,
            PRIMARY KEY (object_iri, opinion_iri)
        )
        """
    )
    conn.execute(f"INSERT INTO federation_opinions_v14_new ({cols}) SELECT {cols} FROM federation_opinions")
    conn.execute("DROP TABLE federation_opinions")
    conn.execute("ALTER TABLE federation_opinions_v14_new RENAME TO federation_opinions")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_federation_opinions_parent ON federation_opinions(object_iri, parent_iri)")


def _migrate_v13(conn: sqlite3.Connection) -> None:
    # The fill of recent posts after a follow (DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md Section 5.13, phase E10a): the table of the fills and the mark ``filled`` of a timeline item.
    from . import federation_fills

    federation_fills.ensure_schema(conn)
    federation_fills.add_filled_column(conn)


def _migrate_v12(conn: sqlite3.Connection) -> None:
    # The attachments of an opinion for its formatted view in a frame (DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md Section 5.11 D2, phase E7e). A table that version 11 made gets the column; the rows get an empty list.
    from . import federation_opinions

    federation_opinions.add_attachments_column(conn)


def _migrate_v11(conn: sqlite3.Connection) -> None:
    # The opinions of published objects and their fetches (DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md Section 5.11 C, phase E7a). The rows are of the server; the module ``federation_opinions`` owns the tables.
    from . import federation_opinions

    federation_opinions.ensure_schema(conn)


def _migrate_v10(conn: sqlite3.Connection) -> None:
    # The ``replies`` collection of an own object (DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md Section 5.11 A, phase E6) reads the posts and the notes by their reply target.
    # An index is made only on a table that exists: the steps of versions 2 and 5 make the two tables before this step.
    for index, table in (("idx_federation_timeline_reply", "federation_timeline_items"), ("idx_federation_notes_reply", "federation_notes")):
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is not None:
            conn.execute(f"CREATE INDEX IF NOT EXISTS {index} ON {table}(in_reply_to_iri)")


def _migrate_v9(conn: sqlite3.Connection) -> None:
    # Notifications and Web Push (PWA_NOTIFICATION_DESIGN.md PN1). A notification stores the kind and its parameters; the text comes from the catalog at the read or the send.
    # group_key: while a row of the same account, kind, and group is not read, a new event changes that row (count, params_json, updated_at) and makes no second row. The partial unique index holds this rule.
    # pushed_at: the last time that the sender sent the row to a push service (the 60 s rule of PN3).
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS notifications (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            account_id INTEGER NOT NULL,
            kind TEXT NOT NULL,
            params_json TEXT NOT NULL DEFAULT '{}',
            target_path TEXT NOT NULL,
            group_key TEXT,
            count INTEGER NOT NULL DEFAULT 1,
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL,
            read_at REAL,
            pushed_at REAL
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_notifications_account ON notifications(account_id, id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_notifications_unread ON notifications(account_id) WHERE read_at IS NULL")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_notifications_group ON notifications(account_id, kind, group_key) WHERE read_at IS NULL AND group_key IS NOT NULL")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_notifications_updated ON notifications(updated_at)")
    # One browser of one account (RFC 8030). endpoint is the capability URL of the push service; p256dh and auth are the keys of the browser for the message encryption (RFC 8291).
    # session_ref is the credential identifier of the session that made the subscription: the sender deletes a subscription whose session is gone (PN3 rule 7).
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS push_subscriptions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            account_id INTEGER NOT NULL,
            endpoint TEXT NOT NULL UNIQUE,
            p256dh TEXT NOT NULL,
            auth TEXT NOT NULL,
            label TEXT NOT NULL DEFAULT '',
            session_ref TEXT NOT NULL,
            created_at REAL NOT NULL,
            last_success_at REAL,
            failure_count INTEGER NOT NULL DEFAULT 0,
            last_error TEXT
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_push_subscriptions_account ON push_subscriptions(account_id, id)")
    # One message that waits for one subscription. A row goes when the send is done or is given up.
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS push_queue (
            notification_id INTEGER NOT NULL,
            subscription_id INTEGER NOT NULL,
            attempts INTEGER NOT NULL DEFAULT 0,
            next_attempt_at REAL NOT NULL,
            PRIMARY KEY (notification_id, subscription_id)
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_push_queue_due ON push_queue(next_attempt_at)")
    # The kinds for which the account turned Web Push off. A kind without a row sends Web Push (PN1 rule 3).
    conn.execute("CREATE TABLE IF NOT EXISTS notification_push_off (account_id INTEGER NOT NULL, kind TEXT NOT NULL, PRIMARY KEY (account_id, kind))")
    # The items of claire.db that a scan told about (PN2 rule 5). scope 'contribution': the contributions that wait for review. The first scan of a scope records the items that exist and writes the key ``notification_scan:<scope>`` to client_meta.
    conn.execute("CREATE TABLE IF NOT EXISTS notification_scan_seen (scope TEXT NOT NULL, item_id INTEGER NOT NULL, PRIMARY KEY (scope, item_id))")


def purge_account(conn: sqlite3.Connection, account_id: int) -> None:
    """Delete all client data of the account (Section 10 rule 5). No ingested document is in this file. The caller commits.

    The media cache has no account: the entries that no item uses after this deletion go at the next media cleanup (``media_proxy.remove_orphans``).
    """
    conn.execute("DELETE FROM feed_items WHERE account_id=?", (account_id,))
    conn.execute("DELETE FROM feed_subscriptions WHERE account_id=?", (account_id,))
    conn.execute("DELETE FROM federation_following WHERE account_id=?", (account_id,))
    conn.execute("DELETE FROM federation_account_blocks WHERE account_id=?", (account_id,))
    conn.execute("DELETE FROM federation_timeline_items WHERE account_id=?", (account_id,))
    conn.execute("DELETE FROM federation_client_outbox WHERE account_id=?", (account_id,))
    conn.execute("DELETE FROM federation_object_reactions WHERE account_id=?", (account_id,))
    conn.execute("DELETE FROM federation_auto_replies WHERE account_id=?", (account_id,))
    conn.execute("DELETE FROM federation_notes WHERE account_id=?", (account_id,))
    conn.execute("DELETE FROM federation_media_uploads WHERE account_id=?", (account_id,))
    conn.execute("DELETE FROM federation_poll_votes WHERE account_id=?", (account_id,))
    conn.execute("DELETE FROM federation_quote_authorizations WHERE account_id=?", (account_id,))
    conn.execute("DELETE FROM federation_fills WHERE account_id=?", (account_id,))
    conn.execute("DELETE FROM push_queue WHERE notification_id IN (SELECT id FROM notifications WHERE account_id=?) OR subscription_id IN (SELECT id FROM push_subscriptions WHERE account_id=?)", (account_id, account_id))
    conn.execute("DELETE FROM notifications WHERE account_id=?", (account_id,))
    conn.execute("DELETE FROM push_subscriptions WHERE account_id=?", (account_id,))
    conn.execute("DELETE FROM notification_push_off WHERE account_id=?", (account_id,))
    conn.execute("DELETE FROM translation_usage WHERE account_id=?", (account_id,))
    conn.execute("DELETE FROM translation_account_settings WHERE account_id=?", (account_id,))
    conn.execute("DELETE FROM private_translations WHERE account_id=?", (account_id,))
    conn.execute("DELETE FROM remote_object_translations WHERE scope_key IN (?, ?)", (str(account_id), f"account:{account_id}"))
    conn.execute("DELETE FROM mastodon_api_markers WHERE account_id=?", (account_id,))
    conn.execute("DELETE FROM mastodon_api_actors WHERE account_id=?", (account_id,))
    conn.execute("DELETE FROM federation_list_members WHERE account_id=?", (account_id,))
    conn.execute("DELETE FROM federation_lists WHERE account_id=?", (account_id,))
    conn.execute("DELETE FROM federation_saved_views WHERE account_id=?", (account_id,))


def purge_account_of_claire_db(claire_conn: sqlite3.Connection, account_id: int) -> bool:
    """Delete the client data of the account in the ``client.db`` next to the file of ``claire_conn``, and commit. Return ``False`` when ``claire_conn`` has no file (an in-memory database) or there is no ``client.db``."""
    main = next((Path(r[2]) for r in claire_conn.execute("PRAGMA database_list").fetchall() if r[1] == "main" and r[2]), None)
    if main is None or not client_db_path(main).exists():
        return False
    conn = connect_client_db(client_db_path(main))
    store_keys: list[str] = []
    try:
        # Each note of the account gets a tombstone in claire.db, as each published document does (unit FP4-9): the object path gives 410 after the purge. The caller commits claire.db.
        for public_id, deleted_at in conn.execute("SELECT public_id, deleted_at FROM federation_notes WHERE account_id=?", (account_id,)).fetchall():
            claire_conn.execute("INSERT INTO federation_tombstones (public_id, kind, gone_at) VALUES (?, 'object', ?) ON CONFLICT(public_id) DO NOTHING", (int(public_id), float(deleted_at) if deleted_at is not None else time.time()))
        for sk, pk in conn.execute("SELECT store_key, poster_key FROM federation_media_uploads WHERE account_id=?", (account_id,)).fetchall():
            if sk:
                store_keys.append(str(sk))
            if pk:
                store_keys.append(str(pk))
        purge_account(conn, account_id)
        conn.commit()
    finally:
        conn.close()
    media_root = (main.parent / "media").resolve()
    for key in store_keys:
        target = (media_root / key.lstrip("/")).resolve()
        if target.is_relative_to(media_root) and target.is_file():
            target.unlink(missing_ok=True)
    return True
