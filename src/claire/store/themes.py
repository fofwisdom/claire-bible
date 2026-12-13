"""Store of the themes: collections of knowledge bases with the same subject and the same knowledge type (SHARED_KNOWLEDGE_BASES_AND_THEMES_DESIGN.md Sections 8 and 11.2, unit CT-1). A personal knowledge base has no knowledge type and can be a member of themes of the two types (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 10).

Only this module reads and writes the tables ``themes``, ``theme_knowledge_bases``, ``theme_remote_knowledge_bases``, ``kb_signatures``, ``kb_judged_counts``, and ``kb_document_matches`` (store boundary RD27 R2).

A remote knowledge base (a record of ``knowledge_federation.remote_kbs``) can be a member of a local theme (KNOWLEDGE_FEDERATION_DESIGN.md Section 8.2). Its memberships are in ``theme_remote_knowledge_bases``, with the same columns and the same admin adjustments as a local membership. A theme number never leaves the server.

A theme number is never the number of a knowledge base, and a knowledge base number is never a theme number (Section 5.4): the generator refuses a number that the other table has and tries the next ``seq``.

The functions do not commit: the caller sets the transaction boundary.
"""

from __future__ import annotations

import sqlite3
import time
from typing import Any, Callable

from ..core import ids
from . import db as dbm

KNOWLEDGE_TYPES = ("real", "fictional")
THEME_STATES = ("active", "empty", "merged")
MEMBER_SOURCES = ("computed", "admin", "created", "fork")

_THEME_KEYS = (
    "id", "number", "label", "label_locked", "description", "knowledge_type", "state", "merged_into_theme_id",
    "top_entities", "signature", "last_activity_at", "computed_at", "created_at", "updated_at", "canonical_kb_id",
)


def _theme_select_cols(conn: sqlite3.Connection) -> str:
    cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(themes)").fetchall()}
    return ", ".join(k if k in cols else f"NULL AS {k}" for k in _THEME_KEYS)


def number_is_kb_number(conn: sqlite3.Connection, number: int) -> bool:
    return conn.execute("SELECT 1 FROM knowledge_bases WHERE number=?", (int(number),)).fetchone() is not None


def number_is_theme_number(conn: sqlite3.Connection, number: int) -> bool:
    return conn.execute("SELECT 1 FROM themes WHERE number=?", (int(number),)).fetchone() is not None


def create_theme(
    conn: sqlite3.Connection,
    *,
    label: str,
    knowledge_type: str,
    description: str = "",
    now: float | None = None,
    now_ms: Callable[[], int] | None = None,
) -> dict[str, Any]:
    """Insert one theme in the state ``empty`` (no knowledge base yet) and return it."""
    if knowledge_type not in KNOWLEDGE_TYPES:
        raise ValueError(f"invalid knowledge type: {knowledge_type!r}")
    cleaned = str(label or "").strip()
    if not cleaned:
        raise ValueError("theme label is required")
    ts = time.time() if now is None else now
    holder: dict[str, int] = {}

    def _insert(number: int) -> None:
        cur = conn.execute(
            "INSERT INTO themes (number, label, description, knowledge_type, state, created_at, updated_at) VALUES (?, ?, ?, ?, 'empty', ?, ?)",
            (number, cleaned, description, knowledge_type, ts, ts),
        )
        holder["id"] = int(cur.lastrowid)

    ids.insert_with_timestamp_id(
        conn,
        table="themes",
        column="number",
        salt=dbm.read_id_salt(conn),
        insert=_insert,
        now_ms=now_ms,
        is_taken=lambda n: number_is_kb_number(conn, n),
    )
    theme = get_theme(conn, holder["id"])
    assert theme is not None
    return theme


def get_theme(conn: sqlite3.Connection, theme_id: int) -> dict[str, Any] | None:
    row = conn.execute(f"SELECT {_theme_select_cols(conn)} FROM themes WHERE id=?", (int(theme_id),)).fetchone()
    return None if row is None else dict(zip(_THEME_KEYS, tuple(row)))


def get_theme_by_number(conn: sqlite3.Connection, number: int) -> dict[str, Any] | None:
    row = conn.execute(f"SELECT {_theme_select_cols(conn)} FROM themes WHERE number=?", (int(number),)).fetchone()
    return None if row is None else dict(zip(_THEME_KEYS, tuple(row)))


def list_themes(conn: sqlite3.Connection, *, knowledge_type: str | None = None, include_merged: bool = False) -> list[dict[str, Any]]:
    sql = f"SELECT {_theme_select_cols(conn)} FROM themes WHERE 1=1"
    args: list[Any] = []
    if knowledge_type is not None:
        if knowledge_type not in KNOWLEDGE_TYPES:
            raise ValueError(f"invalid knowledge type: {knowledge_type!r}")
        sql += " AND knowledge_type=?"
        args.append(knowledge_type)
    if not include_merged:
        sql += " AND state != 'merged'"
    sql += " ORDER BY number DESC"
    return [dict(zip(_THEME_KEYS, tuple(r))) for r in conn.execute(sql, args).fetchall()]


def add_theme_member(
    conn: sqlite3.Connection,
    *,
    theme_id: int,
    kb_id: int,
    source: str,
    score: float | None = None,
    pinned: bool = False,
    now: float | None = None,
) -> None:
    """Put a knowledge base in a theme. A shared knowledge base must have the knowledge type of the theme; a personal knowledge base can be a member of a theme of each type (``fits_theme``)."""
    if source not in MEMBER_SOURCES:
        raise ValueError(f"invalid member source: {source!r}")
    theme = get_theme(conn, theme_id)
    if theme is None:
        raise KeyError(f"theme {theme_id} not found")
    if conn.execute("SELECT 1 FROM knowledge_bases WHERE id=?", (int(kb_id),)).fetchone() is None:
        raise KeyError(f"knowledge base {kb_id} not found")
    if not fits_theme(conn, kb_id, str(theme["knowledge_type"])):
        raise ValueError("knowledge_type_mismatch")
    ts = time.time() if now is None else now
    conn.execute(
        "INSERT INTO theme_knowledge_bases (theme_id, kb_id, source, score, pinned) VALUES (?, ?, ?, ?, ?) "
        "ON CONFLICT(theme_id, kb_id) DO UPDATE SET source=excluded.source, score=excluded.score, pinned=excluded.pinned, excluded=0",
        (int(theme_id), int(kb_id), source, score, 1 if pinned else 0),
    )
    conn.execute("UPDATE themes SET state='active', updated_at=? WHERE id=? AND state='empty'", (ts, int(theme_id)))


def theme_members(conn: sqlite3.Connection, theme_id: int) -> list[dict[str, Any]]:
    keys = ("theme_id", "kb_id", "source", "score", "pinned", "excluded")
    return [
        dict(zip(keys, tuple(r)))
        for r in conn.execute(
            "SELECT theme_id, kb_id, source, score, pinned, excluded FROM theme_knowledge_bases WHERE theme_id=? AND excluded=0 ORDER BY kb_id",
            (int(theme_id),),
        ).fetchall()
    ]


def themes_of_kb(conn: sqlite3.Connection, kb_id: int) -> list[int]:
    """The IDs of the active themes that have the knowledge base as a member (not excluded)."""
    rows = conn.execute(
        "SELECT m.theme_id FROM theme_knowledge_bases m JOIN themes t ON t.id = m.theme_id WHERE m.kb_id=? AND m.excluded=0 AND t.state='active' ORDER BY m.theme_id",
        (int(kb_id),),
    ).fetchall()
    return [int(r[0]) for r in rows]


def share_a_theme(conn: sqlite3.Connection, kb_a: int, kb_b: int) -> bool:
    """True when the two knowledge bases are members of one active theme."""
    return bool(set(themes_of_kb(conn, kb_a)) & set(themes_of_kb(conn, kb_b)))


# --- judgement (design Sections 8.2, 8.3, 8.5; unit CT-5) -----------------------------------------------------------

_THEME_UPDATES = frozenset({"label", "label_locked", "description", "state", "merged_into_theme_id", "top_entities", "signature", "last_activity_at", "computed_at", "canonical_kb_id"})
_MEMBER_KEYS = ("theme_id", "kb_id", "source", "score", "pinned", "excluded")


def update_theme(conn: sqlite3.Connection, theme_id: int, *, now: float | None = None, **fields: Any) -> None:
    """Change columns of one theme. ``ValueError`` for a column that does not change or a state that is not valid."""
    unknown = set(fields) - _THEME_UPDATES
    if unknown:
        raise ValueError(f"columns of a theme that do not change: {sorted(unknown)}")
    if "state" in fields and fields["state"] not in THEME_STATES:
        raise ValueError(f"invalid theme state: {fields['state']!r}")
    names = sorted(fields)
    conn.execute(
        f"UPDATE themes SET {''.join(f'{n}=?, ' for n in names)}updated_at=? WHERE id=?",
        (*(fields[n] for n in names), time.time() if now is None else now, int(theme_id)),
    )


def all_members(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Each row of ``theme_knowledge_bases``, the excluded ones included."""
    rows = conn.execute(f"SELECT {', '.join(_MEMBER_KEYS)} FROM theme_knowledge_bases ORDER BY theme_id, kb_id").fetchall()
    return [dict(zip(_MEMBER_KEYS, tuple(r))) for r in rows]


def get_member(conn: sqlite3.Connection, theme_id: int, kb_id: int) -> dict[str, Any] | None:
    row = conn.execute(f"SELECT {', '.join(_MEMBER_KEYS)} FROM theme_knowledge_bases WHERE theme_id=? AND kb_id=?", (int(theme_id), int(kb_id))).fetchone()
    return None if row is None else dict(zip(_MEMBER_KEYS, tuple(row)))


def set_computed_member(conn: sqlite3.Connection, *, theme_id: int, kb_id: int, score: float | None) -> bool:
    """Put a knowledge base in a theme as a result of the judgement. A row that the admin made (pinned or excluded) stays as it is; then the result is False."""
    current = get_member(conn, theme_id, kb_id)
    if current is not None and (current["pinned"] or current["excluded"]):
        return False
    conn.execute(
        "INSERT INTO theme_knowledge_bases (theme_id, kb_id, source, score, pinned, excluded) VALUES (?, ?, 'computed', ?, 0, 0) "
        "ON CONFLICT(theme_id, kb_id) DO UPDATE SET source='computed', score=excluded.score",
        (int(theme_id), int(kb_id), score),
    )
    return True


def delete_free_members_of_kb(conn: sqlite3.Connection, kb_id: int, *, knowledge_type: str | None) -> int:
    """Delete the memberships of a knowledge base that the judgement can change: not pinned and not excluded (design Section 8.3). ``knowledge_type``: only the memberships in the themes of this knowledge type; None: the memberships in the themes of the two types."""
    if knowledge_type is None:
        return conn.execute("DELETE FROM theme_knowledge_bases WHERE kb_id=? AND pinned=0 AND excluded=0", (int(kb_id),)).rowcount
    if knowledge_type not in KNOWLEDGE_TYPES:
        raise ValueError(f"invalid knowledge type: {knowledge_type!r}")
    return conn.execute(
        "DELETE FROM theme_knowledge_bases WHERE kb_id=? AND pinned=0 AND excluded=0 AND theme_id IN (SELECT id FROM themes WHERE knowledge_type=?)",
        (int(kb_id), knowledge_type),
    ).rowcount


def delete_mismatched_worldview_members(conn: sqlite3.Connection, kb_id: int, knowledge_type: str) -> int:
    """Delete the memberships of a shared knowledge base (also the pinned and the excluded rows) whose theme has another knowledge type than ``knowledge_type``, the knowledge type of the shared knowledge base. Do not call it for a personal knowledge base: it can be a member of themes of the two types (``fits_theme``)."""
    if knowledge_type not in KNOWLEDGE_TYPES:
        raise ValueError(f"invalid knowledge type: {knowledge_type!r}")
    return conn.execute(
        "DELETE FROM theme_knowledge_bases WHERE kb_id=? AND theme_id IN (SELECT id FROM themes WHERE knowledge_type != ?)",
        (int(kb_id), knowledge_type),
    ).rowcount


def set_admin_member(conn: sqlite3.Connection, *, theme_id: int, kb_id: int, pinned: bool, excluded: bool) -> None:
    """An adjustment of the admin (design Section 8.3): pin a knowledge base to a theme, or exclude it from the theme. The two flags off deletes the row; the next run decides again."""
    if pinned and excluded:
        raise ValueError("a membership is pinned or excluded, not the two")
    if not pinned and not excluded:
        conn.execute("DELETE FROM theme_knowledge_bases WHERE theme_id=? AND kb_id=?", (int(theme_id), int(kb_id)))
        return
    conn.execute(
        "INSERT INTO theme_knowledge_bases (theme_id, kb_id, source, score, pinned, excluded) VALUES (?, ?, 'admin', NULL, ?, ?) "
        "ON CONFLICT(theme_id, kb_id) DO UPDATE SET source='admin', pinned=excluded.pinned, excluded=excluded.excluded",
        (int(theme_id), int(kb_id), 1 if pinned else 0, 1 if excluded else 0),
    )


_SIGNATURE_KEYS = ("kb_id", "knowledge_type", "embed_model", "entities", "centroid", "visible_documents", "computed_at")


def save_signature(conn: sqlite3.Connection, *, kb_id: int, knowledge_type: str, embed_model: str, entities: str, centroid: bytes | None, visible_documents: int, now: float | None = None) -> None:
    """Store the signature of one knowledge base for one knowledge type. A shared knowledge base has one signature, of its knowledge type; a personal knowledge base can have one signature of each type (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 10). ``entities`` is the JSON list ``[[type, norm_name, weight, name | null], ...]``."""
    if knowledge_type not in KNOWLEDGE_TYPES:
        raise ValueError(f"invalid knowledge type: {knowledge_type!r}")
    conn.execute(
        "INSERT INTO kb_signatures (kb_id, knowledge_type, embed_model, entities, centroid, visible_documents, computed_at) VALUES (?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(kb_id, knowledge_type) DO UPDATE SET embed_model=excluded.embed_model, entities=excluded.entities, centroid=excluded.centroid, "
        "visible_documents=excluded.visible_documents, computed_at=excluded.computed_at",
        (int(kb_id), knowledge_type, embed_model, entities, centroid, int(visible_documents), time.time() if now is None else now),
    )


def delete_signature(conn: sqlite3.Connection, kb_id: int) -> None:
    """Delete each signature of a knowledge base (one for each knowledge type that it has)."""
    conn.execute("DELETE FROM kb_signatures WHERE kb_id=?", (int(kb_id),))


def load_signatures(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Each stored signature: one row for each knowledge base and knowledge type."""
    rows = conn.execute(f"SELECT {', '.join(_SIGNATURE_KEYS)} FROM kb_signatures ORDER BY kb_id, knowledge_type").fetchall()
    return [dict(zip(_SIGNATURE_KEYS, tuple(r))) for r in rows]


# The count of all visible documents of each public knowledge base at the last judgement run (design Section 8.2 rule 10). ``kb_signatures.visible_documents`` cannot give it: for a personal knowledge base that count has only the documents with units of the knowledge type of the signature, and a knowledge base without a signature has no row there.
_JUDGED_COUNT_SCHEMA = """
CREATE TABLE IF NOT EXISTS kb_judged_counts (
    kb_id INTEGER PRIMARY KEY REFERENCES knowledge_bases(id) ON DELETE CASCADE,
    visible_documents INTEGER NOT NULL,
    counted_at REAL NOT NULL
)
"""


def ensure_judged_count_schema(conn: sqlite3.Connection) -> None:
    """Make the table of the judged counts when it is not there. Idempotent; the migration of ``store.db`` calls it at each start."""
    conn.execute(_JUDGED_COUNT_SCHEMA)


def replace_judged_counts(conn: sqlite3.Connection, counts: dict[int, int], *, now: float | None = None) -> None:
    """Store the count of visible documents of each knowledge base of a judgement run, in place of the counts of the run before."""
    ts = time.time() if now is None else now
    conn.execute("DELETE FROM kb_judged_counts")
    conn.executemany("INSERT INTO kb_judged_counts (kb_id, visible_documents, counted_at) VALUES (?, ?, ?)", [(int(kb_id), int(count), ts) for kb_id, count in counts.items()])


def load_judged_counts(conn: sqlite3.Connection) -> dict[int, int]:
    """Knowledge base → the count of its visible documents at the last judgement run. A knowledge base that was not in that run is not in the result."""
    return {int(r[0]): int(r[1]) for r in conn.execute("SELECT kb_id, visible_documents FROM kb_judged_counts").fetchall()}


_MATCH_KEYS = ("document_id", "kb_id", "theme_id", "knowledge_type", "score", "computed_at")


def save_document_match(conn: sqlite3.Connection, *, document_id: str, kb_id: int, theme_id: int | None, knowledge_type: str | None, score: float | None, now: float | None = None) -> None:
    """Store the theme match of one document (design Section 8.5 rule 7). ``theme_id`` None: the document has no match."""
    conn.execute(
        "INSERT INTO kb_document_matches (document_id, kb_id, theme_id, knowledge_type, score, computed_at) VALUES (?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(document_id) DO UPDATE SET kb_id=excluded.kb_id, theme_id=excluded.theme_id, knowledge_type=excluded.knowledge_type, score=excluded.score, computed_at=excluded.computed_at",
        (document_id, int(kb_id), theme_id, knowledge_type, score, time.time() if now is None else now),
    )


def get_document_match(conn: sqlite3.Connection, document_id: str) -> dict[str, Any] | None:
    row = conn.execute(f"SELECT {', '.join(_MATCH_KEYS)} FROM kb_document_matches WHERE document_id=?", (document_id,)).fetchone()
    return None if row is None else dict(zip(_MATCH_KEYS, tuple(row)))


def delete_document_matches_of_kb(conn: sqlite3.Connection, kb_id: int) -> None:
    conn.execute("DELETE FROM kb_document_matches WHERE kb_id=?", (int(kb_id),))


def delete_kb_rows(conn: sqlite3.Connection, kb_id: int) -> None:
    """Delete the theme rows of a knowledge base that goes: its document matches, its signature, its judged count, and its memberships in themes."""
    delete_document_matches_of_kb(conn, kb_id)
    delete_signature(conn, kb_id)
    conn.execute("DELETE FROM kb_judged_counts WHERE kb_id=?", (int(kb_id),))
    conn.execute("DELETE FROM theme_knowledge_bases WHERE kb_id=?", (int(kb_id),))


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is not None


def knowledge_type_for_themes(conn: sqlite3.Connection, kb_id: int) -> str | None:
    """The knowledge type of a shared knowledge base for themes: ``effective_knowledge_type``, else ``knowledge_type``. None: no such knowledge base, a shared knowledge base without a valid knowledge type, or a personal knowledge base. A personal knowledge base has no knowledge type and can be a member of themes of the two types (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 10): use ``fits_theme`` for a membership."""
    row = conn.execute("SELECT is_personal, knowledge_type, effective_knowledge_type FROM knowledge_bases WHERE id=?", (int(kb_id),)).fetchone()
    if row is None or int(row[0] or 0) == 1:
        return None
    if row[2] in KNOWLEDGE_TYPES:
        return str(row[2])
    return str(row[1]) if row[1] in KNOWLEDGE_TYPES else None


def fits_theme(conn: sqlite3.Connection, kb_id: int, knowledge_type: str) -> bool:
    """True when the knowledge base can be a member of a theme of ``knowledge_type``. A personal knowledge base can be a member of a theme of each type: the ``real`` judgement reads its units that are not ``fictional``, the ``fictional`` judgement its ``fictional`` units (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 10). A shared knowledge base can be a member only of a theme of its own knowledge type. False: no such knowledge base."""
    if knowledge_type not in KNOWLEDGE_TYPES:
        raise ValueError(f"invalid knowledge type: {knowledge_type!r}")
    row = conn.execute("SELECT is_personal FROM knowledge_bases WHERE id=?", (int(kb_id),)).fetchone()
    if row is None:
        return False
    if int(row[0] or 0) == 1:
        return True
    return knowledge_type_for_themes(conn, kb_id) == knowledge_type


def merge_themes(conn: sqlite3.Connection, *, source_id: int, target_id: int, now: float | None = None) -> None:
    """Merge theme A into theme B (design Section 8.3): A gets the state ``merged`` and points to B, and the shared members of A (local and remote) are pinned to B. The two themes must have one knowledge type. No commit.

    An attached personal knowledge base of A gets no pin: a pin stays when the knowledge base becomes private or its account gets the reputation ``low``. The next judgement run attaches it again when its score permits.
    """
    source, target = get_theme(conn, source_id), get_theme(conn, target_id)
    if source is None or target is None:
        raise KeyError("theme not found")
    if source_id == target_id or target["state"] == "merged" or source["state"] == "merged":
        raise ValueError("theme_merge_invalid")
    if source["knowledge_type"] != target["knowledge_type"]:
        raise ValueError("knowledge_type_mismatch")
    shared = {int(r[0]) for r in conn.execute("SELECT id FROM knowledge_bases WHERE COALESCE(is_personal, 0)=0")}
    for member in theme_members(conn, source_id):
        if int(member["kb_id"]) in shared:
            set_admin_member(conn, theme_id=target_id, kb_id=int(member["kb_id"]), pinned=True, excluded=False)
    conn.execute("DELETE FROM theme_knowledge_bases WHERE theme_id=?", (int(source_id),))
    # The remote members go with the local ones (KNOWLEDGE_FEDERATION_DESIGN.md Section 8.2).
    for member in remote_members(conn, theme_id=source_id):
        set_admin_remote_member(conn, theme_id=target_id, remote_kb_id=int(member["remote_kb_id"]), pinned=True, excluded=False)
    conn.execute("DELETE FROM theme_remote_knowledge_bases WHERE theme_id=?", (int(source_id),))
    update_theme(conn, source_id, now=now, state="merged", merged_into_theme_id=int(target_id))
    update_theme(conn, target_id, now=now, state="active")
    from . import layer_bridges as _layer_bridges

    _layer_bridges.on_theme_deleted_or_merged_theme_layers(conn, theme_id=source_id, merged_into_theme_id=target_id, now=now)


def delete_theme(conn: sqlite3.Connection, theme_id: int, *, now: float | None = None) -> dict[str, Any]:
    """Delete one theme and clean up its memberships, non-FK references, and inbound merge pointers. No commit."""
    tid = int(theme_id)
    theme = get_theme(conn, tid)
    if theme is None:
        raise KeyError(f"theme {theme_id} not found")
    ts = time.time() if now is None else now
    parent_id = theme.get("merged_into_theme_id")
    if parent_id is not None and int(parent_id) != tid and get_theme(conn, int(parent_id)) is not None:
        conn.execute("UPDATE themes SET merged_into_theme_id=?, updated_at=? WHERE merged_into_theme_id=?", (int(parent_id), ts, tid))
    else:
        conn.execute("UPDATE themes SET merged_into_theme_id=NULL, state='empty', updated_at=? WHERE merged_into_theme_id=?", (ts, tid))
    if _table_exists(conn, "kb_document_matches"):
        conn.execute("DELETE FROM kb_document_matches WHERE theme_id=?", (tid,))
    if _table_exists(conn, "kb_auto_rule_themes"):
        conn.execute("DELETE FROM kb_auto_rule_themes WHERE theme_id=?", (tid,))
    if _table_exists(conn, "kb_submission_items"):
        conn.execute("UPDATE kb_submission_items SET theme_id=NULL WHERE theme_id=?", (tid,))
    if _table_exists(conn, "theme_knowledge_bases"):
        conn.execute("DELETE FROM theme_knowledge_bases WHERE theme_id=?", (tid,))
    if _table_exists(conn, REMOTE_MEMBER_TABLE):
        conn.execute("DELETE FROM theme_remote_knowledge_bases WHERE theme_id=?", (tid,))
    from . import layer_bridges as _layer_bridges

    _layer_bridges.on_theme_deleted_or_merged_theme_layers(conn, theme_id=tid, merged_into_theme_id=None, now=ts)
    conn.execute("DELETE FROM themes WHERE id=?", (tid,))
    return theme


# --- remote knowledge bases in local themes (KNOWLEDGE_FEDERATION_DESIGN.md Section 8.2, unit KF2) -----------------

REMOTE_MEMBER_TABLE = "theme_remote_knowledge_bases"
REMOTE_MEMBER_COLUMNS = ("theme_id", "remote_kb_id", "source", "score", "pinned", "excluded")
REMOTE_MEMBER_SOURCES = ("computed", "admin")

# ``remote_kb_id`` is ``kf_remote_knowledge_bases.id``. It has no REFERENCES clause: the store of remote knowledge bases deletes the rows of a record that goes (``delete_remote_kb_rows``).
_REMOTE_MEMBER_SCHEMA = """
CREATE TABLE IF NOT EXISTS theme_remote_knowledge_bases (
    theme_id INTEGER NOT NULL REFERENCES themes(id) ON DELETE CASCADE,
    remote_kb_id INTEGER NOT NULL,
    source TEXT NOT NULL CHECK (source IN ('computed', 'admin')),
    score REAL,
    pinned INTEGER NOT NULL DEFAULT 0,
    excluded INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (theme_id, remote_kb_id)
);
CREATE INDEX IF NOT EXISTS idx_theme_remote_knowledge_bases_kb ON theme_remote_knowledge_bases(remote_kb_id)
"""


def ensure_remote_member_schema(conn: sqlite3.Connection) -> None:
    """Make the table of the remote members when it is not there. Idempotent; the migration of ``store.db`` calls it at each start."""
    for statement in _REMOTE_MEMBER_SCHEMA.split(";"):
        if statement.strip():
            conn.execute(statement)


def remote_members(conn: sqlite3.Connection, *, theme_id: int | None = None, include_excluded: bool = False) -> list[dict[str, Any]]:
    """The memberships of remote knowledge bases, of one theme or of each theme. An excluded row is in the result only with ``include_excluded``."""
    sql = f"SELECT {', '.join(REMOTE_MEMBER_COLUMNS)} FROM theme_remote_knowledge_bases WHERE 1=1"
    args: list[Any] = []
    if theme_id is not None:
        sql += " AND theme_id=?"
        args.append(int(theme_id))
    if not include_excluded:
        sql += " AND excluded=0"
    return [dict(zip(REMOTE_MEMBER_COLUMNS, tuple(r))) for r in conn.execute(sql + " ORDER BY theme_id, remote_kb_id", args).fetchall()]


def get_remote_member(conn: sqlite3.Connection, theme_id: int, remote_kb_id: int) -> dict[str, Any] | None:
    row = conn.execute(f"SELECT {', '.join(REMOTE_MEMBER_COLUMNS)} FROM theme_remote_knowledge_bases WHERE theme_id=? AND remote_kb_id=?", (int(theme_id), int(remote_kb_id))).fetchone()
    return None if row is None else dict(zip(REMOTE_MEMBER_COLUMNS, tuple(row)))


def set_computed_remote_member(conn: sqlite3.Connection, *, theme_id: int, remote_kb_id: int, score: float | None) -> bool:
    """Put a remote knowledge base in a theme as a result of the judgement. A row that the admin made (pinned or excluded) stays as it is; then the result is False."""
    current = get_remote_member(conn, theme_id, remote_kb_id)
    if current is not None and (current["pinned"] or current["excluded"]):
        return False
    conn.execute(
        "INSERT INTO theme_remote_knowledge_bases (theme_id, remote_kb_id, source, score, pinned, excluded) VALUES (?, ?, 'computed', ?, 0, 0) "
        "ON CONFLICT(theme_id, remote_kb_id) DO UPDATE SET source='computed', score=excluded.score",
        (int(theme_id), int(remote_kb_id), score),
    )
    return True


def delete_free_remote_members(conn: sqlite3.Connection) -> int:
    """Delete each membership of a remote knowledge base that the judgement can change: not pinned and not excluded. The judgement computes these rows again in each run."""
    return conn.execute("DELETE FROM theme_remote_knowledge_bases WHERE pinned=0 AND excluded=0").rowcount


def set_admin_remote_member(conn: sqlite3.Connection, *, theme_id: int, remote_kb_id: int, pinned: bool, excluded: bool) -> None:
    """An adjustment of the admin for a remote knowledge base: the same rule as ``set_admin_member``. The two flags off deletes the row; the next run decides again."""
    if pinned and excluded:
        raise ValueError("a membership is pinned or excluded, not the two")
    if not pinned and not excluded:
        conn.execute("DELETE FROM theme_remote_knowledge_bases WHERE theme_id=? AND remote_kb_id=?", (int(theme_id), int(remote_kb_id)))
        return
    conn.execute(
        "INSERT INTO theme_remote_knowledge_bases (theme_id, remote_kb_id, source, score, pinned, excluded) VALUES (?, ?, 'admin', NULL, ?, ?) "
        "ON CONFLICT(theme_id, remote_kb_id) DO UPDATE SET source='admin', pinned=excluded.pinned, excluded=excluded.excluded",
        (int(theme_id), int(remote_kb_id), 1 if pinned else 0, 1 if excluded else 0),
    )


def delete_remote_kb_rows(conn: sqlite3.Connection, remote_kb_ids: list[int]) -> None:
    """Delete the memberships of remote knowledge bases that go, the admin adjustments included."""
    for remote_kb_id in remote_kb_ids:
        conn.execute("DELETE FROM theme_remote_knowledge_bases WHERE remote_kb_id=?", (int(remote_kb_id),))
