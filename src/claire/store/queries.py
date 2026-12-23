"""순수 쿼리 및 데이터 접근 계층 — DB 질의 및 API/MCP/뷰용 데이터 직렬화.

UI/템플릿 렌더링에 독립적이며, 사이드 이펙트 없이 읽기 전용 데이터를 가공해 반환한다.
"""

from __future__ import annotations

import base64
import json
import re
import sqlite3
from collections import Counter, deque
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..ontology.label_language import display_label, display_names
from ..ontology.wikidata import _entity_same_as_qid
from . import db as dbm
from . import permalinks
from .inference import unwitnessed_transitive_proposition_ids
from .temporal import normalize_utc_instant, try_normalize_utc_instant

if TYPE_CHECKING:
    from ..collaboration.worldview import Worldview


def _is_web_url(url: str | None) -> bool:
    if not url:
        return False
    u = str(url).strip().lower()
    return u.startswith(("http://", "https://"))


# --- Sources of a personal knowledge base for other readers (schema v37) ---


def documents_with_hidden_source(conn: sqlite3.Connection, *, account_id: int, kb_id: int, document_ids: list[str]) -> set[str]:
    """The documents of a personal knowledge base whose source a reader other than the account must not see.

    Empty when the account set ``accounts.personal_source_public`` to 1. Else each document, except a document with a visible contribution in a shared knowledge base (``kb_contributions.state`` = ``visible``, with this document as its source or its root): the contribution made its source public. For a compiled document, any part with a hidden source keeps the compiled document source hidden.
    """
    ids = list(dict.fromkeys(str(i) for i in document_ids if i))
    if not ids:
        return set()
    row = conn.execute("SELECT personal_source_public FROM accounts WHERE id=?", (int(account_id),)).fetchone()
    if row is not None and row[0]:
        return set()
    public: set[str] = set()
    for start in range(0, len(ids), 400):
        part = ids[start : start + 400]
        marks = ",".join("?" * len(part))
        rows = conn.execute(
            f"SELECT source_document_id FROM kb_contributions WHERE state='visible' AND source_kb_id=? AND source_document_id IN ({marks}) "
            f"UNION SELECT root_document_id FROM kb_contributions WHERE state='visible' AND root_kb_id=? AND root_document_id IN ({marks})",
            (int(kb_id), *part, int(kb_id), *part),
        ).fetchall()
        public.update(str(r[0]) for r in rows if r[0] is not None)
    if public and _has_merge_tables(conn):
        public_list = sorted(public)
        marks = ",".join("?" * len(public_list))
        comp_rows = conn.execute(
            f"SELECT DISTINCT m.compiled_document_id, mm.document_id FROM document_merges m JOIN document_merge_members mm ON mm.merge_id = m.id WHERE m.kb_id = ? AND m.kind = 'compilation' AND m.compiled_document_id IN ({marks})",
            (int(kb_id), *public_list),
        ).fetchall()
        if comp_rows:
            part_ids = list({str(r["document_id"]) for r in comp_rows})
            part_public: set[str] = set()
            for start in range(0, len(part_ids), 400):
                chunk = part_ids[start : start + 400]
                p_marks = ",".join("?" * len(chunk))
                p_rows = conn.execute(
                    f"SELECT source_document_id FROM kb_contributions WHERE state='visible' AND source_kb_id=? AND source_document_id IN ({p_marks}) "
                    f"UNION SELECT root_document_id FROM kb_contributions WHERE state='visible' AND root_kb_id=? AND root_document_id IN ({p_marks})",
                    (int(kb_id), *chunk, int(kb_id), *chunk),
                ).fetchall()
                part_public.update(str(r[0]) for r in p_rows if r[0] is not None)
            for cr in comp_rows:
                if str(cr["document_id"]) not in part_public:
                    public.discard(str(cr["compiled_document_id"]))
    return set(ids) - public


def _drop_url_keys(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _drop_url_keys(v) for k, v in value.items() if "url" not in str(k).lower()}
    if isinstance(value, list):
        return [_drop_url_keys(v) for v in value]
    return value


def _mask_merge_urls(merge: dict[str, Any]) -> dict[str, Any]:
    """Set ``url`` to None on merge document references and member lists after URL key removal."""
    out = dict(merge)
    for key in ("representative", "compiled_document", "successor_compiled_document"):
        if isinstance(out.get(key), dict):
            ref = dict(out[key])
            ref["url"] = None
            out[key] = ref
    if isinstance(out.get("banner"), dict):
        banner = dict(out["banner"])
        if isinstance(banner.get("target"), dict):
            target = dict(banner["target"])
            target["url"] = None
            banner["target"] = target
        out["banner"] = banner
    for list_key in ("copies", "parts"):
        if isinstance(out.get(list_key), list):
            masked_items = []
            for item in out[list_key]:
                if isinstance(item, dict):
                    item_copy = dict(item)
                    item_copy["url"] = None
                    masked_items.append(item_copy)
                else:
                    masked_items.append(item)
            out[list_key] = masked_items
    return out


def hide_document_source(document: dict[str, Any]) -> dict[str, Any]:
    """Remove the source of one document of a response (the link "open source"): ``url`` becomes None, ``extra_sources`` becomes empty, and each other key with "url" in its name goes, at each level (for example ``meta.effective_url`` and ``presentation_pdf.public_url``). The document text stays."""
    out = _drop_url_keys(document)
    out["url"] = None
    if "extra_sources" in document:
        out["extra_sources"] = []
    if isinstance(out.get("merge"), dict):
        out["merge"] = _mask_merge_urls(out["merge"])
    return out


def _excluded_document_ids(conn: sqlite3.Connection, *, include_hidden: bool, kb_id: int | None) -> set[str]:
    """Return hidden and pending document IDs that non-owner views must exclude."""
    if include_hidden:
        return set()
    return dbm.hidden_document_ids(conn, kb_id=dbm.kb_or_any(kb_id)) | dbm.pending_document_ids(conn, kb_id=dbm.kb_or_any(kb_id))


def _entity_is_excluded(ent: Any, hidden_doc_ids: set[str]) -> bool:
    """Return True iff an entity has non-empty sources and every source is in ``hidden_doc_ids``."""
    if not hidden_doc_ids or ent is None:
        return False
    sources = ent.sources or []
    return bool(sources) and not any(s not in hidden_doc_ids for s in sources)


def _table_exists(conn: sqlite3.Connection, table_name: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=? LIMIT 1", (table_name,)).fetchone() is not None


def _table_columns(conn: sqlite3.Connection, table_name: str) -> set[str]:
    return {str(r[1]) for r in conn.execute(f"PRAGMA table_info({table_name})").fetchall()}


def _has_merge_tables(conn: sqlite3.Connection) -> bool:
    return _table_exists(conn, "document_merge_state") and _table_exists(conn, "document_merges") and _table_exists(conn, "document_merge_members")


def _logical_doc_map(conn: sqlite3.Connection, *, kb_id: int | None = None, include_hidden: bool = True, hidden_doc_ids: set[str] | None = None) -> dict[str, str]:
    """Map copy and part document IDs to their open representative or compiled document ID."""
    if not _has_merge_tables(conn):
        return {}
    excluded = hidden_doc_ids if (not include_hidden and hidden_doc_ids is not None) else (_excluded_document_ids(conn, include_hidden=False, kb_id=kb_id) if not include_hidden else set())
    sql = "SELECT s.document_id, s.role, m.representative_document_id, m.compiled_document_id FROM document_merge_state s JOIN document_merges m ON m.id = s.merge_id WHERE m.split_at IS NULL AND s.role IN ('copy', 'part')"
    params: list[Any] = []
    if kb_id is not None:
        sql += " AND s.kb_id = ?"
        params.append(int(kb_id))
    mapping: dict[str, str] = {}
    for r in conn.execute(sql, tuple(params)).fetchall():
        doc_id = str(r["document_id"])
        role = str(r["role"])
        target = str(r["representative_document_id"] or "") if role == "copy" else str(r["compiled_document_id"] or "")
        if not target:
            continue
        if not include_hidden and target in excluded:
            continue
        mapping[doc_id] = target
    return mapping


def collapse_document_ids(conn: sqlite3.Connection, doc_ids: list[str], *, kb_id: int | None = None, include_hidden: bool = True, hidden_doc_ids: set[str] | None = None, doc_map: dict[str, str] | None = None) -> list[str]:
    """Collapse open merge members into unique logical document IDs in original order."""
    excluded = hidden_doc_ids if (not include_hidden and hidden_doc_ids is not None) else (_excluded_document_ids(conn, include_hidden=False, kb_id=kb_id) if not include_hidden else set())
    mapping = _logical_doc_map(conn, kb_id=kb_id, include_hidden=include_hidden, hidden_doc_ids=excluded) if doc_map is None else doc_map
    seen: set[str] = set()
    out: list[str] = []
    for raw_id in doc_ids:
        did = str(raw_id)
        if not include_hidden and did in excluded:
            continue
        logical_id = mapping.get(did, did)
        if not include_hidden and logical_id in excluded:
            continue
        if logical_id not in seen:
            seen.add(logical_id)
            out.append(logical_id)
    return out


def entity_support_count(conn: sqlite3.Connection, entity_id: str, *, include_hidden: bool = True, kb_id: int | None = None) -> int:
    """Return the logical source support count for one entity with open merge members collapsed."""
    ent = dbm.get_entity(conn, entity_id, kb_id=dbm.kb_or_any(kb_id))
    if ent is None:
        return 0
    return len(collapse_document_ids(conn, list(ent.sources or []), kb_id=kb_id, include_hidden=include_hidden))


def proposition_evidence_counts(conn: sqlite3.Connection, prop_ids: list[str], *, include_hidden: bool = True, kb_id: int | None = None) -> dict[str, int]:
    """Return logical proposition_evidence counts with open merge members collapsed into one unit."""
    counts = {str(pid): 0 for pid in prop_ids}
    if not prop_ids or not _table_exists(conn, "proposition_evidence"):
        return counts
    excluded = _excluded_document_ids(conn, include_hidden=include_hidden, kb_id=kb_id)
    mapping = _logical_doc_map(conn, kb_id=kb_id, include_hidden=include_hidden, hidden_doc_ids=excluded)
    ev_docs = _load_prop_evidence_docs(conn, prop_ids, kb_id=kb_id)
    for pid in prop_ids:
        raw_docs = ev_docs.get(str(pid), set())
        logical_units: set[str] = set()
        null_count = 0
        for did in raw_docs:
            if did is None:
                null_count += 1
                continue
            if not include_hidden and did in excluded:
                continue
            logical_id = mapping.get(did, did)
            if not include_hidden and logical_id in excluded:
                continue
            logical_units.add(logical_id)
        counts[str(pid)] = len(logical_units) + null_count
    return counts


def logical_source_type_counts(conn: sqlite3.Connection, *, include_hidden: bool = True, kb_id: int | None = None) -> list[dict[str, Any]]:
    """Return document counts by source_type for visible logical units only."""
    has_dms = _has_merge_tables(conn)
    join_sql = " LEFT JOIN document_merge_state dms ON dms.document_id = d.id" if has_dms else ""
    where: list[str] = []
    params: list[Any] = []
    if has_dms:
        where.append("(dms.role IS NULL OR dms.role IN ('representative', 'compiled'))")
    if kb_id is not None:
        where.append("d.kb_id = ?")
        params.append(int(kb_id))
    if not include_hidden:
        where.append("coalesce(d.hidden, 0) = 0")
        where.append("coalesce(d.extraction_status, 'extracted') != 'pending'")
    where_sql = f" WHERE {' AND '.join(where)}" if where else ""
    rows = conn.execute(f"SELECT d.source_type, COUNT(*) AS n FROM documents d{join_sql}{where_sql} GROUP BY d.source_type ORDER BY n DESC", tuple(params)).fetchall()
    return [{"source_type": r["source_type"], "count": int(r["n"])} for r in rows]


def logical_corroborated_entities(conn: sqlite3.Connection, *, limit: int = 10, include_hidden: bool = True, kb_id: int | None = None) -> list[dict[str, Any]]:
    """Return entities supported by at least two distinct logical documents."""
    excluded = _excluded_document_ids(conn, include_hidden=include_hidden, kb_id=kb_id)
    mapping = _logical_doc_map(conn, kb_id=kb_id, include_hidden=include_hidden, hidden_doc_ids=excluded)
    corroborated: list[tuple[str, str, int]] = []
    for ent in dbm.all_entities(conn, kb_id=dbm.kb_or_any(kb_id)):
        if not include_hidden and _entity_is_excluded(ent, excluded):
            continue
        logical_sources = collapse_document_ids(conn, list(ent.sources or []), kb_id=kb_id, include_hidden=include_hidden, hidden_doc_ids=excluded, doc_map=mapping)
        if len(logical_sources) >= 2:
            corroborated.append((ent.name, ent.type, len(logical_sources)))
    corroborated.sort(key=lambda item: (-item[2], item[0]))
    return [{"name": name, "type": typ, "source_count": cnt} for name, typ, cnt in corroborated[: max(0, int(limit))]]


def _token_map_for_docs(conn: sqlite3.Connection, doc_ids: list[str]) -> dict[str, str]:
    clean = [str(d) for d in dict.fromkeys(doc_ids) if d]
    if not clean or not _table_exists(conn, "permalinks"):
        return {}
    return permalinks.tokens_of(conn, "document", clean)


def _doc_ref_dict(row: sqlite3.Row | None, tokens: dict[str, str]) -> dict[str, Any] | None:
    if row is None:
        return None
    doc_id = str(row["id"])
    tok = tokens.get(doc_id)
    return {
        "id": doc_id,
        "title": str(row["title"] or "(제목 없음)"),
        "url": row["url"] if _is_web_url(row["url"]) else None,
        "permalink": permalinks.permalink_path(tok) if tok else None,
    }


def _member_item_dict(row: sqlite3.Row, tokens: dict[str, str], *, include_position: bool) -> dict[str, Any]:
    doc_id = str(row["id"])
    tok = tokens.get(doc_id)
    return {
        "id": doc_id,
        "title": str(row["title"] or "(제목 없음)"),
        "url": row["url"] if _is_web_url(row["url"]) else None,
        "permalink": permalinks.permalink_path(tok) if tok else None,
        "source_type": row["source_type"],
        "fetched_at": float(row["fetched_at"]) if row["fetched_at"] is not None else None,
        "position": int(row["position"]) if include_position and row["position"] is not None else None,
    }


def _is_row_visible(row: sqlite3.Row | None, *, include_hidden: bool) -> bool:
    if row is None:
        return False
    if include_hidden:
        return True
    status = str(row["extraction_status"] or "extracted") if "extraction_status" in row.keys() else "extracted"
    return not bool(row["hidden"]) and status != "pending"


def _resolve_successor_compiled_doc(conn: sqlite3.Connection, merge_id: int) -> sqlite3.Row | None:
    """Follow the supersedes chain from a retired compilation merge to its active compiled document."""
    cur_id = int(merge_id)
    seen: set[int] = {cur_id}
    latest_row = None
    for _ in range(32):
        nxt = conn.execute("SELECT id, kind, compiled_document_id, split_at, split_reason FROM document_merges WHERE supersedes = ? ORDER BY id DESC LIMIT 1", (cur_id,)).fetchone()
        if nxt is None:
            break
        nxt_id = int(nxt["id"])
        if nxt_id in seen:
            break
        seen.add(nxt_id)
        latest_row = nxt
        if nxt["split_at"] is None or str(nxt["split_reason"] or "") != "superseded":
            break
        cur_id = nxt_id
    if latest_row is None or latest_row["split_at"] is not None or not latest_row["compiled_document_id"]:
        return None
    return conn.execute("SELECT id, kb_id, title, url, source_type, fetched_at, hidden, coalesce(extraction_status, 'extracted') AS extraction_status FROM documents WHERE id = ?", (str(latest_row["compiled_document_id"]),)).fetchone()


def document_merge_metadata(conn: sqlite3.Connection, document_id: str, *, include_hidden: bool = True, kb_id: int | None = None, include_members: bool = True) -> tuple[dict[str, Any] | None, int]:
    """Return ``(merge_metadata_or_none, member_count)`` for one document without modifying merge state."""
    if not _has_merge_tables(conn):
        return None, 1
    sql = "SELECT s.merge_id, s.role, m.kind, m.kb_id, m.representative_document_id, m.compiled_document_id, m.split_at, m.split_reason FROM document_merge_state s JOIN document_merges m ON m.id = s.merge_id WHERE s.document_id = ?"
    params: list[Any] = [str(document_id)]
    if kb_id is not None:
        sql += " AND s.kb_id = ?"
        params.append(int(kb_id))
    state_row = conn.execute(sql, tuple(params)).fetchone()
    if state_row is None:
        return None, 1

    merge_id = int(state_row["merge_id"])
    role = str(state_row["role"])
    kind = str(state_row["kind"])
    member_rows = conn.execute(
        "SELECT mm.position, d.id, d.kb_id, d.title, d.url, d.source_type, d.fetched_at, d.hidden, coalesce(d.extraction_status, 'extracted') AS extraction_status "
        "FROM document_merge_members mm JOIN documents d ON d.id = mm.document_id WHERE mm.merge_id = ? ORDER BY mm.position ASC, mm.document_id ASC",
        (merge_id,),
    ).fetchall()
    member_count = len(member_rows)
    visible_members = [r for r in member_rows if _is_row_visible(r, include_hidden=include_hidden)]

    rep_id = str(state_row["representative_document_id"] or "") if state_row["representative_document_id"] else None
    comp_id = str(state_row["compiled_document_id"] or "") if state_row["compiled_document_id"] else None
    rep_row = conn.execute("SELECT id, kb_id, title, url, source_type, fetched_at, hidden, coalesce(extraction_status, 'extracted') AS extraction_status FROM documents WHERE id = ?", (rep_id,)).fetchone() if rep_id else None
    comp_row = conn.execute("SELECT id, kb_id, title, url, source_type, fetched_at, hidden, coalesce(extraction_status, 'extracted') AS extraction_status FROM documents WHERE id = ?", (comp_id,)).fetchone() if comp_id else None
    split_reason = str(state_row["split_reason"]) if state_row["split_reason"] is not None else None
    succ_row = _resolve_successor_compiled_doc(conn, merge_id) if (role == "retired" and split_reason == "superseded") else None

    token_targets = [str(r["id"]) for r in visible_members]
    for extra in (rep_row, comp_row, succ_row):
        if extra is not None and _is_row_visible(extra, include_hidden=include_hidden):
            token_targets.append(str(extra["id"]))
    tokens = _token_map_for_docs(conn, token_targets)

    rep_ref = _doc_ref_dict(rep_row, tokens) if _is_row_visible(rep_row, include_hidden=include_hidden) else None
    comp_ref = _doc_ref_dict(comp_row, tokens) if _is_row_visible(comp_row, include_hidden=include_hidden) else None
    succ_ref = _doc_ref_dict(succ_row, tokens) if _is_row_visible(succ_row, include_hidden=include_hidden) else None

    copies: list[dict[str, Any]] = []
    parts: list[dict[str, Any]] = []
    banner: dict[str, Any] | None = None
    obo_relation: str | None = None

    if kind == "duplicate":
        if include_members and role == "representative":
            copies = [_member_item_dict(r, tokens, include_position=False) for r in visible_members if str(r["id"]) != rep_id]
        if role == "copy" and rep_ref is not None:
            banner = {"kind": "copy", "obo": None, "target": rep_ref}
    elif role == "retired":
        if include_members:
            parts = [_member_item_dict(r, tokens, include_position=True) for r in visible_members]
        if split_reason == "superseded":
            obo_relation = "replaced_by"
            if succ_ref is not None:
                banner = {"kind": "superseded", "obo": "replaced_by", "target": succ_ref}
        else:
            obo_relation = "consider"
            banner = {"kind": "retired_split", "obo": "consider", "target": None}
    else:
        if include_members and role == "compiled":
            parts = [_member_item_dict(r, tokens, include_position=True) for r in visible_members]
        if role == "part" and comp_ref is not None:
            banner = {"kind": "part", "obo": None, "target": comp_ref}

    return {
        "id": merge_id,
        "kind": kind,
        "role": role,
        "member_count": member_count,
        "representative": rep_ref,
        "compiled_document": comp_ref,
        "copies": copies,
        "parts": parts,
        "banner": banner,
        "split_reason": split_reason,
        "obo_relation": obo_relation,
        "successor_compiled_document": succ_ref,
    }, member_count


def _batch_list_merge_metadata(conn: sqlite3.Connection, rows: list[sqlite3.Row], *, kb_id: int | None = None) -> dict[str, tuple[dict[str, Any], int]]:
    """Build list-level merge metadata and member counts for shown document rows in batch."""
    if not rows or not _has_merge_tables(conn):
        return {}
    doc_ids = [str(r["id"]) for r in rows]
    rows_by_id = {str(r["id"]): r for r in rows}
    state_map: dict[str, sqlite3.Row] = {}
    merge_ids: set[int] = set()
    for start in range(0, len(doc_ids), 400):
        chunk = doc_ids[start : start + 400]
        marks = ",".join("?" for _ in chunk)
        sql = f"SELECT s.document_id, s.merge_id, s.role, m.kind FROM document_merge_state s JOIN document_merges m ON m.id = s.merge_id WHERE s.document_id IN ({marks})"
        params: list[Any] = list(chunk)
        if kb_id is not None:
            sql += " AND s.kb_id = ?"
            params.append(int(kb_id))
        for sr in conn.execute(sql, tuple(params)).fetchall():
            state_map[str(sr["document_id"])] = sr
            merge_ids.add(int(sr["merge_id"]))
    if not state_map:
        return {}

    counts_by_merge: dict[int, int] = {}
    merge_list = sorted(merge_ids)
    for start in range(0, len(merge_list), 400):
        chunk = merge_list[start : start + 400]
        marks = ",".join("?" for _ in chunk)
        for cr in conn.execute(f"SELECT merge_id, COUNT(*) AS cnt FROM document_merge_members WHERE merge_id IN ({marks}) GROUP BY merge_id", tuple(chunk)).fetchall():
            counts_by_merge[int(cr["merge_id"])] = int(cr["cnt"])

    tokens = _token_map_for_docs(conn, list(state_map.keys()))
    out: dict[str, tuple[dict[str, Any], int]] = {}
    for doc_id, sr in state_map.items():
        merge_id = int(sr["merge_id"])
        role = str(sr["role"])
        kind = str(sr["kind"])
        member_count = counts_by_merge.get(merge_id, 1)
        doc_row = rows_by_id[doc_id]
        tok = tokens.get(doc_id)
        ref = {
            "id": doc_id,
            "title": str(doc_row["title"] or "(제목 없음)"),
            "url": doc_row["url"] if _is_web_url(doc_row["url"]) else None,
            "permalink": permalinks.permalink_path(tok) if tok else None,
        }
        out[doc_id] = (
            {
                "id": merge_id,
                "kind": kind,
                "role": role,
                "member_count": member_count,
                "representative": ref if kind == "duplicate" else None,
                "compiled_document": ref if kind == "compilation" else None,
                "copies": [],
                "parts": [],
                "banner": None,
                "split_reason": None,
                "obo_relation": None,
                "successor_compiled_document": None,
            },
            member_count,
        )
    return out


def _instant_in_bounds(norm_as_of: str, valid_from: str | None, valid_to: str | None) -> bool:
    return (valid_from is None or valid_from <= norm_as_of) and (valid_to is None or norm_as_of < valid_to)


def _load_prop_evidence_docs(conn: sqlite3.Connection, prop_ids: list[str], *, kb_id: int | None) -> dict[str, set[str | None]]:
    ev_docs_by_prop: dict[str, set[str | None]] = {}
    if not prop_ids or not _table_exists(conn, "proposition_evidence"):
        return ev_docs_by_prop
    ev_cols = _table_columns(conn, "proposition_evidence")
    ev_has_kb = kb_id is not None and "kb_id" in ev_cols
    ev_kb_filter = " AND kb_id = ?" if ev_has_kb else ""
    for start in range(0, len(prop_ids), 500):
        part = prop_ids[start : start + 500]
        ph = ",".join("?" for _ in part)
        ev_params: list[Any] = list(part)
        if kb_id is not None and ev_has_kb:
            ev_params.append(int(kb_id))
        for er in conn.execute(f"SELECT proposition_id, document_id FROM proposition_evidence WHERE proposition_id IN ({ph}){ev_kb_filter}", tuple(ev_params)).fetchall():
            ev_docs_by_prop.setdefault(str(er["proposition_id"]), set()).add(str(er["document_id"]) if er["document_id"] is not None else None)
    return ev_docs_by_prop


def _unwitnessed_transitive_ids_for_kb(conn: sqlite3.Connection, *, kb_id: int | None, excluded_docs: set[str]) -> set[str]:
    if not excluded_docs or not _table_exists(conn, "propositions"):
        return set()
    p_where = ["superseded_at IS NULL", "object_entity_id IS NOT NULL", "predicate != 'observation'"]
    p_params: list[Any] = []
    if kb_id is not None:
        p_where.append("kb_id = ?")
        p_params.append(int(kb_id))
    p_rows = conn.execute(f"SELECT id, kb_id, subject_entity_id, predicate, object_entity_id, origin, rule_id, valid_from, valid_to FROM propositions WHERE {' AND '.join(p_where)} ORDER BY recorded_at ASC, id ASC", tuple(p_params)).fetchall()
    if not any(str(pr["origin"] or "") == "rule_inferred" and pr["rule_id"] in ("RULE_TRANSITIVE_2HOP", "RULE_TRANSITIVE_3HOP") for pr in p_rows):
        return set()
    ev_docs_by_prop = _load_prop_evidence_docs(conn, [str(pr["id"]) for pr in p_rows], kb_id=kb_id)
    rel_hidden_triples: set[tuple[int, str, str, str]] = set()
    if _table_exists(conn, "relations"):
        rel_cols = _table_columns(conn, "relations")
        r_where: list[str] = []
        r_params_list: list[Any] = []
        if kb_id is not None and "kb_id" in rel_cols:
            r_where.append("kb_id = ?")
            r_params_list.append(int(kb_id))
        if "superseded_at" in rel_cols:
            r_where.append("superseded_at IS NULL")
        r_sql = "SELECT " + ("kb_id" if "kb_id" in rel_cols else "0 AS kb_id") + ", source_id, type, target_id, sources FROM relations" + (f" WHERE {' AND '.join(r_where)}" if r_where else "")
        for rr in conn.execute(r_sql, tuple(r_params_list)).fetchall():
            try:
                r_srcs = json.loads(rr["sources"] or "[]")
            except (TypeError, ValueError):
                r_srcs = []
            if isinstance(r_srcs, list) and r_srcs and not any(str(s) not in excluded_docs for s in r_srcs):
                rel_hidden_triples.add((int(rr["kb_id"] or 0), str(rr["source_id"]), str(rr["type"]), str(rr["target_id"])))
    visible_props: list[dict[str, Any]] = []
    for pr in p_rows:
        pid = str(pr["id"])
        ev_docs = ev_docs_by_prop.get(pid)
        if ev_docs:
            if not any(doc_id not in excluded_docs for doc_id in ev_docs):
                continue
        elif (int(pr["kb_id"]), str(pr["subject_entity_id"]), str(pr["predicate"]), str(pr["object_entity_id"])) in rel_hidden_triples:
            continue
        visible_props.append({
            "id": pid,
            "kb_id": int(pr["kb_id"]),
            "subject_entity_id": str(pr["subject_entity_id"]),
            "predicate": str(pr["predicate"]),
            "object_entity_id": str(pr["object_entity_id"]),
            "origin": str(pr["origin"] or "asserted"),
            "rule_id": pr["rule_id"],
            "valid_from": try_normalize_utc_instant(pr["valid_from"]),
            "valid_to": try_normalize_utc_instant(pr["valid_to"]),
        })
    return unwitnessed_transitive_proposition_ids(visible_props)


def active_relations(
    conn: sqlite3.Connection,
    *,
    kb_id: int | None = None,
    entity_id: str | None = None,
    include_inferred: bool = True,
    as_of: str | None = None,
    include_hidden: bool = True,
    hidden_doc_ids: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Query active non-superseded relations with proposition provenance, temporal bounds, and contradiction_group_id.

    ``worldview`` of each item is the stored worldview of the relation (the summary of its active propositions, rule U7; ``None`` = not judged). A view applies rule U9 with ``unit_worldview_reader``.
    """
    norm_as_of = normalize_utc_instant(as_of, field="as_of") if as_of is not None else None
    excluded_docs = (hidden_doc_ids if hidden_doc_ids is not None else _excluded_document_ids(conn, include_hidden=False, kb_id=kb_id)) if not include_hidden else set()
    rel_cols = _table_columns(conn, "relations")
    where_parts: list[str] = []
    params: list[Any] = []
    if kb_id is not None:
        where_parts.append("kb_id = ?")
        params.append(int(kb_id))
    if entity_id is not None:
        where_parts.append("(source_id = ? OR target_id = ?)")
        params.extend([entity_id, entity_id])
    if "superseded_at" in rel_cols:
        where_parts.append("superseded_at IS NULL")
    where_sql = f" WHERE {' AND '.join(where_parts)}" if where_parts else ""
    rows = conn.execute(f"SELECT * FROM relations{where_sql}", tuple(params)).fetchall()

    hidden_rel_triples: set[tuple[int, str, str, str]] = set()
    if excluded_docs:
        for rr in rows:
            try:
                r_srcs = json.loads(rr["sources"] or "[]")
            except (TypeError, ValueError):
                r_srcs = []
            if isinstance(r_srcs, list) and r_srcs and not any(str(s) not in excluded_docs for s in r_srcs):
                r_kb = int(rr["kb_id"]) if "kb_id" in rel_cols and rr["kb_id"] is not None else 0
                hidden_rel_triples.add((r_kb, str(rr["source_id"]), str(rr["type"]), str(rr["target_id"])))

    prop_map: dict[tuple[int, str, str, str], list[dict[str, Any]]] = {}
    if _table_exists(conn, "propositions"):
        prop_cols = _table_columns(conn, "propositions")
        has_prop_wv_src = "worldview_source" in prop_cols
        has_prop_wv_disputed = "worldview_disputed" in prop_cols
        extra_prop_cols = ""
        if has_prop_wv_src:
            extra_prop_cols += ", worldview_source"
        if has_prop_wv_disputed:
            extra_prop_cols += ", worldview_disputed"
        p_where = ["superseded_at IS NULL", "object_entity_id IS NOT NULL", "predicate != 'observation'"]
        p_params: list[Any] = []
        if kb_id is not None:
            p_where.append("kb_id = ?")
            p_params.append(int(kb_id))
        if entity_id is not None:
            p_where.append("(subject_entity_id = ? OR object_entity_id = ?)")
            p_params.extend([entity_id, entity_id])
        p_rows = conn.execute(
            f"SELECT id, kb_id, subject_entity_id, predicate, object_entity_id, origin, rule_id, valid_from, valid_to, contradiction_group_id{extra_prop_cols} FROM propositions WHERE {' AND '.join(p_where)} ORDER BY recorded_at ASC, id ASC",
            tuple(p_params),
        ).fetchall()
        ev_docs_by_prop = _load_prop_evidence_docs(conn, [str(pr["id"]) for pr in p_rows], kb_id=kb_id) if (excluded_docs and p_rows) else {}
        staged_props: list[dict[str, Any]] = []
        has_transitive_in_scope = False
        for pr in p_rows:
            pid = str(pr["id"])
            ev_docs = ev_docs_by_prop.get(pid) if excluded_docs else None
            key = (int(pr["kb_id"]), str(pr["subject_entity_id"]), str(pr["predicate"]), str(pr["object_entity_id"]))
            if excluded_docs:
                if ev_docs:
                    excluded_by_hidden = not any(doc_id not in excluded_docs for doc_id in ev_docs)
                else:
                    excluded_by_hidden = key in hidden_rel_triples
            else:
                excluded_by_hidden = False
            p_origin = str(pr["origin"] or "asserted")
            p_rule_id = pr["rule_id"]
            if p_origin == "rule_inferred" and p_rule_id in ("RULE_TRANSITIVE_2HOP", "RULE_TRANSITIVE_3HOP"):
                has_transitive_in_scope = True
            staged_props.append({
                "id": pid,
                "kb_id": int(pr["kb_id"]),
                "subject_entity_id": str(pr["subject_entity_id"]),
                "predicate": str(pr["predicate"]),
                "object_entity_id": str(pr["object_entity_id"]),
                "origin": p_origin,
                "rule_id": p_rule_id,
                "valid_from": try_normalize_utc_instant(pr["valid_from"]),
                "valid_to": try_normalize_utc_instant(pr["valid_to"]),
                "contradiction_group_id": pr["contradiction_group_id"],
                "worldview_source": str(pr["worldview_source"]) if (has_prop_wv_src and pr["worldview_source"] is not None) else None,
                "worldview_disputed": bool(pr["worldview_disputed"]) if has_prop_wv_disputed else False,
                "excluded_by_hidden": excluded_by_hidden,
                "key": key,
            })

        invalid_trans_ids: set[str] = set()
        if excluded_docs and include_inferred and has_transitive_in_scope:
            if entity_id is None:
                invalid_trans_ids = unwitnessed_transitive_proposition_ids([sp for sp in staged_props if not sp["excluded_by_hidden"]])
            else:
                invalid_trans_ids = _unwitnessed_transitive_ids_for_kb(conn, kb_id=kb_id, excluded_docs=excluded_docs)

        for sp in staged_props:
            if sp["id"] in invalid_trans_ids:
                sp["excluded_by_hidden"] = True
            prop_map.setdefault(sp["key"], []).append({
                "id": sp["id"],
                "origin": sp["origin"],
                "rule_id": sp["rule_id"],
                "valid_from": sp["valid_from"],
                "valid_to": sp["valid_to"],
                "contradiction_group_id": sp["contradiction_group_id"],
                "worldview_source": sp["worldview_source"],
                "worldview_disputed": sp["worldview_disputed"],
                "excluded_by_hidden": sp["excluded_by_hidden"],
            })

    out: list[dict[str, Any]] = []
    has_origin_col = "origin" in rel_cols
    has_rule_col = "rule_id" in rel_cols
    has_vf_col = "valid_from" in rel_cols
    has_vt_col = "valid_to" in rel_cols
    has_wv_col = "worldview" in rel_cols
    doc_map = _logical_doc_map(conn, kb_id=kb_id, include_hidden=include_hidden, hidden_doc_ids=excluded_docs)

    for r in rows:
        try:
            props = json.loads(r["props"] or "{}")
        except (TypeError, ValueError):
            props = {}
        if not isinstance(props, dict):
            props = {}
        try:
            sources = json.loads(r["sources"] or "[]")
        except (TypeError, ValueError):
            sources = []
        if not isinstance(sources, list):
            sources = []

        if excluded_docs and sources:
            visible_sources = [str(s) for s in sources if str(s) not in excluded_docs]
            if not visible_sources:
                continue
        else:
            visible_sources = [str(s) for s in sources]
        visible_sources = collapse_document_ids(conn, visible_sources, kb_id=kb_id, include_hidden=include_hidden, hidden_doc_ids=excluded_docs, doc_map=doc_map)

        r_kb_id = int(r["kb_id"]) if "kb_id" in rel_cols and r["kb_id"] is not None else 0
        r_origin = str(r["origin"] or "asserted") if has_origin_col and r["origin"] else "asserted"
        r_rule_id = r["rule_id"] if has_rule_col else None
        raw_vf = r["valid_from"] if (has_vf_col and r["valid_from"] is not None) else (props.get("valid_from") if props.get("valid_from") is not None else props.get("valid_at"))
        raw_vt = r["valid_to"] if (has_vt_col and r["valid_to"] is not None) else (props.get("valid_to") if props.get("valid_to") is not None else props.get("invalid_at"))
        r_vf = try_normalize_utc_instant(raw_vf)
        r_vt = try_normalize_utc_instant(raw_vt)

        p_list = prop_map.get((r_kb_id, str(r["source_id"]), str(r["type"]), str(r["target_id"])))
        if p_list:
            matching = [
                p
                for p in p_list
                if not p["excluded_by_hidden"]
                and (include_inferred or p["origin"] != "rule_inferred")
                and (norm_as_of is None or _instant_in_bounds(norm_as_of, p["valid_from"], p["valid_to"]))
            ]
            if not matching:
                continue
            eff_origin, eff_rule_id, eff_vf, eff_vt = dbm._compute_proposition_envelope(matching)
            cg_id = next((p["contradiction_group_id"] for p in matching if p["contradiction_group_id"]), None)
            asserted = [p for p in matching if p["origin"] != "rule_inferred"]
            primary = asserted[0] if asserted else matching[0]
            prop_id = primary["id"]
            prop_wv_src = primary["worldview_source"]
            prop_wv_disputed = bool(primary["worldview_disputed"])
        else:
            if not include_inferred and r_origin == "rule_inferred":
                continue
            if norm_as_of is not None and not _instant_in_bounds(norm_as_of, r_vf, r_vt):
                continue
            eff_origin = r_origin
            eff_rule_id = None if eff_origin in ("asserted", "cross_linked") else r_rule_id
            cg_id = None
            eff_vf, eff_vt = r_vf, r_vt
            prop_id = None
            prop_wv_src = None
            prop_wv_disputed = False

        out.append({
            "id": str(r["id"]),
            "proposition_id": prop_id,
            "kb_id": r_kb_id,
            "type": str(r["type"]),
            "source_id": str(r["source_id"]),
            "target_id": str(r["target_id"]),
            "props": props,
            "sources": visible_sources,
            "confidence": float(r["confidence"]) if r["confidence"] is not None else 1.0,
            "provisional": bool(r["provisional"]),
            "created_at": float(r["created_at"] or 0.0),
            "origin": eff_origin,
            "rule_id": eff_rule_id,
            "inferred": eff_origin == "rule_inferred",
            "valid_from": eff_vf,
            "valid_to": eff_vt,
            "contradiction_group_id": cg_id,
            "worldview": r["worldview"] if has_wv_col else None,
            "worldview_source": prop_wv_src,
            "worldview_disputed": prop_wv_disputed,
        })
    return out


def unit_worldview_reader(conn: sqlite3.Connection, kb_id: int | None) -> Callable[[str | None], Worldview | None]:
    """Return a function that gives the effective worldview of a unit of the knowledge base of a view (rule U9) from its stored worldview.

    In a shared knowledge base a unit that is not judged takes the knowledge type. In a personal knowledge base, and in a view that has no single knowledge base (``kb_id`` is ``None``), each unit keeps its stored worldview (``None`` = not judged).
    """
    from ..collaboration import worldview as worldview_mod
    from .layer_bridges import layer_kb_worldview

    kb_type = layer_kb_worldview(conn, int(kb_id)) if kb_id is not None else None

    def _read(stored: str | None) -> Worldview | None:
        return worldview_mod.effective_unit_worldview(kb_type, stored)

    return _read


def mixed_ids_for_view(conn: sqlite3.Connection, kb_id: int | None, entity_ids: list[str]) -> set[str]:
    """Return the ids of the mixed entities among ``entity_ids`` (rule U5), with one query. Empty for a view that has no single knowledge base."""
    if kb_id is None or not entity_ids:
        return set()
    from ..collaboration import worldview as worldview_mod

    if len(entity_ids) > 500:
        return worldview_mod.mixed_entity_ids(conn, int(kb_id)) & set(entity_ids)
    return worldview_mod.mixed_entity_ids(conn, int(kb_id), entity_ids)


def _entity_worldview_sources(conn: sqlite3.Connection, kb_id: int | None, entity_ids: list[str] | None = None) -> dict[str, str | None]:
    """Return stored ``worldview_source`` values keyed by entity id."""
    if "worldview_source" not in _table_columns(conn, "entities"):
        return {}
    where: list[str] = []
    params: list[Any] = []
    if kb_id is not None:
        where.append("kb_id = ?")
        params.append(int(kb_id))
    if entity_ids is not None:
        ids = [str(eid) for eid in entity_ids if eid]
        if not ids:
            return {}
        if len(ids) <= 500:
            placeholders = ",".join("?" for _ in ids)
            where.append(f"id IN ({placeholders})")
            params.extend(ids)
    where_sql = f" WHERE {' AND '.join(where)}" if where else ""
    rows = conn.execute(f"SELECT id, worldview_source FROM entities{where_sql}", tuple(params)).fetchall()
    return {str(row["id"]): (str(row["worldview_source"]) if row["worldview_source"] is not None else None) for row in rows}


def graph_json(
    conn: sqlite3.Connection,
    include_hidden: bool = True,
    kb_id: int | None = 0,
    entity_language: str | None = None,
    *,
    include_inferred: bool = True,
    as_of: str | None = None,
) -> dict:
    """엔티티/관계를 vis.js network 형식(nodes/edges)으로. dangling edge 는 제외.

    각 노드에 degree(연결 수)를 실어 UI 가 degree-centrality 임계로 핵심 서브그래프만 표시할 수 있게 한다(전체 N개 렌더 → 큰 그래프의 가시성/스케일 문제 해소). include_hidden=False 면 숨김 문서 전용 엔티티 및 엣지를 제외한다.

    entity_language is the entity language of the viewer (ontology.label_language). It selects the label of each node. None gives the stored main label.

    Each node has ``worldview`` (the effective worldview of the entity, rule U9; ``None`` = not judged) and ``mixed`` (rule U5). Each edge has ``worldview`` (the effective worldview of the relation).
    """
    ents = dbm.all_entities(conn, kb_id=dbm.kb_or_any(kb_id))
    hidden_doc_ids = _excluded_document_ids(conn, include_hidden=include_hidden, kb_id=kb_id)
    doc_map = _logical_doc_map(conn, kb_id=kb_id, include_hidden=include_hidden, hidden_doc_ids=hidden_doc_ids)
    rels = active_relations(conn, kb_id=kb_id, include_inferred=include_inferred, as_of=as_of, include_hidden=include_hidden, hidden_doc_ids=hidden_doc_ids)
    unit_wv = unit_worldview_reader(conn, kb_id)

    visible_nodes: list[dict[str, Any]] = []
    visible_ent_ids = set()
    for e in ents:
        sources = e.sources or []
        if not include_hidden and hidden_doc_ids:
            if sources:
                valid_sources = [s for s in sources if s not in hidden_doc_ids]
                if not valid_sources:
                    # 숨김 문서에서만 나온 엔티티는 제외
                    continue
                node_sources = valid_sources
            else:
                node_sources = sources
        else:
            node_sources = sources
        if node_sources:
            node_sources = collapse_document_ids(conn, list(node_sources), kb_id=kb_id, include_hidden=include_hidden, hidden_doc_ids=hidden_doc_ids, doc_map=doc_map)

        visible_ent_ids.add(e.id)
        visible_nodes.append({
            "id": e.id,
            "label": display_label(e.name, e.aliases, entity_language),
            "group": e.type,
            "sources": node_sources,  # 문서 기반 필터용(문서 클릭 → 그 문서 엔티티만)
            # 관찰 첫 줄 — hover 시 마우스 위치 커스텀 팝업이 쓴다.
            "obs": (e.observations[0][:200] if e.observations else ""),
            "created_at": e.created_at,
            "worldview": unit_wv(e.worldview),
        })
    mixed_ids = mixed_ids_for_view(conn, kb_id, [n["id"] for n in visible_nodes])
    wv_sources = _entity_worldview_sources(conn, kb_id, [n["id"] for n in visible_nodes])
    for n in visible_nodes:
        n["mixed"] = n["id"] in mixed_ids
        n["worldview_source"] = wv_sources.get(n["id"])

    # 양 끝 노드가 모두 존재하는 관계만(고아 엣지는 vis.js 가 유령 노드를 만들어 깨짐).
    edges = [
        {
            "id": f"e{i}",
            "proposition_id": r.get("proposition_id"),
            "from": r["source_id"],
            "to": r["target_id"],
            "label": r["type"],
            "arrows": "to",
            "dashes": bool(r["provisional"] or r["origin"] == "rule_inferred"),
            "provisional": bool(r["provisional"]),
            "origin": r["origin"],
            "rule_id": r["rule_id"],
            "inferred": bool(r["inferred"]),
            "valid_from": r["valid_from"],
            "valid_to": r["valid_to"],
            "contradiction_group_id": r["contradiction_group_id"],
            "sources": list(r.get("sources") or []),
            "worldview": unit_wv(r["worldview"]),
            "worldview_source": r.get("worldview_source"),
            "worldview_disputed": bool(r.get("worldview_disputed", False)),
        }
        for i, r in enumerate(
            r for r in rels if r["source_id"] in visible_ent_ids and r["target_id"] in visible_ent_ids
        )
    ]
    deg: Counter = Counter()
    for e in edges:
        deg[e["from"]] += 1
        deg[e["to"]] += 1

    for n in visible_nodes:
        n["degree"] = deg.get(n["id"], 0)

    max_degree = max((n["degree"] for n in visible_nodes), default=0)
    return {
        "nodes": visible_nodes,
        "edges": edges,
        "stats": {
            "entities": len(visible_nodes),
            "relations": len(edges),
            "max_degree": max_degree,
        },
    }


def _safe_file_name(name_or_path: Any) -> str | None:
    if not name_or_path:
        return None
    val = str(name_or_path).strip()
    if not val:
        return None
    if val.startswith("file://"):
        val = val[len("file://"):]
    base = Path(val).name
    return base if base else None


def latest_extraction_client(conn: sqlite3.Connection, document_id: str, kb_id: int | None = None) -> str | None:
    """The name of the agent client that made the latest extraction of a document (``raw_response.client_name``). None when the server has no name for the client."""
    if kb_id is not None:
        row = conn.execute("SELECT raw_response FROM extractions WHERE document_id=? AND kb_id=? ORDER BY id DESC LIMIT 1", (document_id, kb_id)).fetchone()
    else:
        row = conn.execute("SELECT raw_response FROM extractions WHERE document_id=? ORDER BY id DESC LIMIT 1", (document_id,)).fetchone()
    if row is None:
        return None
    try:
        raw = json.loads(row["raw_response"] or "{}")
    except (TypeError, ValueError):
        return None
    if not isinstance(raw, dict):
        return None
    if "client_name" in raw:
        name = raw["client_name"]
        return name.strip() or None if isinstance(name, str) else None
    # An extraction from before the record of the name: the name comes from the OAuth client of the extraction.
    from ..ingest.client_extraction import agent_client_name

    oauth_client_id = raw.get("oauth_client_id")
    return agent_client_name(conn, oauth_client_id) if isinstance(oauth_client_id, str) else None


def _document_raw_file(conn: sqlite3.Connection, document_id: str, meta: dict, kb_id: int | None = None) -> tuple[bool, str | None]:
    """(has_raw_file, raw_file_name) of one document: an original file in raw_inbox, or a presentation PDF or an original requested file in the document meta. document_detail() and the docs_brief mode of node_detail() use this one function, thus the two results are always equal."""
    raw_row = None
    try:
        sql = "SELECT file_name, file_ref FROM raw_inbox WHERE document_id = ?"
        params: list[Any] = [document_id]
        if kb_id is not None:
            sql += " AND kb_id = ?"
            params.append(kb_id)
        sql += " AND file_ref IS NOT NULL AND trim(file_ref) != '' ORDER BY id DESC LIMIT 1"
        raw_row = conn.execute(sql, params).fetchone()
    except sqlite3.Error:
        # A database from before the raw_inbox table has no original file.
        raw_row = None
    if raw_row:
        return True, _safe_file_name(raw_row["file_name"]) or _safe_file_name(raw_row["file_ref"])
    pres_pdf = meta.get("presentation_pdf")
    pres_art = pres_pdf.get("artifact_path") if isinstance(pres_pdf, dict) else None
    if pres_art:
        return True, _safe_file_name(pres_pdf.get("file_name")) or _safe_file_name(pres_art)
    orig_file = meta.get("original_requested_file")
    if orig_file:
        return True, _safe_file_name(orig_file)
    return False, None


def _document_has_raw_file(conn: sqlite3.Connection, row: sqlite3.Row, kb_id: int | None = None) -> bool:
    """True when GET /document/raw can supply a file for this document."""
    try:
        meta = json.loads(row["meta"]) if row["meta"] else {}
    except (ValueError, TypeError):
        meta = {}
    return _document_raw_file(conn, row["id"], meta if isinstance(meta, dict) else {}, kb_id=kb_id)[0]


def _doc_language_fields(row: Any, summary: str, detail: str, *, meta: dict[str, Any] | None = None) -> tuple[str | None, str | None, str | None]:
    """Resolve ``(lang, summary_language, content_language)`` strictly from stored columns and script-compatible metadata without calling ``detect_language`` or guessing a fallback locale."""
    from ..translation.detect import compatible_meta_lang, normalize_bcp47

    keys = row.keys() if hasattr(row, "keys") else ()
    raw_lang = row["lang"] if "lang" in keys else None
    doc_lang = normalize_bcp47(raw_lang) if raw_lang else None

    raw_summary_lang = row["summary_lang"] if "summary_lang" in keys else None
    summary_lang_col = normalize_bcp47(raw_summary_lang) if raw_summary_lang else None

    raw_detail_lang = row["detail_lang"] if "detail_lang" in keys else None
    detail_lang_col = normalize_bcp47(raw_detail_lang) if raw_detail_lang else None

    meta_dict: dict[str, Any] = meta if isinstance(meta, dict) else {}
    if not meta_dict and "meta" in keys and row["meta"]:
        try:
            parsed = json.loads(row["meta"])
            if isinstance(parsed, dict):
                meta_dict = parsed
        except (TypeError, ValueError):
            meta_dict = {}
    meta_lang = meta_dict.get("lang") if isinstance(meta_dict.get("lang"), str) else None

    summary_language = summary_lang_col or compatible_meta_lang(summary, meta_lang) or (compatible_meta_lang(summary, doc_lang) if doc_lang else None)
    content_language = detail_lang_col or compatible_meta_lang(detail, meta_lang) or (compatible_meta_lang(detail, doc_lang) if doc_lang else None)
    return doc_lang, summary_language, content_language


def node_detail(
    conn: sqlite3.Connection,
    entity_id: str,
    include_hidden: bool = True,
    kb_id: int | None = None,
    docs_brief: bool = False,
    entity_language: str | None = None,
    *,
    include_inferred: bool = True,
    as_of: str | None = None,
) -> dict | None:
    """한 노드의 '쓸 수 있는 지식': 전체 observations + 소스 문서(제목·요약·URL) + 타입 있는 이웃. 패널에 그대로 펼친다. 없으면 None.

    When docs_brief is true, each source document has only id, title, url, summary, fetched_at, has_detail, source_type, and has_raw_file (GET /node?docs=brief). The default result does not change.

    entity_language is the entity language of the viewer. ``name`` is then the label in that language and ``aliases`` has the other names (the stored main label first). The names of the neighbors follow the same rule.

    The worldviews are effective worldviews (rule U9; ``None`` = not judged): ``worldview`` and ``mixed`` (rule U5) of the entity, ``observation_worldviews`` (one item for each item of ``observations``, in the same order), ``relation_worldview`` of each neighbor, and ``worldview`` of each proposition.
    """
    norm_as_of = normalize_utc_instant(as_of, field="as_of") if as_of is not None else None
    ent = dbm.get_entity(conn, entity_id, kb_id=dbm.kb_or_any(kb_id))
    if ent is None:
        return None

    hidden_doc_ids = _excluded_document_ids(conn, include_hidden=include_hidden, kb_id=kb_id)
    if not include_hidden and hidden_doc_ids and ent.sources:
        valid_sources = [s for s in ent.sources if s not in hidden_doc_ids]
        if not valid_sources:
            return None
    unit_wv = unit_worldview_reader(conn, kb_id)

    raw_neighbors_meta: list[dict[str, Any]] = []
    for r in active_relations(conn, kb_id=kb_id, entity_id=entity_id, include_inferred=include_inferred, as_of=norm_as_of, include_hidden=include_hidden, hidden_doc_ids=hidden_doc_ids):
        out = r["source_id"] == entity_id
        other = dbm.get_entity(conn, r["target_id"] if out else r["source_id"], kb_id=dbm.kb_or_any(kb_id))
        if other:
            if not include_hidden and hidden_doc_ids and other.sources:
                if not any(s not in hidden_doc_ids for s in other.sources):
                    continue
            raw_neighbors_meta.append({
                "id": other.id,
                "proposition_id": r.get("proposition_id"),
                "name": display_label(other.name, other.aliases, entity_language),
                "type": other.type,
                "rel": r["type"],
                "dir": "out" if out else "in",
                "provisional": r["provisional"],
                "inferred": r["inferred"],
                "valid_from": r["valid_from"],
                "valid_to": r["valid_to"],
                "origin": r["origin"],
                "rule_id": r["rule_id"],
                "contradiction_group_id": r["contradiction_group_id"],
                "relation_worldview": unit_wv(r["worldview"]),
                "worldview_source": r.get("worldview_source"),
                "worldview_disputed": bool(r.get("worldview_disputed", False)),
                "_sources": list(r.get("sources") or []),
            })

    excluded_cache: dict[str, bool] = {entity_id: False}

    def _endpoint_excluded(eid: str | None) -> bool:
        if not eid or include_hidden or not hidden_doc_ids:
            return False
        if eid not in excluded_cache:
            endpoint_ent = dbm.get_entity(conn, eid, kb_id=dbm.kb_or_any(kb_id))
            excluded_cache[eid] = bool(endpoint_ent and endpoint_ent.sources and not any(s not in hidden_doc_ids for s in endpoint_ent.sources))
        return excluded_cache[eid]

    raw_props = dbm.list_entity_propositions(conn, entity_id, kb_id=dbm.kb_or_any(kb_id), include_superseded=False, include_inferred=include_inferred, as_of=norm_as_of)
    invalid_trans_ids: set[str] = set()
    if not include_hidden and hidden_doc_ids and include_inferred and any(str(p.get("origin") or "") == "rule_inferred" and p.get("rule_id") in ("RULE_TRANSITIVE_2HOP", "RULE_TRANSITIVE_3HOP") for p in raw_props):
        invalid_trans_ids = _unwitnessed_transitive_ids_for_kb(conn, kb_id=kb_id, excluded_docs=hidden_doc_ids)

    doc_map = _logical_doc_map(conn, kb_id=kb_id, include_hidden=include_hidden, hidden_doc_ids=hidden_doc_ids)
    propositions = []
    for p in raw_props:
        if str(p["id"]) in invalid_trans_ids:
            continue
        if _endpoint_excluded(p.get("subject_entity_id")) or _endpoint_excluded(p.get("object_entity_id")):
            continue
        raw_ev = p.get("evidence") or []
        if not include_hidden and hidden_doc_ids and raw_ev:
            visible_ev = [ev for ev in raw_ev if ev.get("document_id") not in hidden_doc_ids]
            if not visible_ev:
                continue
        else:
            visible_ev = raw_ev
        collapsed_ev = []
        seen_ev_docs: set[str] = set()
        for ev in visible_ev:
            ev_doc_id = ev.get("document_id")
            if ev_doc_id is not None:
                logical_ev_doc = doc_map.get(str(ev_doc_id), str(ev_doc_id))
                if not include_hidden and logical_ev_doc in hidden_doc_ids:
                    continue
                if logical_ev_doc in seen_ev_docs:
                    continue
                seen_ev_docs.add(logical_ev_doc)
                ev_doc_id = logical_ev_doc
            collapsed_ev.append({
                "document_id": ev_doc_id,
                "quote": ev.get("quote"),
                "span_start": ev.get("span_start"),
                "span_end": ev.get("span_end"),
            })
        if not include_hidden and hidden_doc_ids and raw_ev and not collapsed_ev:
            continue
        propositions.append({
            "id": str(p["id"]),
            "predicate": str(p["predicate"]),
            "object_entity_id": p.get("object_entity_id"),
            "literal_text": p.get("literal_text"),
            "origin": str(p["origin"]),
            "rule_id": p.get("rule_id"),
            "confidence": float(p.get("confidence", 1.0)),
            "valid_from": p.get("valid_from"),
            "valid_to": p.get("valid_to"),
            "evidence": collapsed_ev,
            "contradiction_group_id": p.get("contradiction_group_id"),
            "worldview": unit_wv(p.get("worldview")),
            "worldview_source": p.get("worldview_source"),
            "worldview_disputed": bool(p.get("worldview_disputed", False)),
        })

    collapsed_sources = collapse_document_ids(conn, list(ent.sources or []), kb_id=kb_id, include_hidden=include_hidden, hidden_doc_ids=hidden_doc_ids, doc_map=doc_map)
    documents = []
    for did in collapsed_sources:
        row = dbm.get_document_row(conn, did, kb_id=dbm.kb_or_any(kb_id))
        if row and docs_brief:
            summary_val = dbm.latest_extraction_summary(conn, did, kb_id=dbm.kb_or_any(kb_id)) or ""
            detail_val = row["detail"] or ""
            doc_lang, summary_language, content_language = _doc_language_fields(row, summary_val, detail_val)
            documents.append({
                "id": did,
                "title": row["title"] or "(제목 없음)",
                "url": row["url"] if _is_web_url(row["url"]) else None,
                "summary": summary_val,
                "fetched_at": row["fetched_at"],
                "has_detail": bool(detail_val),
                "source_type": row["source_type"],
                "has_raw_file": _document_has_raw_file(conn, row, kb_id=kb_id),
                "lang": doc_lang,
                "summary_language": summary_language,
                "content_language": content_language,
            })
        elif row:
            summary_val = dbm.latest_extraction_summary(conn, did, kb_id=dbm.kb_or_any(kb_id)) or ""
            detail_val = dbm.get_document_detail(conn, did, kb_id=kb_id) or ""
            doc_lang, summary_language, content_language = _doc_language_fields(row, summary_val, detail_val)
            documents.append({
                "id": did,
                "title": row["title"] or "(제목 없음)",
                "url": row["url"] if _is_web_url(row["url"]) else None,
                "summary": summary_val,
                # 가독 렌더(여러 단락) — 패널에서 '상세'로 펼친다.
                "detail": detail_val,
                "detail_format": dbm.get_document_detail_format(conn, did, kb_id=kb_id),
                "detail_html": dbm.get_document_detail_html(conn, did, kb_id=kb_id) or "",
                # 원시 epoch(초) — MCP 등 API 소비자용.
                "fetched_at": row["fetched_at"],
                "lang": doc_lang,
                "summary_language": summary_language,
                "content_language": content_language,
            })

    shown_name, other_names = display_names(ent.name, ent.aliases, entity_language)
    obs_details = _observation_worldview_details(conn, ent.id, kb_id=kb_id)
    ent_worldview = unit_wv(ent.worldview)
    ent_wv_source = _entity_worldview_sources(conn, kb_id, [ent.id]).get(ent.id)
    wikidata_qid = _entity_same_as_qid({"props": ent.props}) if ent_worldview == "real" else None
    all_cg_ids = [n["contradiction_group_id"] for n in raw_neighbors_meta if n.get("contradiction_group_id")] + [p["contradiction_group_id"] for p in propositions if p.get("contradiction_group_id")]
    cg_meta = _contradiction_meta_map(conn, kb_id=kb_id, group_ids=all_cg_ids)
    neighbors = []
    for n in raw_neighbors_meta:
        n_cg = n.get("contradiction_group_id")
        c_kind, c_cat = cg_meta.get(str(n_cg), (None, None)) if n_cg else (None, None)
        neighbors.append({k: v for k, v in n.items() if k != "_sources"} | {"contradiction_kind": c_kind, "contradiction_category": c_cat})
    doc_titles = {str(d["id"]): str(d.get("title") or "(제목 없음)") for d in documents}
    obs_ev_docs: dict[str, list[str]] = {}
    for p in propositions:
        if p.get("predicate") == "observation":
            ev_list = p.get("evidence")
            ev_dids = [str(ev["document_id"]) for ev in ev_list if isinstance(ev, dict) and ev.get("document_id")] if isinstance(ev_list, list) else []
            if ev_dids:
                obs_ev_docs.setdefault(str(p["id"]), []).extend(ev_dids)
    consolidated_observations = _consolidate_observations(ent.observations, obs_details, obs_ev_docs, unit_wv=unit_wv)
    consolidated_relations = _consolidate_relations(raw_neighbors_meta, propositions, cg_meta, doc_titles)
    ent_contradictions_res = list_contradiction_groups(
        conn,
        kb_id=int(kb_id) if kb_id is not None else 0,
        include_hidden=include_hidden,
        as_of=norm_as_of,
        include_inferred=include_inferred,
        entity_id=ent.id,
        limit=50,
    ) if kb_id is not None else {"conflicts_count": 0, "schema_mismatches_count": 0, "schema_mismatch_rows_count": 0, "total": 0, "groups": []}
    return {
        "id": ent.id,
        "name": shown_name,
        "type": ent.type,
        "aliases": other_names,
        "observations": ent.observations,
        "observation_worldviews": [unit_wv((obs_details.get(obs) or {}).get("worldview")) for obs in ent.observations],
        "observation_proposition_ids": [(obs_details.get(obs) or {}).get("id") for obs in ent.observations],
        "observation_worldview_sources": [(obs_details.get(obs) or {}).get("worldview_source") for obs in ent.observations],
        "observation_worldview_disputed": [bool((obs_details.get(obs) or {}).get("worldview_disputed", False)) for obs in ent.observations],
        "consolidated_observations": consolidated_observations,
        "consolidated_relations": consolidated_relations,
        "contradiction_summary": {
            "conflicts_count": ent_contradictions_res["conflicts_count"],
            "schema_mismatches_count": ent_contradictions_res["schema_mismatches_count"],
            "schema_mismatch_rows_count": ent_contradictions_res["schema_mismatch_rows_count"],
            "total": ent_contradictions_res["total"],
        },
        "contradictions": ent_contradictions_res["groups"],
        "provisional": ent.provisional,
        "worldview": ent_worldview,
        "worldview_source": ent_wv_source,
        "mixed": ent.id in mixed_ids_for_view(conn, kb_id, [ent.id]),
        "wikidata_qid": wikidata_qid,
        "neighbors": neighbors,
        "propositions": propositions,
        "documents": documents,
    }


def _observation_worldview_details(conn: sqlite3.Connection, entity_id: str, *, kb_id: int | None) -> dict[str, dict[str, Any]]:
    """Return id, stored worldview, worldview_source, and worldview_disputed of each active observation proposition by text."""
    if not _table_exists(conn, "propositions"):
        return {}
    prop_cols = _table_columns(conn, "propositions")
    extra_cols = ""
    if "worldview_source" in prop_cols:
        extra_cols += ", worldview_source"
    if "worldview_disputed" in prop_cols:
        extra_cols += ", worldview_disputed"
    sql = f"SELECT id, literal_text, worldview{extra_cols} FROM propositions WHERE subject_entity_id = ? AND predicate = 'observation' AND superseded_at IS NULL AND literal_text IS NOT NULL"
    params: list[Any] = [entity_id]
    if kb_id is not None:
        sql += " AND kb_id = ?"
        params.append(int(kb_id))
    sql += " ORDER BY recorded_at ASC, id ASC"
    out: dict[str, dict[str, Any]] = {}
    has_src = "worldview_source" in prop_cols
    has_disp = "worldview_disputed" in prop_cols
    for row in conn.execute(sql, tuple(params)).fetchall():
        key = str(row["literal_text"])
        wv = str(row["worldview"]) if row["worldview"] is not None else None
        wv_src = str(row["worldview_source"]) if (has_src and row["worldview_source"] is not None) else None
        wv_disp = bool(row["worldview_disputed"]) if has_disp else False
        prev = out.get(key)
        entry = {"id": str(row["id"]), "worldview": wv, "worldview_source": wv_src, "worldview_disputed": wv_disp}
        if prev is not None and prev.get("worldview") == "real" and wv != "real":
            continue
        if prev is None or wv == "real" or (wv == "fictional" and prev.get("worldview") is None):
            out[key] = entry
    return out


def _observation_worldviews(conn: sqlite3.Connection, entity_id: str, *, kb_id: int | None) -> dict[str, str | None]:
    """Return the stored worldview of each active observation proposition of an entity, by its text. When two propositions have the same text, ``real`` comes first, then ``fictional`` (rule U7)."""
    return {k: v.get("worldview") for k, v in _observation_worldview_details(conn, entity_id, kb_id=kb_id).items()}


def graph_neighbors(
    conn: sqlite3.Connection,
    entity_ids: str | list[str],
    exclude_ids: list[str] | None = None,
    limit: int = 50,
    kb_id: int | None = None,
    *,
    directed: bool = False,
    include_inferred: bool = True,
    as_of: str | None = None,
    include_hidden: bool = True,
) -> dict[str, Any]:
    """Return deduplicated 1-hop neighbors of one or more seed entity IDs sorted by degree descending.

    Each neighbor has ``worldview`` (effective, rule U9) and ``mixed`` (rule U5); each ``via`` item has the effective ``worldview`` of its relation.
    """
    norm_as_of = normalize_utc_instant(as_of, field="as_of") if as_of is not None else None
    hidden_doc_ids = _excluded_document_ids(conn, include_hidden=include_hidden, kb_id=kb_id)
    unit_wv = unit_worldview_reader(conn, kb_id)
    ent_cache: dict[str, Any] = {}

    def _get_ent(eid: str) -> Any:
        if eid not in ent_cache:
            ent_cache[eid] = dbm.get_entity(conn, eid, kb_id=dbm.kb_or_any(kb_id))
        return ent_cache[eid]

    def _is_excluded_id(eid: str) -> bool:
        if include_hidden:
            return False
        ent = _get_ent(eid)
        return ent is None or _entity_is_excluded(ent, hidden_doc_ids)

    seeds = [entity_ids] if isinstance(entity_ids, str) else list(entity_ids)
    seen_ids = set(seeds) | set(exclude_ids or [])
    found: dict[str, dict[str, Any]] = {}
    for seed in seeds:
        if _is_excluded_id(seed):
            continue
        for r in active_relations(conn, kb_id=kb_id, entity_id=seed, include_inferred=include_inferred, as_of=norm_as_of, include_hidden=include_hidden, hidden_doc_ids=hidden_doc_ids):
            out = r["source_id"] == seed
            if directed and not out:
                continue
            other_id = r["target_id"] if out else r["source_id"]
            if other_id in seen_ids or _is_excluded_id(other_id):
                continue
            entry = found.setdefault(other_id, {"id": other_id, "name": None, "type": None, "via": []})
            entry["via"].append({
                "from": seed,
                "rel": r["type"],
                "dir": "out" if out else "in",
                "inferred": r["inferred"],
                "valid_from": r["valid_from"],
                "valid_to": r["valid_to"],
                "worldview": unit_wv(r["worldview"]),
            })
    out_list = []
    for oid, entry in found.items():
        other = _get_ent(oid)
        if other is None or (not include_hidden and _entity_is_excluded(other, hidden_doc_ids)):
            continue
        entry["name"] = other.name
        entry["type"] = other.type
        entry["worldview"] = unit_wv(other.worldview)
        oid_rels = active_relations(conn, kb_id=kb_id, entity_id=oid, include_inferred=include_inferred, as_of=norm_as_of, include_hidden=include_hidden, hidden_doc_ids=hidden_doc_ids)
        if not include_hidden:
            oid_rels = [r for r in oid_rels if not _is_excluded_id(r["source_id"]) and not _is_excluded_id(r["target_id"])]
        entry["degree"] = len(oid_rels)
        out_list.append(entry)
    out_list.sort(key=lambda x: x["degree"], reverse=True)
    total = len(out_list)
    out_list = out_list[:limit]
    mixed_ids = mixed_ids_for_view(conn, kb_id, [str(entry["id"]) for entry in out_list])
    for entry in out_list:
        entry["mixed"] = str(entry["id"]) in mixed_ids
    return {"neighbors": out_list, "truncated": total > len(out_list), "omitted": max(0, total - len(out_list))}


def graph_path(
    conn: sqlite3.Connection,
    from_id: str,
    to_id: str,
    max_hops: int = 4,
    kb_id: int | None = None,
    *,
    directed: bool = False,
    include_inferred: bool = True,
    as_of: str | None = None,
    max_path_hops: int = 6,
    max_visited: int = 2000,
    include_hidden: bool = True,
) -> dict[str, Any]:
    """Find the shortest BFS path between two entities within max_hops (directed or undirected).

    Each entity of the path has ``worldview`` (effective, rule U9) and ``mixed`` (rule U5); each relation has its effective ``worldview``.
    """
    norm_as_of = normalize_utc_instant(as_of, field="as_of") if as_of is not None else None
    max_hops = max(1, min(max_hops, max_path_hops))
    hidden_doc_ids = _excluded_document_ids(conn, include_hidden=include_hidden, kb_id=kb_id)
    unit_wv = unit_worldview_reader(conn, kb_id)
    ent_cache: dict[str, Any] = {}

    def _get_ent(eid: str) -> Any:
        if eid not in ent_cache:
            ent_cache[eid] = dbm.get_entity(conn, eid, kb_id=dbm.kb_or_any(kb_id))
        return ent_cache[eid]

    def _is_excluded_id(eid: str) -> bool:
        if include_hidden:
            return False
        ent = _get_ent(eid)
        return ent is None or _entity_is_excluded(ent, hidden_doc_ids)

    if from_id == to_id:
        ent = _get_ent(from_id)
        if ent is None or (not include_hidden and _entity_is_excluded(ent, hidden_doc_ids)):
            return {"found": False, "path": [], "relations": [], "reason": "from_id not found"}
        return {"found": True, "path": [{"id": ent.id, "name": ent.name, "type": ent.type, "worldview": unit_wv(ent.worldview), "mixed": ent.id in mixed_ids_for_view(conn, kb_id, [ent.id])}], "relations": []}

    if not include_hidden and (_is_excluded_id(from_id) or _is_excluded_id(to_id)):
        return {"found": False, "path": [], "relations": [], "hops_tried": max_hops}

    parent: dict[str, tuple[str, str, str, bool, str | None, str | None, str | None, str | None]] = {}
    visited = {from_id}
    q = deque([from_id])
    depth = {from_id: 0}
    visited_count = 0
    while q:
        cur = q.popleft()
        if depth[cur] >= max_hops:
            continue
        for r in active_relations(conn, kb_id=kb_id, entity_id=cur, include_inferred=include_inferred, as_of=norm_as_of, include_hidden=include_hidden, hidden_doc_ids=hidden_doc_ids):
            out = r["source_id"] == cur
            if directed and not out:
                continue
            other_id = r["target_id"] if out else r["source_id"]
            if other_id in visited or _is_excluded_id(other_id):
                continue
            visited.add(other_id)
            parent[other_id] = (cur, r["type"], "out" if out else "in", bool(r["inferred"]), r["rule_id"], r["valid_from"], r["valid_to"], unit_wv(r["worldview"]))
            depth[other_id] = depth[cur] + 1
            if other_id == to_id:
                q.clear()
                break
            q.append(other_id)
            visited_count += 1
            if visited_count > max_visited:
                return {"found": False, "reason": "search space too large"}

    if to_id not in parent and to_id != from_id:
        return {"found": False, "hops_tried": max_hops}

    chain = [to_id]
    rels = []
    cur = to_id
    while cur != from_id:
        prev, rel_type, direction, inferred, rule_id, vf, vt, rel_wv = parent[cur]
        rels.append({
            "type": rel_type,
            "dir": direction,
            "inferred": inferred,
            "rule_id": rule_id,
            "valid_from": vf,
            "valid_to": vt,
            "worldview": rel_wv,
        })
        chain.append(prev)
        cur = prev
    chain.reverse()
    rels.reverse()
    nodes = []
    for nid in chain:
        ent = _get_ent(nid)
        if ent is None:
            return {"found": False, "reason": "path node vanished"}
        nodes.append({"id": ent.id, "name": ent.name, "type": ent.type, "worldview": unit_wv(ent.worldview)})
    mixed_ids = mixed_ids_for_view(conn, kb_id, [str(n["id"]) for n in nodes])
    for n in nodes:
        n["mixed"] = str(n["id"]) in mixed_ids
    return {"found": True, "path": nodes, "relations": rels}


def document_detail(
    conn: sqlite3.Connection,
    document_id: str,
    include_hidden: bool = True,
    kb_id: int | None = None,
    entity_language: str | None = None,
) -> dict | None:
    """한 문서(article)의 우측 패널용 상세 — 제목·출처·요약·상세(detail). 없으면 None.

    좌측 문서를 고르면 그래프 강조에 더해 우측에 이 요약/상세를 펼친다(노드 클릭 없이 문서 자체를 읽게). 노드 목록은 클라이언트가 graph 의 node.sources 로 계산하므로 여기선 싣지 않는다(중복 전송 방지).

    Each node has ``worldview`` (the effective worldview of the entity, rule U9) and ``mixed`` (rule U5). ``statement_counts`` is the count of the statements of the document by worldview in its knowledge base (``document_statement_counts``).
    """
    from ..collaboration import worldview as worldview_mod

    row = dbm.get_document_row(conn, document_id, kb_id=dbm.kb_or_any(kb_id))
    if row is None:
        return None
    doc_status = str(row["extraction_status"] or "extracted") if "extraction_status" in row.keys() else "extracted"
    if not include_hidden and (bool(row["hidden"]) or doc_status == "pending"):
        return None
    doc_kb_id = int(row["kb_id"])
    unit_wv = unit_worldview_reader(conn, doc_kb_id)
    ents = dbm.document_entities(conn, document_id, kb_id=kb_id)
    mixed_ids = mixed_ids_for_view(conn, doc_kb_id, [e.id for e in ents])
    wv_sources = _entity_worldview_sources(conn, doc_kb_id, [e.id for e in ents])
    nodes = []
    for e in ents:
        shown_name, other_names = display_names(e.name, e.aliases or [], entity_language)
        nodes.append({
            "id": e.id,
            "label": shown_name,
            "group": e.type,
            "observations": e.observations or [],
            "aliases": other_names,
            "worldview": unit_wv(e.worldview),
            "worldview_source": wv_sources.get(e.id),
            "mixed": e.id in mixed_ids,
        })
    raw_meta = None
    try:
        raw_meta = row["meta"]
    except (IndexError, KeyError):
        raw_meta = None
    meta_dict: dict = {}
    if raw_meta:
        try:
            meta_dict = json.loads(raw_meta)
        except Exception:
            meta_dict = {}

    raw_text = None
    try:
        raw_text = row["raw_text"]
    except (IndexError, KeyError):
        raw_text = None

    is_stt = bool(
        meta_dict.get("is_stt", False)
        or meta_dict.get("stt_applied", False)
        or meta_dict.get("stt", False)
        or (
            isinstance(meta_dict.get("transcript_segments"), list)
            and len(meta_dict["transcript_segments"]) > 0
        )
        or (raw_text and ("[영상 음성 전사 (STT)]" in raw_text or "[음성 전사 (STT)]" in raw_text))
    )
    is_vlm = bool(
        meta_dict.get("vlm_transcribed", False)
        # The HoYoLAB fetcher writes the section in AsciiDoc ("== "); documents from before RD24 have the Markdown form ("## ").
        or (raw_text and ("== Infographic & Image Transcription" in raw_text or "## Infographic & Image Transcription" in raw_text))
    )

    stt_data = dbm.extract_stt_transcript(raw_text, meta_dict) if is_stt else None
    stt_transcript = stt_data["text"] if stt_data else ""
    stt_segments = stt_data["segments"] if stt_data else []
    stt_truncated = bool(stt_data["stt_truncated"]) if stt_data else False

    # Presentations are sealed for redesign; do not expose presentation state.
    has_presentation = False
    presentation_status = None

    has_raw_file, raw_file_name = _document_raw_file(conn, document_id, meta_dict, kb_id=kb_id)
    extraction_provider, extraction_model = dbm.latest_extraction_model(conn, document_id, kb_id=kb_id)
    extraction_client = latest_extraction_client(conn, document_id, kb_id=kb_id) if extraction_provider == "agent_client" else None

    if "original_requested_file" in meta_dict and meta_dict["original_requested_file"]:
        meta_dict["original_requested_file"] = _safe_file_name(meta_dict["original_requested_file"])
    if isinstance(meta_dict.get("presentation_pdf"), dict):
        pres_dict = dict(meta_dict["presentation_pdf"])
        if pres_dict.get("artifact_path"):
            pres_dict["artifact_path"] = _safe_file_name(pres_dict["artifact_path"])
        meta_dict["presentation_pdf"] = pres_dict
    if isinstance(meta_dict.get("presentation_pdfs"), list):
        clean_pdfs = []
        for p in meta_dict["presentation_pdfs"]:
            if isinstance(p, dict):
                p_copy = dict(p)
                if p_copy.get("artifact_path"):
                    p_copy["artifact_path"] = _safe_file_name(p_copy["artifact_path"])
                clean_pdfs.append(p_copy)
            else:
                clean_pdfs.append(p)
        meta_dict["presentation_pdfs"] = clean_pdfs

    merge_meta, member_count = document_merge_metadata(conn, document_id, include_hidden=include_hidden, kb_id=kb_id, include_members=True)

    summary_val = dbm.latest_extraction_summary(conn, document_id, kb_id=dbm.kb_or_any(kb_id)) or ""
    detail_val = dbm.get_document_detail(conn, document_id, kb_id=kb_id) or ""
    doc_lang, summary_language, content_language = _doc_language_fields(row, summary_val, detail_val, meta=meta_dict)

    return {
        "id": document_id,
        "title": row["title"] or "(제목 없음)",
        "url": row["url"] if _is_web_url(row["url"]) else None,
        "source_type": row["source_type"],
        "summary": summary_val,
        "detail": detail_val,
        "detail_format": dbm.get_document_detail_format(conn, document_id, kb_id=kb_id),
        "detail_html": dbm.get_document_detail_html(conn, document_id, kb_id=kb_id) or "",
        "lang": doc_lang,
        "summary_language": summary_language,
        "content_language": content_language,
        "hidden": bool(row["hidden"]),
        # [동일 주제 출처 병합, docs/implementation/EXPANSION.md] 이 문서에 흡수된 부가 출처(예: GeekNews 글에
        # 병합된 그 프로젝트의 github). 원문 링크 계보를 UI 에서 추적 가능하게.
        "extra_sources": dbm.get_document_extra_sources(conn, document_id, kb_id=kb_id),
        # 원시 epoch(초) — MCP 등 API 소비자용(웹 UI는 이 필드 안 씀).
        "fetched_at": row["fetched_at"],
        "nodes": nodes,
        "raw_truncated": bool(meta_dict.get("raw_truncated", False)),
        "appendix_truncated": bool(meta_dict.get("appendix_truncated", False)),
        "references_truncated": bool(meta_dict.get("references_truncated", False)),
        "pdf_parser_requested": meta_dict.get("pdf_parser_requested"),
        "pdf_parser_used": meta_dict.get("pdf_parser_used"),
        "pdf_parser_fallback": bool(meta_dict.get("pdf_parser_fallback", False)),
        "pdf_parser_fallback_reason": meta_dict.get("pdf_parser_fallback_reason"),
        "pdf_encoding_flaw_detected": bool(meta_dict.get("pdf_encoding_flaw_detected", False)),
        "pdf_encoding_flaws": meta_dict.get("pdf_encoding_flaws") or [],
        "pdf_is_scanned": bool(meta_dict.get("pdf_is_scanned", False)),
        "presentation_pdf": meta_dict.get("presentation_pdf") or {},
        "presentation_pdfs": meta_dict.get("presentation_pdfs") or [],
        "author": row["author"] or meta_dict.get("author"),
        "published_at": row["published_at"] or meta_dict.get("published_at"),
        "orig_chars": meta_dict.get("orig_chars") if meta_dict.get("orig_chars") is not None else (len(raw_text) if raw_text else None),
        "raw_chars": meta_dict.get("raw_chars") if meta_dict.get("raw_chars") is not None else (len(raw_text) if raw_text else None),
        "has_transcript": bool(meta_dict.get("has_transcript", False)),
        "transcript_source": meta_dict.get("transcript_source"),
        "caption_status": meta_dict.get("caption_status"),
        "caption_language": meta_dict.get("caption_language"),
        "is_stt": is_stt,
        "stt_transcript": stt_transcript,
        "transcript_segments": stt_segments,
        "stt_truncated": stt_truncated,
        "stt_orig_chars": meta_dict.get("stt_orig_chars") or meta_dict.get("orig_chars"),
        "stt_raw_chars": meta_dict.get("stt_raw_chars") or meta_dict.get("raw_chars"),
        "stt_language": meta_dict.get("stt_language") or (meta_dict.get("language") if is_stt else None),
        "vlm_transcribed": is_vlm,
        "vlm_images_count": meta_dict.get("vlm_images_count"),
        "vlm_model": meta_dict.get("vlm_model"),
        "vlm_language": meta_dict.get("vlm_language"),
        "has_decision_stream": bool(meta_dict.get("has_decision_stream", False)),
        "resolution_log": meta_dict.get("resolution_log") or [],
        "extraction_status": doc_status,
        "has_presentation": has_presentation,
        "presentation_status": presentation_status,
        "has_raw_file": bool(has_raw_file),
        "raw_file_name": raw_file_name,
        # The provider and the model of the latest extraction (ingestion or regeneration). None when the document has no extraction row.
        "extraction_provider": extraction_provider,
        "extraction_model": extraction_model,
        # The name of the agent client of the latest extraction. None when a server provider made it or the server has no name for the client.
        "extraction_client": extraction_client,
        "meta": meta_dict,
        "statement_counts": worldview_mod.document_statement_counts(conn, doc_kb_id, [document_id])[document_id],
        "member_count": member_count,
        "merge": merge_meta,
    }


def dedup_clusters(conn: sqlite3.Connection, scan: dict, kb_id: int | None = None) -> dict:
    """dedup_scan 결과를 웹 UI 용으로 보강 — 각 문서의 제목·URL·본문길이·적재시각 + keeper 추천.

    scan(=svc.dedup_scan)은 ids/urls/titles/score 만 준다. UI 가 '무엇을 유지할지' 고르게 각 문서 메타를 채우고, 기본 keeper(=최장 본문, 동률이면 최초 적재)를 표시한다 — service.dedup_merge 의 keeper 선정과 동일 규칙(웹/CLI 일관).
    """
    out_clusters = []
    for c in scan.get("clusters", []):
        docs = []
        for did in c["ids"]:
            row = dbm.get_document_row(conn, did, kb_id=dbm.kb_or_any(kb_id))
            if row is None:
                continue
            docs.append({
                "id": did,
                "title": row["title"] or "(제목 없음)",
                "url": row["url"] if _is_web_url(row["url"]) else None,
                "len": len(row["raw_text"] or ""),
                "fetched_at": row["fetched_at"],
            })
        if len(docs) < 2:
            continue
        # keeper = 최장 본문(가장 완전), 동률이면 최초 적재(fetched_at 작은 쪽).
        keeper = max(docs, key=lambda d: (d["len"], -(d["fetched_at"] or 0.0)))["id"]
        out_clusters.append({"score": c.get("score"), "keeper": keeper, "docs": docs})
    return {"documents": scan.get("documents", 0), "clusters": out_clusters}


DOCUMENT_LIST_FILTERS = ("before", "pinned", "hidden", "ids", "text", "detail", "detail_format")
DOCUMENTS_DEFAULT_LIMIT = 300
DOCUMENTS_MAX_LIMIT = 300
DOCUMENTS_MAX_IDS = 100


def _doc_query_clause(alias: str) -> str:
    return f"({alias}.title LIKE ? OR {alias}.url LIKE ?)"


def _doc_text_clause(alias: str) -> str:
    return f"({alias}.title LIKE ? ESCAPE '\\' OR EXISTS (SELECT 1 FROM extractions e WHERE e.id = (SELECT max(e2.id) FROM extractions e2 WHERE e2.document_id = {alias}.id AND e2.kb_id = {alias}.kb_id) AND CASE WHEN json_valid(e.raw_response) THEN json_extract(e.raw_response, '$.summary') END LIKE ? ESCAPE '\\'))"


def _documents_folded_filter(
    conn: sqlite3.Connection,
    since: float | None,
    query: str | None,
    include_hidden: bool = True,
    kb_id: int | None = None,
    *,
    before: tuple[float | None, str] | None = None,
    pinned: bool | None = None,
    hidden: bool | None = None,
    ids: list[str] | None = None,
    text: str | None = None,
    detail: str | None = None,
    detail_format: str | None = None,
) -> tuple[str, str, list[Any]]:
    """Build SQL JOIN and WHERE clauses that fold open merges and search across open merge members."""
    has_dms = _has_merge_tables(conn)
    join_sql = " LEFT JOIN document_merge_state dms ON dms.document_id = d.id" if has_dms else ""
    where: list[str] = []
    params: list[Any] = []
    if has_dms:
        where.append("(dms.role IS NULL OR dms.role IN ('representative', 'compiled'))")
    if kb_id is not None:
        where.append("d.kb_id = ?")
        params.append(kb_id)
    if not include_hidden:
        where.append("d.hidden = 0")
        where.append("coalesce(d.extraction_status, 'extracted') != 'pending'")
    if since is not None:
        where.append("d.fetched_at >= ?")
        params.append(since)
    member_vis = "" if include_hidden else " AND md.hidden = 0 AND coalesce(md.extraction_status, 'extracted') != 'pending'"
    if query:
        like = f"%{query}%"
        if has_dms:
            where.append(f"({_doc_query_clause('d')} OR (dms.merge_id IS NOT NULL AND EXISTS (SELECT 1 FROM document_merge_members mm JOIN documents md ON md.id = mm.document_id WHERE mm.merge_id = dms.merge_id{member_vis} AND {_doc_query_clause('md')})))")
            params.extend([like, like, like, like])
        else:
            where.append(_doc_query_clause("d"))
            params.extend([like, like])
    if pinned is not None:
        where.append("coalesce(d.pinned, 0) = ?")
        params.append(1 if pinned else 0)
    if hidden is not None:
        where.append("coalesce(d.hidden, 0) = ?")
        params.append(1 if hidden else 0)
    if ids is not None:
        where.append(f"d.id IN ({','.join('?' for _ in ids)})" if ids else "0")
        params.extend(ids)
    if text:
        like = "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        if has_dms:
            where.append(f"({_doc_text_clause('d')} OR (dms.merge_id IS NOT NULL AND EXISTS (SELECT 1 FROM document_merge_members mm JOIN documents md ON md.id = mm.document_id WHERE mm.merge_id = dms.merge_id{member_vis} AND {_doc_text_clause('md')})))")
            params.extend([like, like, like, like])
        else:
            where.append(_doc_text_clause("d"))
            params.extend([like, like])
    if detail == "missing":
        where.append("(d.detail IS NULL OR trim(d.detail) = '')")
    elif detail == "mismatched":
        where.append("(d.detail IS NOT NULL AND trim(d.detail) != '' AND lower(coalesce(d.detail_format, 'adoc')) != ?)")
        params.append((detail_format or "adoc").lower())
    if before is not None:
        before_ts, before_id = before
        if before_ts is None:
            where.append("(d.fetched_at IS NULL AND d.id < ?)")
            params.append(before_id)
        else:
            where.append("(d.fetched_at < ? OR (d.fetched_at = ? AND d.id < ?) OR d.fetched_at IS NULL)")
            params.extend([before_ts, before_ts, before_id])
    where_sql = f"WHERE {' AND '.join(where)}" if where else ""
    return join_sql, where_sql, params


def documents_timeline(
    conn: sqlite3.Connection,
    limit: int = 300,
    *,
    since: float | None = None,
    query: str | None = None,
    include_hidden: bool = True,
    kb_id: int | None = None,
    **filters: Any,
) -> list[sqlite3.Row]:
    """List visible logical documents ordered by fetched_at descending then id descending."""
    join_sql, where_sql, params = _documents_folded_filter(conn, since, query, include_hidden=include_hidden, kb_id=kb_id, **filters)
    params.append(limit)
    return conn.execute(
        f"SELECT d.id, d.kb_id, d.title, d.url, d.source_type, d.fetched_at, d.seen, d.watch_enabled, "
        f"d.pinned, d.hidden, coalesce(d.extraction_status, 'extracted') AS extraction_status, "
        f"d.lang, d.summary_lang, d.detail_lang, d.meta, substr(d.detail, 1, 4000) AS detail_sample, "
        f"(d.detail IS NOT NULL AND trim(d.detail) != '') AS has_detail, "
        f"coalesce(d.detail_format, 'adoc') AS detail_format FROM documents d{join_sql} {where_sql} "
        f"ORDER BY d.fetched_at DESC, d.id DESC LIMIT ?",
        params,
    ).fetchall()


def documents_count(
    conn: sqlite3.Connection,
    *,
    since: float | None = None,
    query: str | None = None,
    include_hidden: bool = True,
    kb_id: int | None = None,
    **filters: Any,
) -> int:
    """Count visible logical documents matching the folded timeline filters."""
    join_sql, where_sql, params = _documents_folded_filter(conn, since, query, include_hidden=include_hidden, kb_id=kb_id, **filters)
    return int(conn.execute(f"SELECT COUNT(*) c FROM documents d{join_sql} {where_sql}", params).fetchone()["c"])


def documents_page(
    conn: sqlite3.Connection,
    limit: int = DOCUMENTS_DEFAULT_LIMIT,
    *,
    before: str | None = None,
    include_hidden: bool = False,
    kb_id: int | None = None,
    list_func: Any = None,
    **filters: Any,
) -> dict[str, Any]:
    """One page of the document list for GET /documents: {"documents", "next_before", "total"}.

    The order is fetched_at descending, then id descending. before is the cursor ``<fetched_at>:<id>`` of the last document of the page before (ValueError when it is not valid). next_before is the cursor for the next page, or None when this page is the last. total is the number of documents that match the filters, without the cursor. With no filter and the default limit, "documents" is the same list as documents_list(conn, limit=300, ...).
    """
    limit = max(1, min(int(limit), DOCUMENTS_MAX_LIMIT))
    filters = {k: v for k, v in filters.items() if k in DOCUMENT_LIST_FILTERS and v is not None}
    page_filters = dict(filters)
    if before:
        page_filters["before"] = dbm.decode_documents_cursor(before)
    # One more row than the limit shows that a next page is available.
    docs = (list_func or documents_list)(conn, limit=limit + 1, include_hidden=include_hidden, kb_id=kb_id, **page_filters)
    has_more = len(docs) > limit
    docs = docs[:limit]
    return {
        "documents": docs,
        "next_before": dbm.encode_documents_cursor(docs[-1]["fetched_at"], docs[-1]["id"]) if (has_more and docs) else None,
        "total": documents_count(conn, include_hidden=include_hidden, kb_id=kb_id, **filters),
    }


def documents_list(
    conn: sqlite3.Connection,
    limit: int = 100,
    since: float | None = 0,
    include_hidden: bool = False,
    query: str = "",
    kb_id: int | None = None,
    **kwargs: Any,
) -> list[dict]:
    """좌측 문서 패널용 — 최신순 문서(제목·요약·출처타입·시각).

    The keywords before, pinned, hidden, ids, text, detail, and detail_format go to documents_timeline() (GET /documents, unit LP-5).

    ``statement_counts`` of each document is the count of its statements by worldview in its knowledge base (``document_statement_counts``, one query for each knowledge base of the page).
    """
    filters ={k: kwargs[k] for k in DOCUMENT_LIST_FILTERS if kwargs.get(k) is not None}
    if "since" in kwargs:
        since = kwargs["since"]
    if "include_hidden" in kwargs:
        include_hidden = kwargs["include_hidden"]
    if "query" in kwargs:
        query = kwargs["query"]
    if "limit" in kwargs:
        limit = kwargs["limit"]
    if "kb_id" in kwargs:
        kb_id = kwargs["kb_id"]

    since_filter = None if (since is None or since == 0) else since
    query_filter = query if query else None

    rows = documents_timeline(
        conn,
        limit,
        since=since_filter,
        query=query_filter,
        include_hidden=include_hidden,
        kb_id=kb_id,
        **filters,
    )
    merge_by_id = _batch_list_merge_metadata(conn, rows, kb_id=kb_id)
    counts_by_id = statement_counts_by_document(conn, [(int(r["kb_id"]), str(r["id"])) for r in rows])

    out = []
    for r in rows:
        doc_id = r["id"]
        merge_info = merge_by_id.get(str(doc_id))
        summary_val = dbm.latest_extraction_summary(conn, doc_id, kb_id=dbm.kb_or_any(kb_id)) or ""
        detail_sample = r["detail_sample"] if "detail_sample" in r.keys() and r["detail_sample"] else ""
        doc_lang, summary_language, content_language = _doc_language_fields(r, summary_val, detail_sample)
        out.append({
            "id": doc_id,
            "title": r["title"] or "(제목 없음)",
            "url": r["url"] if _is_web_url(r["url"]) else None,
            "source_type": r["source_type"],
            "fetched_at": r["fetched_at"],
            "seen": r["seen"],                  # 0=미열람(unread) → UI 아이콘
            "watch": r["watch_enabled"],        # 1=주기 재확인 대상 → UI 아이콘
            "pinned": r["pinned"],              # 1=즐겨찾기 → 목록 상단 고정 섹션
            "hidden": r["hidden"],               # 1=숨김 → 기본 목록에서 제외
            "extraction_status": str(r["extraction_status"] or "extracted"),
            "summary": summary_val,
            "lang": doc_lang,
            "summary_language": summary_language,
            "content_language": content_language,
            "has_presentation": False,
            "has_detail": bool(r["has_detail"]) if "has_detail" in r.keys() else False,
            "detail_format": r["detail_format"] if "detail_format" in r.keys() else "adoc",
            "statement_counts": counts_by_id[(int(r["kb_id"]), str(doc_id))],
            "member_count": merge_info[1] if merge_info is not None else 1,
            "merge": merge_info[0] if merge_info is not None else None,
        })
    return out


def statement_counts_by_document(conn: sqlite3.Connection, keys: list[tuple[int, str]]) -> dict[tuple[int, str], dict[str, int]]:
    """Return the statement counts (``document_statement_counts``) of each ``(kb_id, document_id)``, with one call for each knowledge base."""
    from ..collaboration import worldview as worldview_mod

    by_kb: dict[int, list[str]] = {}
    for kb, doc_id in keys:
        by_kb.setdefault(int(kb), []).append(str(doc_id))
    out: dict[tuple[int, str], dict[str, int]] = {}
    for kb, doc_ids in by_kb.items():
        for doc_id, counts in worldview_mod.document_statement_counts(conn, kb, doc_ids).items():
            out[(kb, doc_id)] = counts
    return out


def _resolve_visible_trail_steps(
    conn: sqlite3.Connection,
    trail_steps: list[dict[str, Any]] | None,
    *,
    kb_id: int | None,
    include_hidden: bool,
    hidden_doc_ids: set[str],
) -> list[tuple[Any, dict[str, Any]]]:
    """Deduplicate up to 32 trail steps preserving order and resolve only visible existing entities."""
    if not trail_steps:
        return []
    resolved: list[tuple[Any, dict[str, Any]]] = []
    seen_ids: set[str] = set()
    for step in trail_steps[:32]:
        if not isinstance(step, dict):
            continue
        raw_id = str(step.get("id") or "").strip()
        if not raw_id or raw_id in seen_ids:
            continue
        seen_ids.add(raw_id)
        ent = dbm.get_entity(conn, raw_id, kb_id=dbm.kb_or_any(kb_id))
        if ent is None:
            continue
        if not include_hidden and hidden_doc_ids and ent.sources:
            if not any(s not in hidden_doc_ids for s in ent.sources):
                continue
        resolved.append((ent, step))
    return resolved


def _select_verified_trail_relation(
    hop_rels: list[dict[str, Any]],
    step_meta: dict[str, Any],
) -> dict[str, Any] | None:
    """Select one server-verified active relation between consecutive trail entities.

    Never trusts client via_predicate verbatim; uses client hints only to tie-break among verified DB rows.
    """
    if not hop_rels:
        return None
    ordered = sorted(
        hop_rels,
        key=lambda r: (
            bool(r.get("inferred")),
            str(r.get("type") or ""),
            str(r.get("source_id") or ""),
            str(r.get("target_id") or ""),
            str(r.get("proposition_id") or ""),
        ),
    )
    hint_edge_id = str(step_meta.get("via_edge_id") or "").strip()
    if hint_edge_id:
        for r in ordered:
            if str(r.get("proposition_id") or "") == hint_edge_id or str(r.get("id") or "") == hint_edge_id:
                return r
    hint_pred = str(step_meta.get("via_predicate") or "").strip()
    if hint_pred:
        for r in ordered:
            if str(r.get("type") or "") == hint_pred:
                return r
    return ordered[0]


def synthesis_context(
    conn: sqlite3.Connection,
    entity_ids: list[str],
    compact: bool = False,
    include_hidden: bool = True,
    kb_id: int | None = None,
    *,
    include_inferred: bool = True,
    as_of: str | None = None,
    trail_steps: list[dict[str, Any]] | None = None,
) -> tuple[str, list[str]]:
    """선택 노드들의 지식(관찰·연결·출처요약)을 LLM 종합용 컨텍스트 텍스트로 조립.

    결정론적(LLM 없음) — 이 텍스트가 summarize_search 의 근거가 된다. (context, names). compact=True (MCP 용): 관찰은 앞 3개로 자르고 출처요약은 생략해 에이전트의 컨텍스트 윈도우를 아낀다(docs/design/MCP_SUPPORT.md 참고).

    When ``trail_steps`` is provided, prepends a server-verified ordered Thought Trail chain (``== 사고 사슬 (Thought Trail)``) and shared trail sources (``== 사슬 공유 출처 (Shared Trail Sources)``) before individual entity blocks. Existing ``entity_ids``-only callers behave identically.

    The worldview rule is the rule of the search context (``retrieval.query._build_context``, KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 12): the context of a shared knowledge base of the type `fictional` starts with one line for the whole knowledge base; the context of a personal knowledge base (and of a context without a knowledge base) marks each `fictional` entity, observation, and relation with ``FICTION_MARK``. A not-judged unit has no mark.
    """
    from ..collaboration.worldview import kb_knowledge_type
    from ..extract.prompts import FICTION_MARK

    norm_as_of = normalize_utc_instant(as_of, field="as_of") if as_of is not None else None
    blocks: list[str] = []
    names: list[str] = []
    hidden_doc_ids = _excluded_document_ids(conn, include_hidden=include_hidden, kb_id=kb_id)
    kb_type = kb_knowledge_type(conn, int(kb_id)) if kb_id is not None else None
    mark_units = kb_type is None
    if kb_type == "fictional":
        blocks.append("[WORLDVIEW: fictional] Treat all entities and relations below strictly within the fictional canon; do not import real-world facts.")

    def _mark(unit_worldview: object) -> str:
        return f"{FICTION_MARK} " if mark_units and unit_worldview == "fictional" else ""

    doc_map: dict[str, str] | None = None

    def _get_doc_map() -> dict[str, str]:
        nonlocal doc_map
        if doc_map is None:
            doc_map = _logical_doc_map(conn, kb_id=kb_id, include_hidden=include_hidden, hidden_doc_ids=hidden_doc_ids)
        return doc_map

    verified_trail = _resolve_visible_trail_steps(
        conn,
        trail_steps,
        kb_id=kb_id,
        include_hidden=include_hidden,
        hidden_doc_ids=hidden_doc_ids,
    )

    if verified_trail:
        trail_lines = ["== 사고 사슬 (Thought Trail)"]
        first_ent = verified_trail[0][0]
        trail_lines.append(f"1. {_mark(first_ent.worldview)}{first_ent.name} ({first_ent.type})")
        for idx in range(1, len(verified_trail)):
            prev_ent = verified_trail[idx - 1][0]
            curr_ent, step_meta = verified_trail[idx]
            hop_rels = [
                r
                for r in active_relations(
                    conn,
                    kb_id=kb_id,
                    entity_id=prev_ent.id,
                    include_inferred=include_inferred,
                    as_of=norm_as_of,
                    include_hidden=include_hidden,
                    hidden_doc_ids=hidden_doc_ids,
                )
                if (r["source_id"] == prev_ent.id and r["target_id"] == curr_ent.id)
                or (r["source_id"] == curr_ent.id and r["target_id"] == prev_ent.id)
            ]
            chosen = _select_verified_trail_relation(hop_rels, step_meta)
            if chosen is not None:
                out = chosen["source_id"] == prev_ent.id
                tags: list[str] = []
                if chosen["inferred"]:
                    tags.append("inferred")
                if chosen["contradiction_group_id"]:
                    tags.append("conflict")
                if chosen["valid_from"] or chosen["valid_to"]:
                    tags.append(f"{chosen['valid_from'] or '..'}..{chosen['valid_to'] or '..'}")
                tag_suffix = f" [{' '.join(tags)}]" if tags else ""
                arrow = "→" if out else "←"
                trail_lines.append(
                    f"   --[{_mark(chosen['worldview'])}{chosen['type']}{tag_suffix}] {arrow} {idx + 1}. {_mark(curr_ent.worldview)}{curr_ent.name} ({curr_ent.type})"
                )
            else:
                trail_lines.append(
                    f"   --[직접 연결 없음 (사용자 선택)]-- {idx + 1}. {_mark(curr_ent.worldview)}{curr_ent.name} ({curr_ent.type})"
                )
        blocks.append("\n".join(trail_lines))

        if len(verified_trail) >= 2:
            dmap = _get_doc_map()
            doc_to_trail_ents: dict[str, list[str]] = {}
            for ent, _ in verified_trail:
                raw_srcs = [s for s in (ent.sources or []) if include_hidden or s not in hidden_doc_ids]
                collapsed = collapse_document_ids(
                    conn,
                    raw_srcs,
                    kb_id=kb_id,
                    include_hidden=include_hidden,
                    hidden_doc_ids=hidden_doc_ids,
                    doc_map=dmap,
                )
                for did in dict.fromkeys(collapsed):
                    if not include_hidden and did in hidden_doc_ids:
                        continue
                    doc_to_trail_ents.setdefault(did, []).append(ent.name)
            shared_docs = [(did, ent_names) for did, ent_names in doc_to_trail_ents.items() if len(ent_names) >= 2]
            shared_docs.sort(key=lambda item: (-len(item[1]), item[0]))
            if shared_docs:
                shared_lines = ["== 사슬 공유 출처 (Shared Trail Sources)"]
                for did, ent_names in shared_docs:
                    doc_row = dbm.get_document_row(conn, did, kb_id=dbm.kb_or_any(kb_id))
                    doc_title = str(doc_row["title"] or did) if doc_row is not None else did
                    shared_lines.append(f"- {doc_title} (공유 엔티티: {', '.join(ent_names)})")
                    if not compact:
                        summ = dbm.latest_extraction_summary(conn, did, kb_id=dbm.kb_or_any(kb_id))
                        if summ:
                            shared_lines.append(f"  초록: {summ}")
                blocks.append("\n".join(shared_lines))

        effective_ids: list[str] = []
        seen_eff: set[str] = set()
        for ent, _ in verified_trail:
            if ent.id not in seen_eff:
                seen_eff.add(ent.id)
                effective_ids.append(ent.id)
        for eid in entity_ids:
            if eid not in seen_eff:
                seen_eff.add(eid)
                effective_ids.append(eid)
    else:
        effective_ids = list(entity_ids)

    for eid in effective_ids:
        ent = dbm.get_entity(conn, eid, kb_id=dbm.kb_or_any(kb_id))
        if ent is None:
            continue
        if not include_hidden and hidden_doc_ids and ent.sources:
            if not any(s not in hidden_doc_ids for s in ent.sources):
                continue
        names.append(ent.name)
        parts = [f"== {_mark(ent.worldview)}{ent.name} ({ent.type})"]
        if ent.aliases:
            parts.append("별칭: " + ", ".join(ent.aliases))
        if ent.observations:
            obs = ent.observations[:3] if compact else ent.observations
            obs_wv = _observation_worldviews(conn, ent.id, kb_id=kb_id) if mark_units else {}
            parts.append("관찰: " + " ".join(f"{_mark(obs_wv.get(o))}{o}" for o in obs))
        rels = []
        for r in active_relations(conn, kb_id=kb_id, entity_id=eid, include_inferred=include_inferred, as_of=norm_as_of, include_hidden=include_hidden, hidden_doc_ids=hidden_doc_ids):
            out = r["source_id"] == eid
            other = dbm.get_entity(conn, r["target_id"] if out else r["source_id"], kb_id=dbm.kb_or_any(kb_id))
            if other:
                if not include_hidden and hidden_doc_ids and other.sources:
                    if not any(s not in hidden_doc_ids for s in other.sources):
                        continue
                tags = []
                if r["inferred"]:
                    tags.append("inferred")
                if r["contradiction_group_id"]:
                    tags.append("conflict")
                if r["valid_from"] or r["valid_to"]:
                    tags.append(f"{r['valid_from'] or '..'}..{r['valid_to'] or '..'}")
                tag_suffix = f" [{' '.join(tags)}]" if tags else ""
                rels.append(f"{_mark(r['worldview'])}{r['type']}{tag_suffix} {'→' if out else '←'} {other.name}")
        if rels:
            parts.append("연결: " + ", ".join(rels[:12]))
        if not compact:
            dmap = _get_doc_map()
            for did in collapse_document_ids(conn, list(ent.sources or []), kb_id=kb_id, include_hidden=include_hidden, hidden_doc_ids=hidden_doc_ids, doc_map=dmap):
                summ = dbm.latest_extraction_summary(conn, did, kb_id=dbm.kb_or_any(kb_id))
                if summ:
                    parts.append(f"출처 초록: {summ}")
        blocks.append("\n".join(parts))
    return "\n\n".join(blocks), names


def synthesize(
    conn: sqlite3.Connection,
    provider: Any,
    entity_ids: list[str],
    query: str | None = None,
    kb_id: int | None = None,
    include_hidden: bool = True,
    *,
    trail_steps: list[dict[str, Any]] | None = None,
) -> dict:
    """선택 노드들을 아우르는 종합 지식 문서(인용 포함, 한국어)를 생성.

    summarize_search 재사용(검색 정리와 동일 경로) — 컨텍스트는 그래프(관찰·연결·출처요약). 비용(LLM 호출)이 있으므로 호출측(API)에서 토큰 인증 + 명시적 액션으로만 부른다.

    The provider gets the knowledge type of the knowledge base as ``worldview``, as for a search (``retrieval.query.search``): ``None`` for a personal knowledge base, whose context marks the fictional units.
    """
    from ..collaboration.worldview import kb_knowledge_type
    from ..extract.provider import _accepts_kwarg

    context, names = synthesis_context(
        conn,
        entity_ids,
        include_hidden=include_hidden,
        kb_id=kb_id,
        trail_steps=trail_steps,
    )
    if not names:
        return {"error": "유효한 노드가 없습니다"}
    if not hasattr(provider, "summarize_search"):
        return {"error": "이 provider 는 종합을 지원하지 않습니다"}
    q = query or f"선택한 항목들({', '.join(names)})을 아우르는 핵심 지식을 정리해줘."
    wv = kb_knowledge_type(conn, int(kb_id)) if kb_id is not None else None
    if _accepts_kwarg(provider.summarize_search, "worldview"):
        summarize_fn: Any = provider.summarize_search
        answer = summarize_fn(q, context, worldview=wv)
    else:
        answer = provider.summarize_search(q, context)
    result: dict[str, Any] = {"answer": answer, "entities": names, "query": q}
    if trail_steps:
        hidden_doc_ids = _excluded_document_ids(conn, include_hidden=include_hidden, kb_id=kb_id)
        verified_trail = _resolve_visible_trail_steps(
            conn,
            trail_steps,
            kb_id=kb_id,
            include_hidden=include_hidden,
            hidden_doc_ids=hidden_doc_ids,
        )
        result["trail_ids"] = [ent.id for ent, _ in verified_trail]
    return result


def _encode_entity_picker_cursor(degree: int, name_lower: str, entity_id: str) -> str:
    raw = json.dumps({"d": int(degree), "n": name_lower, "id": entity_id}, separators=(",", ":"), sort_keys=True, ensure_ascii=False).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _decode_entity_picker_cursor(cursor: str) -> tuple[int, str, str]:
    if not isinstance(cursor, str) or not cursor or not cursor.isascii():
        raise ValueError("invalid_cursor")
    padding = "=" * (-len(cursor) % 4)
    try:
        raw = base64.urlsafe_b64decode((cursor + padding).encode("ascii"))
        parsed = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("invalid_cursor") from exc
    if not isinstance(parsed, dict) or set(parsed.keys()) != {"d", "n", "id"}:
        raise ValueError("invalid_cursor")
    deg, name_low, eid = parsed["d"], parsed["n"], parsed["id"]
    if isinstance(deg, bool) or not isinstance(deg, int) or deg < 0:
        raise ValueError("invalid_cursor")
    if not isinstance(name_low, str) or not isinstance(eid, str) or not eid:
        raise ValueError("invalid_cursor")
    return deg, name_low, eid


def entities_picker_list(
    conn: sqlite3.Connection,
    *,
    kb_id: int,
    q: str = "",
    entity_type: str | None = None,
    limit: int = 100,
    cursor: str | None = None,
    include_hidden: bool = False,
    entity_language: str | None = None,
) -> dict[str, Any]:
    """Return a lightweight paginated entity list for console pickers without building full graph payloads."""
    tid = int(kb_id)
    bounded_limit = max(1, min(int(limit), 200))
    cursor_key: tuple[int, str, str] | None = None
    if cursor:
        c_deg, c_name, c_id = _decode_entity_picker_cursor(cursor)
        cursor_key = (-c_deg, c_name, c_id)

    hidden_doc_ids = _excluded_document_ids(conn, include_hidden=include_hidden, kb_id=tid)
    ents = dbm.all_entities(conn, kb_id=tid)
    visible_ents: list[Any] = []
    visible_ids: set[str] = set()
    for e in ents:
        sources = e.sources or []
        if not include_hidden and hidden_doc_ids and sources:
            if not any(s not in hidden_doc_ids for s in sources):
                continue
        visible_ents.append(e)
        visible_ids.add(e.id)

    deg: Counter[str] = Counter()
    if visible_ids:
        rels = active_relations(
            conn,
            kb_id=tid,
            include_inferred=True,
            include_hidden=include_hidden,
            hidden_doc_ids=hidden_doc_ids,
        )
        for r in rels:
            src, dst = str(r["source_id"]), str(r["target_id"])
            if src in visible_ids and dst in visible_ids:
                deg[src] += 1
                deg[dst] += 1

    clean_type = str(entity_type or "").strip() or None
    clean_q = str(q or "").strip().lower()
    matched: list[tuple[tuple[int, str, str], Any, str, int]] = []
    for e in visible_ents:
        if clean_type is not None and e.type != clean_type:
            continue
        disp = display_label(e.name, e.aliases, entity_language)
        if clean_q:
            haystack_hit = (
                clean_q in disp.lower()
                or clean_q in e.name.lower()
                or clean_q in (e.norm_name or "").lower()
                or any(clean_q in str(a).lower() for a in (e.aliases or []))
            )
            if not haystack_hit:
                continue
        d_val = int(deg.get(e.id, 0))
        sort_key = (-d_val, disp.lower(), e.id)
        matched.append((sort_key, e, disp, d_val))

    matched.sort(key=lambda row: row[0])
    total = len(matched)
    if cursor_key is not None:
        filtered = [row for row in matched if row[0] > cursor_key]
    else:
        filtered = matched
    page_rows = filtered[:bounded_limit]
    has_more = len(filtered) > bounded_limit

    unit_wv = unit_worldview_reader(conn, tid)
    page_ids = [row[1].id for row in page_rows]
    mixed_ids = mixed_ids_for_view(conn, tid, page_ids) if page_ids else set()
    items = [
        {
            "id": ent.id,
            "name": disp,
            "type": ent.type,
            "degree": d_val,
            "worldview": unit_wv(ent.worldview),
            "mixed": ent.id in mixed_ids,
        }
        for _key, ent, disp, d_val in page_rows
    ]
    next_cursor = None
    if has_more and page_rows:
        last_sort, last_ent, _last_disp, last_deg = page_rows[-1]
        next_cursor = _encode_entity_picker_cursor(last_deg, last_sort[1], last_ent.id)
    return {
        "items": items,
        "next_cursor": next_cursor,
        "total": total,
    }


def theme_summary(conn: sqlite3.Connection, include_hidden: bool = True, kb_id: int | None = 0) -> dict[str, int]:
    """테마 DB의 기본 지표 요약(문서 수, 엔티티 수, 관계 수)."""
    doc_count = documents_count(conn, include_hidden=include_hidden, kb_id=kb_id)

    ent_sql = "SELECT count(*) FROM entities"
    ent_params: list[Any] = []
    if kb_id is not None:
        ent_sql += " WHERE kb_id = ?"
        ent_params.append(kb_id)
    ent_count = conn.execute(ent_sql, ent_params).fetchone()[0]

    rel_sql = "SELECT count(*) FROM relations"
    rel_params: list[Any] = []
    if kb_id is not None:
        rel_sql += " WHERE kb_id = ?"
        rel_params.append(kb_id)
    rel_count = conn.execute(rel_sql, rel_params).fetchone()[0]

    return {
        "documents": int(doc_count),
        "entities": int(ent_count),
        "relations": int(rel_count),
    }


def _single_line_observation_preview(raw_observations: Any, *, max_chars: int = 160) -> str:
    if isinstance(raw_observations, str):
        try:
            items = json.loads(raw_observations)
        except (TypeError, ValueError):
            items = []
    elif isinstance(raw_observations, list):
        items = raw_observations
    else:
        items = []
    for item in items:
        text = " ".join(str(item).split()).strip()
        if text:
            return text[:max_chars]
    return ""


def kb_cross_layer_bridges_detail(
    conn: sqlite3.Connection,
    *,
    kb_id: int,
    entity_id: str | None = None,
    target_theme_id: int | None = None,
    target_kb_id: int | None = None,
    bridge_kind: str | None = None,
    status: str | None = "active",
    include_hidden: bool = True,
    require_active_target: bool = True,
    viewer_account_id: int | None = None,
    include_virtual: bool = False,
) -> list[dict[str, Any]]:
    """Return read-only cross-layer bridge metadata enriched with theme or direct KB info and 1-line target summary."""
    from ..collaboration import worldview as worldview_mod
    from ..core import ids as core_ids
    from . import layer_bridges

    raw_bridges: list[dict[str, Any]] = []
    if _table_exists(conn, "cross_layer_bridges"):
        raw_bridges = layer_bridges.list_bridges(
            conn,
            source_kb_id=int(kb_id),
            source_entity_id=entity_id,
            target_theme_id=target_theme_id,
            target_kb_id=target_kb_id,
            bridge_kind=bridge_kind,
            status=status,
        )
    if include_virtual and (status is None or status == "active"):
        v_rows = layer_bridges.list_virtual_bridges_for_kb(
            conn,
            kb_id=int(kb_id),
            visible_source_entity_ids={entity_id} if entity_id else None,
            include_hidden=include_hidden,
            viewer_account_id=viewer_account_id,
        )
        for vr in v_rows:
            if target_theme_id is not None and vr.get("target_theme_id") != int(target_theme_id):
                continue
            if target_kb_id is not None and vr.get("target_kb_id") != int(target_kb_id) and vr.get("resolved_target_kb_id") != int(target_kb_id):
                continue
            if bridge_kind is not None and vr.get("bridge_kind") != bridge_kind:
                continue
            raw_bridges.append(vr)
    if not raw_bridges:
        return []

    hidden_source_docs = _excluded_document_ids(conn, include_hidden=include_hidden, kb_id=int(kb_id))
    all_subs = layer_bridges.list_subscriptions(conn, int(kb_id))
    subs_by_theme = {int(s["target_theme_id"]): s for s in all_subs if s.get("target_theme_id") is not None}
    res_cache: dict[int, layer_bridges.CanonicalThemeResolution] = {}
    kb_meta_cache: dict[int, dict[str, Any] | None] = {}
    hidden_target_cache: dict[int, set[str]] = {}
    source_ent_cache: dict[str, Any] = {}
    kb_row = conn.execute("SELECT is_personal, account_id FROM knowledge_bases WHERE id=?", (int(kb_id),)).fetchone()
    is_personal_kb = bool(kb_row is not None and int(kb_row[0] or 0) == 1)
    src_account_id = int(kb_row[1]) if kb_row is not None and kb_row[1] is not None else None
    # The source worldview of a bridge is the effective worldview of its source entity (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 12, rule U9); ``None`` when the entity is not judged in a personal knowledge base.
    src_kb_type = layer_bridges.layer_kb_worldview(conn, int(kb_id))

    def _kb_meta(target_kb: int) -> dict[str, Any] | None:
        if target_kb not in kb_meta_cache:
            row = conn.execute("SELECT id, number, label, state, is_personal, account_id FROM knowledge_bases WHERE id=?", (int(target_kb),)).fetchone()
            if row is None:
                kb_meta_cache[target_kb] = None
            else:
                num_str = core_ids.format_public_id(int(row[1])) if row[1] is not None else None
                kb_meta_cache[target_kb] = {
                    "id": int(row[0]),
                    "number": num_str,
                    "label": str(row[2] or ""),
                    "state": str(row[3] or "active"),
                    # ``None`` for a personal knowledge base: it has no knowledge type.
                    "worldview": layer_bridges.layer_kb_worldview(conn, int(row[0])),
                    "is_personal": bool(int(row[4] or 0) == 1),
                    "account_id": int(row[5]) if row[5] is not None else None,
                }
        return kb_meta_cache[target_kb]

    out: list[dict[str, Any]] = []
    for br in raw_bridges:
        src_eid = str(br["source_entity_id"])
        if src_eid not in source_ent_cache:
            source_ent_cache[src_eid] = dbm.get_entity(conn, src_eid, kb_id=int(kb_id))
        src_ent = source_ent_cache[src_eid]
        if src_ent is None:
            continue
        if not include_hidden and hidden_source_docs:
            if _entity_is_excluded(src_ent, hidden_source_docs):
                continue
            src_doc_id = br.get("source_document_id")
            if src_doc_id and str(src_doc_id) in hidden_source_docs:
                continue

        if br.get("target_theme_id") is not None:
            target_kind = "theme"
            req_tid = int(br["target_theme_id"])
            sub = subs_by_theme.get(req_tid)
            pref_kb = int(sub["preferred_kb_id"]) if sub is not None and sub["preferred_kb_id"] is not None else None
            if req_tid not in res_cache:
                res_cache[req_tid] = layer_bridges.resolve_theme_canonical(conn, req_tid, preferred_kb_id=pref_kb)
            res = res_cache[req_tid]
            if require_active_target and (res.resolved_theme_id is None or res.theme_state != "active"):
                continue

            resolved_kb_id = int(br["resolved_target_kb_id"]) if br.get("resolved_target_kb_id") is not None else res.canonical_kb_id
            kb_info = _kb_meta(resolved_kb_id) if resolved_kb_id is not None else None
            if (kb_info is None or kb_info["state"] != "active") and res.canonical_kb_id is not None:
                resolved_kb_id = res.canonical_kb_id
                kb_info = _kb_meta(resolved_kb_id)
            if require_active_target and (kb_info is None or kb_info["state"] != "active" or resolved_kb_id is None):
                continue
            theme_num = core_ids.format_public_id(int(res.theme_number)) if res.theme_number is not None else None
            theme_label = res.theme_label or ""
            target_wv: str | None = res.theme_knowledge_type if res.theme_knowledge_type in ("real", "fictional") else None
        else:
            target_kind = "kb"
            raw_tkb = br.get("target_kb_id") if br.get("target_kb_id") is not None else br.get("resolved_target_kb_id")
            resolved_kb_id = int(raw_tkb) if raw_tkb is not None else None
            kb_info = _kb_meta(resolved_kb_id) if resolved_kb_id is not None else None
            if require_active_target and (kb_info is None or kb_info["state"] != "active" or resolved_kb_id is None):
                continue
            if kb_info is not None and kb_info["is_personal"] and require_active_target:
                owner_ok = (viewer_account_id is not None and kb_info["account_id"] is not None and int(viewer_account_id) == int(kb_info["account_id"])) or (is_personal_kb and src_account_id is not None and kb_info["account_id"] is not None and src_account_id == int(kb_info["account_id"]))
                if not owner_ok:
                    continue
            theme_num = None
            theme_label = ""
            target_wv = kb_info["worldview"] if kb_info is not None else None

        target_eid = str(br["resolved_target_entity_id"]) if br.get("resolved_target_entity_id") else None
        if target_kind == "kb" and target_wv is None and kb_info is not None and kb_info["is_personal"] and resolved_kb_id is not None:
            # A personal target knowledge base has no knowledge type: the target worldview is the worldview of the target entity.
            target_wv = layer_bridges.direct_target_worldview(conn, resolved_kb_id, target_eid)
        target_name = str(br["target_norm_name"])
        target_summary = ""
        if resolved_kb_id is not None and target_eid is not None:
            t_ent_row = conn.execute("SELECT name, observations, sources FROM entities WHERE id=? AND kb_id=?", (target_eid, resolved_kb_id)).fetchone()
            if t_ent_row is not None:
                if require_active_target:
                    t_hidden = hidden_target_cache.setdefault(resolved_kb_id, _excluded_document_ids(conn, include_hidden=False, kb_id=resolved_kb_id))
                    t_sources = json.loads(t_ent_row[2]) if t_ent_row[2] else []
                    if t_sources and not any(str(s) not in t_hidden for s in t_sources):
                        continue
                target_name = str(t_ent_row[0] or target_name)
                target_summary = _single_line_observation_preview(t_ent_row[1])
            elif require_active_target:
                continue
        elif require_active_target:
            continue

        kb_num = kb_info["number"] if kb_info is not None else None
        kb_lbl = kb_info["label"] if kb_info is not None else ""
        out.append(
            {
                "id": str(br["id"]),
                "source_entity_id": src_eid,
                "source_entity_name": src_ent.name,
                "source_entity_type": src_ent.type,
                "source_document_id": br.get("source_document_id"),
                "source_worldview": worldview_mod.effective_unit_worldview(src_kb_type, src_ent.worldview),
                "target_kind": target_kind,
                "target_theme_number": theme_num,
                "target_theme_label": theme_label,
                "target_kb_number": kb_num,
                "target_kb_label": kb_lbl,
                "target_worldview": target_wv,
                "canonical_kb_number": kb_num,
                "canonical_kb_label": kb_lbl,
                "target_entity_id": target_eid,
                "target_name": target_name,
                "target_norm_name": str(br["target_norm_name"]),
                "target_entity_type": str(br["target_entity_type"]),
                "target_summary": target_summary,
                "bridge_kind": str(br["bridge_kind"]),
                "origin": str(br["origin"]),
                "status": str(br["status"]),
                "confidence": float(br["confidence"]),
                "rationale": str(br.get("rationale") or ""),
                "created_at": float(br["created_at"]),
                "updated_at": float(br["updated_at"]),
            }
        )
    return out


def format_reference_layer_blocks(bridges: list[dict[str, Any]]) -> str:
    """Format cross-layer bridges into isolated read-only [Reference Layer: <theme> (<worldview>)] blocks (CB3)."""
    if not bridges:
        return ""
    grouped: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    for br in bridges:
        key = (
            str(br.get("target_theme_number") or ""),
            str(br.get("target_theme_label") or "Reference"),
            # A target entity of a personal knowledge base that is not judged has no target worldview.
            str(br.get("target_worldview") or "not judged"),
        )
        grouped.setdefault(key, []).append(br)

    blocks: list[str] = []
    for (_tnum, tlabel, twv), items in grouped.items():
        lines = [f"[Reference Layer: {tlabel} ({twv})]"]
        for item in items:
            src_name = str(item.get("source_entity_name") or item.get("source_entity_id") or "")
            tgt_name = str(item.get("target_name") or item.get("target_norm_name") or "")
            tgt_type = str(item.get("target_entity_type") or "Concept")
            kind = str(item.get("bridge_kind") or "")
            kb_num = str(item.get("canonical_kb_number") or "")
            kb_part = f", kb:{kb_num}" if kb_num else ""
            summary = str(item.get("target_summary") or "").strip()
            summary_part = f" — {summary}" if summary else ""
            lines.append(f"- {src_name} --[{kind}]--> {tgt_name} ({tgt_type}{kb_part}){summary_part}")
        lines.append("(Read-only external reference layer; do not treat as assertions of the primary KB.)")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def theme_member_shared_kbs(conn: sqlite3.Connection, theme_id: int) -> list[dict[str, Any]]:
    """Return active non-excluded shared KBs that belong to ``theme_id`` with visible document and entity counts."""
    from ..core import ids as core_ids

    if not _table_exists(conn, "theme_knowledge_bases"):
        return []
    rows = conn.execute(
        "SELECT kb.id, kb.number, kb.label, coalesce(kb.description, '') AS description, kb.knowledge_type "
        "FROM theme_knowledge_bases tk "
        "JOIN knowledge_bases kb ON kb.id = tk.kb_id "
        "JOIN themes t ON t.id = tk.theme_id "
        "WHERE tk.theme_id = ? AND tk.excluded = 0 AND kb.is_personal = 0 AND kb.state = 'active' AND kb.knowledge_type = t.knowledge_type",
        (int(theme_id),),
    ).fetchall()
    members: list[dict[str, Any]] = []
    for row in rows:
        kb_id = int(row["id"])
        raw_num = row["number"]
        kb_num = core_ids.format_public_id(int(raw_num)) if raw_num is not None else str(kb_id)
        doc_count = int(
            conn.execute(
                "SELECT COUNT(*) FROM documents WHERE kb_id = ? AND hidden = 0 AND coalesce(extraction_status, 'extracted') != 'pending'",
                (kb_id,),
            ).fetchone()[0]
        )
        ent_count = int(conn.execute("SELECT COUNT(*) FROM entities WHERE kb_id = ?", (kb_id,)).fetchone()[0])
        ktype = "fictional" if str(row["knowledge_type"] or "") == "fictional" else "real"
        members.append(
            {
                "id": kb_id,
                "kb_number": kb_num,
                "label": str(row["label"] or ""),
                "description": str(row["description"] or ""),
                "knowledge_type": ktype,
                "documents": doc_count,
                "entities": ent_count,
                "url": f"/kb/{kb_num}/",
            }
        )
    members.sort(key=lambda m: (-int(m["documents"]), -int(m["entities"]), int(m["id"])))
    return members


def theme_documents_list(
    conn: sqlite3.Connection,
    theme_id: int,
    *,
    q: str = "",
    kb_number: str | None = None,
    limit: int = 50,
    before: str | None = None,
) -> dict[str, Any]:
    """Return paginated visible documents aggregated across active local shared KBs of ``theme_id``."""
    members = theme_member_shared_kbs(conn, theme_id)
    cleaned_kb = str(kb_number or "").strip() or None
    target_members = [m for m in members if cleaned_kb is None or m["kb_number"] == cleaned_kb]
    if not target_members:
        return {"documents": [], "total": 0, "next_before": None, "knowledge_bases": members}

    member_by_id = {int(m["id"]): m for m in target_members}
    kb_ids = sorted(member_by_id)
    kb_marks = ",".join("?" for _ in kb_ids)

    has_dms = _has_merge_tables(conn)
    join_sql = " LEFT JOIN document_merge_state dms ON dms.document_id = d.id" if has_dms else ""
    base_where = [f"d.kb_id IN ({kb_marks})", "d.hidden = 0", "coalesce(d.extraction_status, 'extracted') != 'pending'"]
    base_params: list[Any] = list(kb_ids)
    if has_dms:
        base_where.append("(dms.role IS NULL OR dms.role IN ('representative', 'compiled'))")

    cleaned_q = str(q or "").strip()
    if cleaned_q:
        esc_like = "%" + cleaned_q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        if has_dms:
            member_vis = " AND md.hidden = 0 AND coalesce(md.extraction_status, 'extracted') != 'pending'"
            base_where.append(f"({_doc_text_clause('d')} OR (dms.merge_id IS NOT NULL AND EXISTS (SELECT 1 FROM document_merge_members mm JOIN documents md ON md.id = mm.document_id WHERE mm.merge_id = dms.merge_id{member_vis} AND {_doc_text_clause('md')})))")
            base_params.extend([esc_like, esc_like, esc_like, esc_like])
        else:
            base_where.append(_doc_text_clause("d"))
            base_params.extend([esc_like, esc_like])

    total_where_sql = "WHERE " + " AND ".join(base_where)
    total = int(conn.execute(f"SELECT COUNT(*) c FROM documents d{join_sql} {total_where_sql}", base_params).fetchone()["c"])

    page_where = list(base_where)
    page_params = list(base_params)
    if before:
        before_ts, before_id = dbm.decode_documents_cursor(before)
        if before_ts is None:
            page_where.append("(d.fetched_at IS NULL AND d.id < ?)")
            page_params.append(before_id)
        else:
            page_where.append("(d.fetched_at < ? OR (d.fetched_at = ? AND d.id < ?) OR d.fetched_at IS NULL)")
            page_params.extend([before_ts, before_ts, before_id])

    bounded_limit = max(1, min(int(limit), DOCUMENTS_MAX_LIMIT))
    page_where_sql = "WHERE " + " AND ".join(page_where)
    page_params.append(bounded_limit + 1)
    rows = conn.execute(
        f"SELECT d.id, d.kb_id, d.title, d.url, d.source_type, d.fetched_at, d.lang, d.summary_lang, d.detail_lang, d.meta, substr(d.detail, 1, 4000) AS detail_sample, (d.detail IS NOT NULL AND trim(d.detail) != '') AS has_detail, coalesce(d.detail_format, 'adoc') AS detail_format FROM documents d{join_sql} {page_where_sql} ORDER BY d.fetched_at DESC, d.id DESC LIMIT ?",
        page_params,
    ).fetchall()

    has_more = len(rows) > bounded_limit
    rows = rows[:bounded_limit]
    merge_by_id = _batch_list_merge_metadata(conn, rows, kb_id=None)
    counts_by_id = statement_counts_by_document(conn, [(int(r["kb_id"]), str(r["id"])) for r in rows])

    documents: list[dict[str, Any]] = []
    for r in rows:
        doc_id = str(r["id"])
        row_kb_id = int(r["kb_id"])
        kb_meta = member_by_id.get(row_kb_id)
        if kb_meta is None:
            continue
        merge_info = merge_by_id.get(doc_id)
        summary_val = dbm.latest_extraction_summary(conn, doc_id, kb_id=row_kb_id) or ""
        detail_sample = r["detail_sample"] if "detail_sample" in r.keys() and r["detail_sample"] else ""
        doc_lang, summary_language, content_language = _doc_language_fields(r, summary_val, detail_sample)
        documents.append(
            {
                "id": doc_id,
                "title": str(r["title"] or "(제목 없음)"),
                "url": r["url"] if _is_web_url(r["url"]) else None,
                "source_type": r["source_type"],
                "fetched_at": r["fetched_at"],
                "summary": summary_val,
                "lang": doc_lang,
                "summary_language": summary_language,
                "content_language": content_language,
                "member_count": int(merge_info[1]) if merge_info is not None else 1,
                "pinned": 0,
                "hidden": 0,
                "kb_number": kb_meta["kb_number"],
                "kb_label": kb_meta["label"],
                "kb_url": kb_meta["url"],
                "has_detail": bool(r["has_detail"]),
                "detail_format": str(r["detail_format"] or "adoc"),
                "statement_counts": counts_by_id[(row_kb_id, doc_id)],
            }
        )
    next_before = dbm.encode_documents_cursor(documents[-1]["fetched_at"], documents[-1]["id"]) if (has_more and documents) else None
    return {"documents": documents, "total": total, "next_before": next_before, "knowledge_bases": members}


def theme_graph_payload(
    conn: sqlite3.Connection,
    theme_id: int,
    *,
    kb_number: str | None = None,
    max_nodes: int = 600,
    max_edges: int = 1800,
    include_layers: bool = False,
    max_remote_layers: int = 3,
    max_remote_nodes: int = 48,
    viewer_account_id: int | None = None,
) -> dict[str, Any]:
    """Return read-only aggregated entity graph across active local shared KBs of ``theme_id``, optionally with bounded cross-layer portal layers.

    Each node has ``worldview`` and ``mixed`` and each edge has ``worldview``, from ``graph_json`` of its knowledge base (effective worldviews, rule U9).
    """
    members = theme_member_shared_kbs(conn, theme_id)
    cleaned_kb = str(kb_number or "").strip() or None
    target_members = [m for m in members if cleaned_kb is None or m["kb_number"] == cleaned_kb]
    if not target_members:
        empty_res: dict[str, Any] = {
            "nodes": [],
            "edges": [],
            "stats": {"nodes": 0, "edges": 0, "documents": 0, "max_degree": 0, "knowledge_bases": 0},
            "knowledge_bases": members,
        }
        if include_layers:
            empty_res["layers"] = []
            empty_res["bridges"] = []
        return empty_res

    per_kb_nodes: list[tuple[dict[str, Any], list[dict[str, Any]]]] = []
    raw_edges: list[dict[str, Any]] = []
    total_docs = 0
    for member in target_members:
        kb_id = int(member["id"])
        total_docs += int(member["documents"])
        g = graph_json(conn, include_hidden=False, kb_id=kb_id)
        nodes_for_kb: list[dict[str, Any]] = []
        # The fields of a theme node are those of ThemeGraphEntityItem (a sealed model), not all the fields of a graph_json node: the theme graph has no worldview_source.
        for n in g.get("nodes") or []:
            nodes_for_kb.append(
                {
                    "id": n["id"],
                    "label": n["label"],
                    "group": n["group"],
                    "sources": n["sources"],
                    "obs": n["obs"],
                    "degree": n["degree"],
                    "created_at": n["created_at"],
                    "kb_number": member["kb_number"],
                    "kb_label": member["label"],
                    "kb_url": member["url"],
                    "worldview": n["worldview"],
                    "mixed": n["mixed"],
                }
            )
        per_kb_nodes.append((member, nodes_for_kb))
        for e in g.get("edges") or []:
            raw_edges.append(
                {
                    "id": f"t{kb_id}_{e['id']}",
                    "source_id": str(e["from"]),
                    "target_id": str(e["to"]),
                    "label": str(e["label"]),
                    "provisional": bool(e.get("provisional")),
                    "origin": e.get("origin"),
                    "rule_id": e.get("rule_id"),
                    "inferred": bool(e.get("inferred")),
                    "valid_from": e.get("valid_from"),
                    "valid_to": e.get("valid_to"),
                    "contradiction_group_id": e.get("contradiction_group_id"),
                    "sources": [str(src) for src in (e.get("sources") or []) if src],
                    "kb_number": member["kb_number"],
                    "worldview": e.get("worldview"),
                }
            )

    bounded_nodes = max(1, min(int(max_nodes), 1200))
    bounded_edges = max(0, min(int(max_edges), 3600))
    non_empty = [(m, nl) for m, nl in per_kb_nodes if nl]
    selected_nodes: list[dict[str, Any]] = []
    if non_empty:
        total_raw = sum(len(nl) for _, nl in non_empty)
        if total_raw <= bounded_nodes:
            for _, nl in non_empty:
                selected_nodes.extend(nl)
        else:
            # Allocate a balanced per-KB node floor before ranking leftovers so smaller member KBs remain visible.
            base_share = max(1, bounded_nodes // len(non_empty))
            leftover: list[dict[str, Any]] = []
            for _, nl in non_empty:
                ranked = sorted(nl, key=lambda n: (-int(n.get("degree") or 0), -len(n.get("sources") or []), str(n["id"])))
                selected_nodes.extend(ranked[:base_share])
                leftover.extend(ranked[base_share:])
            if len(selected_nodes) < bounded_nodes and leftover:
                leftover.sort(key=lambda n: (-int(n.get("degree") or 0), -len(n.get("sources") or []), str(n["id"])))
                selected_nodes.extend(leftover[: bounded_nodes - len(selected_nodes)])
            selected_nodes = selected_nodes[:bounded_nodes]

    selected_ids = {str(n["id"]) for n in selected_nodes}
    edges = [e for e in raw_edges if e["source_id"] in selected_ids and e["target_id"] in selected_ids][:bounded_edges]
    deg: Counter[str] = Counter()
    for e in edges:
        deg[e["source_id"]] += 1
        deg[e["target_id"]] += 1
    for n in selected_nodes:
        n["degree"] = deg.get(str(n["id"]), 0)
    max_degree = max((int(n["degree"]) for n in selected_nodes), default=0)

    result: dict[str, Any] = {
        "nodes": selected_nodes,
        "edges": edges,
        "stats": {
            "nodes": len(selected_nodes),
            "edges": len(edges),
            "documents": total_docs,
            "max_degree": max_degree,
            "knowledge_bases": len(target_members),
        },
        "knowledge_bases": members,
    }
    if include_layers:
        from . import layer_bridges

        kb_num_to_id = {str(m["kb_number"]): int(m["id"]) for m in target_members}
        vis_by_kb: dict[int, set[str]] = {}
        for sn in selected_nodes:
            kid = kb_num_to_id.get(str(sn.get("kb_number") or ""))
            if kid is not None:
                vis_by_kb.setdefault(kid, set()).add(str(sn["id"]))
        portal = layer_bridges.query_theme_portal_subgraph(
            conn,
            theme_id=theme_id,
            visible_source_entities_by_kb=vis_by_kb,
            max_remote_layers=max_remote_layers,
            max_remote_nodes=max_remote_nodes,
            viewer_account_id=viewer_account_id,
        )
        result["layers"] = portal.get("layers") or []
        result["bridges"] = portal.get("bridges") or []
    return result


_OBS_PUNCT_RE = re.compile(r"[^\w\s]", re.UNICODE)
_OBS_WS_RE = re.compile(r"\s+")


def _normalize_obs_text(text: str) -> str:
    cleaned = _OBS_PUNCT_RE.sub(" ", str(text).lower())
    return _OBS_WS_RE.sub(" ", cleaned).strip()


def _obs_ngrams(norm_text: str, n: int = 3) -> set[str]:
    compact = norm_text.replace(" ", "")
    if len(compact) < n:
        return {compact} if compact else set()
    return {compact[i : i + n] for i in range(len(compact) - n + 1)}


def _jaccard_sim(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    inter = len(a & b)
    if inter == 0:
        return 0.0
    return inter / float(len(a | b))


def _consolidate_observations(
    obs_list: list[str],
    obs_details: dict[str, dict[str, Any]],
    obs_ev_docs: dict[str, list[str]],
    *,
    unit_wv: Callable[[str | None], Any],
    similarity_threshold: float = 0.60,
) -> list[dict[str, Any]]:
    """Fold exact normalized observations and cluster near-duplicates (token Jaccard or char 3-gram >= 0.60)."""
    folded: dict[str, dict[str, Any]] = {}
    for raw in obs_list:
        txt = str(raw).strip()
        if not txt:
            continue
        norm = _normalize_obs_text(txt)
        if not norm:
            continue
        meta = obs_details.get(raw) or obs_details.get(txt) or {}
        pid = meta.get("id")
        doc_ids = list(dict.fromkeys(obs_ev_docs.get(str(pid), ()))) if pid else []
        wv = unit_wv(meta.get("worldview"))
        disp = bool(meta.get("worldview_disputed", False))
        bucket = folded.get(norm)
        if bucket is None:
            folded[norm] = {
                "norm": norm,
                "tokens": set(norm.split()),
                "ngrams": _obs_ngrams(norm, 3),
                "mention_count": 1,
                "doc_ids": list(doc_ids),
                "worldviews": [wv] if wv is not None else [],
                "worldview_disputed": disp,
                "proposition_ids": [str(pid)] if pid else [],
                "variants": [{"text": txt, "proposition_id": str(pid) if pid else None, "doc_ids": doc_ids, "worldview": wv}],
            }
        else:
            bucket["mention_count"] += 1
            for d in doc_ids:
                if d not in bucket["doc_ids"]:
                    bucket["doc_ids"].append(d)
            if wv is not None:
                bucket["worldviews"].append(wv)
            if disp:
                bucket["worldview_disputed"] = True
            if pid and str(pid) not in bucket["proposition_ids"]:
                bucket["proposition_ids"].append(str(pid))
            bucket["variants"].append({"text": txt, "proposition_id": str(pid) if pid else None, "doc_ids": doc_ids, "worldview": wv})

    items = sorted(folded.values(), key=lambda b: (-b["mention_count"], -len(b["variants"][0]["text"]), b["norm"]))
    clusters: list[dict[str, Any]] = []
    ngram_index: dict[str, list[int]] = {}
    token_index: dict[str, list[int]] = {}

    for item in items:
        cand_indices: set[int] = set()
        for tok in item["tokens"]:
            for ci in token_index.get(tok, ()):
                cand_indices.add(ci)
        for ng in item["ngrams"]:
            for ci in ngram_index.get(ng, ()):
                cand_indices.add(ci)
        best_ci = -1
        best_sim = similarity_threshold
        for ci in sorted(cand_indices):
            rep = clusters[ci]["_rep"]
            sim = max(_jaccard_sim(item["tokens"], rep["tokens"]), _jaccard_sim(item["ngrams"], rep["ngrams"]))
            if sim >= best_sim:
                best_sim = sim
                best_ci = ci
        if best_ci >= 0:
            cl = clusters[best_ci]
            cl["mention_count"] += item["mention_count"]
            for d in item["doc_ids"]:
                if d not in cl["doc_ids"]:
                    cl["doc_ids"].append(d)
            cl["worldviews"].extend(item["worldviews"])
            cl["worldview_disputed"] = cl["worldview_disputed"] or item["worldview_disputed"]
            for pid in item["proposition_ids"]:
                if pid not in cl["proposition_ids"]:
                    cl["proposition_ids"].append(pid)
            cl["variants"].extend(item["variants"])
        else:
            ci = len(clusters)
            clusters.append({
                "_rep": item,
                "mention_count": item["mention_count"],
                "doc_ids": list(item["doc_ids"]),
                "worldviews": list(item["worldviews"]),
                "worldview_disputed": item["worldview_disputed"],
                "proposition_ids": list(item["proposition_ids"]),
                "variants": list(item["variants"]),
            })
            for tok in item["tokens"]:
                token_index.setdefault(tok, []).append(ci)
            for ng in item["ngrams"]:
                ngram_index.setdefault(ng, []).append(ci)

    out: list[dict[str, Any]] = []
    for cl in clusters:
        variants_sorted = sorted(cl["variants"], key=lambda v: (-len(v["doc_ids"]), -len(v["text"]), v["text"]))
        canon_text = variants_sorted[0]["text"]
        wvs = cl["worldviews"]
        eff_wv = "real" if "real" in wvs else ("fictional" if "fictional" in wvs else None)
        out.append({
            "canonical_text": canon_text,
            "mention_count": int(cl["mention_count"]),
            "doc_count": len(cl["doc_ids"]),
            "doc_ids": cl["doc_ids"],
            "worldview": eff_wv,
            "worldview_disputed": bool(cl["worldview_disputed"]),
            "proposition_ids": cl["proposition_ids"],
            "variants": variants_sorted,
        })
    out.sort(key=lambda c: (-c["mention_count"], -c["doc_count"], c["canonical_text"]))
    return out


def _consolidate_relations(
    raw_neighbors: list[dict[str, Any]],
    propositions: list[dict[str, Any]],
    cg_meta: dict[str, tuple[str, str]],
    doc_titles: dict[str, str],
) -> list[dict[str, Any]]:
    """Group adjacent relation rows by (direction, relation, other_id) with aggregated evidence and contradiction metadata."""
    props_by_id = {str(p["id"]): p for p in propositions}
    groups: dict[tuple[str, str, str], dict[str, Any]] = {}
    for n in raw_neighbors:
        key = (str(n["dir"]), str(n["rel"]), str(n["id"]))
        g = groups.get(key)
        if g is None:
            g_new: dict[str, Any] = {
                "id": str(n["id"]),
                "name": str(n["name"]),
                "type": str(n["type"]),
                "relation": str(n["rel"]),
                "direction": str(n["dir"]),
                "doc_ids": [],
                "origins": [],
                "inferred": bool(n.get("inferred", False)),
                "provisional": bool(n.get("provisional", False)),
                "valid_from": n.get("valid_from"),
                "valid_to": n.get("valid_to"),
                "proposition_ids": [],
                "quotes": [],
                "seen_quotes": set(),
                "contradiction_group_id": None,
                "contradiction_kind": None,
                "contradiction_category": None,
                "relation_worldview": n.get("relation_worldview"),
                "worldview_disputed": bool(n.get("worldview_disputed", False)),
                "row_count": 0,
            }
            groups[key] = g_new
            g = g_new
        g["row_count"] += 1
        origin = str(n.get("origin") or ("rule_inferred" if n.get("inferred") else "asserted"))
        if origin not in g["origins"]:
            g["origins"].append(origin)
        if origin != "rule_inferred":
            g["inferred"] = False
        g["provisional"] = bool(g["provisional"] and n.get("provisional", False))
        if n.get("worldview_disputed"):
            g["worldview_disputed"] = True
        if n.get("relation_worldview") == "real":
            g["relation_worldview"] = "real"
        elif g["relation_worldview"] is None and n.get("relation_worldview") is not None:
            g["relation_worldview"] = n.get("relation_worldview")
        if n.get("valid_from") and (g["valid_from"] is None or str(n["valid_from"]) < str(g["valid_from"])):
            g["valid_from"] = n["valid_from"]
        if n.get("valid_to") and (g["valid_to"] is None or str(n["valid_to"]) > str(g["valid_to"])):
            g["valid_to"] = n["valid_to"]
        for d in n.get("_sources") or ():
            ds = str(d)
            if ds and ds not in g["doc_ids"]:
                g["doc_ids"].append(ds)
        pid = n.get("proposition_id")
        if pid is not None:
            pid_s = str(pid)
            if pid_s not in g["proposition_ids"]:
                g["proposition_ids"].append(pid_s)
            p_obj = props_by_id.get(pid_s)
            if p_obj is not None:
                for ev in p_obj.get("evidence") or ():
                    ev_did = str(ev["document_id"]) if ev.get("document_id") else None
                    if ev_did and ev_did not in g["doc_ids"]:
                        g["doc_ids"].append(ev_did)
                    q_txt = str(ev.get("quote") or "").strip()
                    q_key = (ev_did or "", q_txt)
                    if (ev_did or q_txt) and q_key not in g["seen_quotes"]:
                        g["seen_quotes"].add(q_key)
                        g["quotes"].append({
                            "document_id": ev_did,
                            "doc_title": doc_titles.get(ev_did, "") if ev_did else "",
                            "quote": q_txt,
                        })
        cg = n.get("contradiction_group_id")
        if cg:
            cg_s = str(cg)
            kind, cat = cg_meta.get(cg_s, (None, None))
            if g["contradiction_group_id"] is None or (g["contradiction_category"] != "conflict" and cat == "conflict"):
                g["contradiction_group_id"] = cg_s
                g["contradiction_kind"] = kind
                g["contradiction_category"] = cat

    out: list[dict[str, Any]] = []
    for g in groups.values():
        evidence_count = max(len(g["quotes"]), len(g["proposition_ids"]), len(g["doc_ids"]), g["row_count"])
        out.append({
            "id": g["id"],
            "name": g["name"],
            "type": g["type"],
            "relation": g["relation"],
            "direction": g["direction"],
            "evidence_count": int(evidence_count),
            "doc_count": len(g["doc_ids"]),
            "doc_ids": g["doc_ids"],
            "origins": g["origins"],
            "inferred": bool(g["inferred"]),
            "provisional": bool(g["provisional"]),
            "valid_from": g["valid_from"],
            "valid_to": g["valid_to"],
            "proposition_ids": g["proposition_ids"],
            "quotes": g["quotes"],
            "contradiction_group_id": g["contradiction_group_id"],
            "contradiction_kind": g["contradiction_kind"],
            "contradiction_category": g["contradiction_category"],
            "relation_worldview": g["relation_worldview"],
            "worldview_disputed": bool(g["worldview_disputed"]),
        })
    out.sort(key=lambda r: (0 if r["contradiction_category"] == "conflict" else (1 if r["contradiction_category"] == "schema_mismatch" else 2), -r["doc_count"], -r["evidence_count"], r["relation"], r["name"]))
    return out


def _contradiction_meta_map(conn: sqlite3.Connection, *, kb_id: int | None, group_ids: list[str]) -> dict[str, tuple[str, str]]:
    """Map contradiction group_id -> (kind, category) from Schema v96 contradiction_groups."""
    uniq = list(dict.fromkeys(str(g) for g in group_ids if g))
    if not uniq or not _table_exists(conn, "contradiction_groups"):
        return {}
    out: dict[str, tuple[str, str]] = {}
    for start in range(0, len(uniq), 400):
        chunk = uniq[start : start + 400]
        ph = ",".join("?" for _ in chunk)
        sql = f"SELECT group_id, kind, category FROM contradiction_groups WHERE group_id IN ({ph})"
        params: list[Any] = [*chunk]
        if kb_id is not None:
            sql += " AND kb_id = ?"
            params.append(int(kb_id))
        for row in conn.execute(sql, tuple(params)).fetchall():
            out[str(row["group_id"])] = (str(row["kind"]), str(row["category"]))
    return out


def list_contradiction_groups(
    conn: sqlite3.Connection,
    *,
    kb_id: int,
    category: str | None = None,
    include_hidden: bool = True,
    as_of: str | None = None,
    include_inferred: bool = True,
    entity_id: str | None = None,
    limit: int = 100,
    offset: int = 0,
    max_schema_samples: int = 25,
) -> dict[str, Any]:
    """Return hydrated Schema v96 contradiction groups (conflicts and pattern-grouped schema mismatches) for kb_id."""
    norm_as_of = normalize_utc_instant(as_of, field="as_of") if as_of is not None else None
    safe_limit = max(1, min(500, int(limit)))
    safe_offset = max(0, int(offset))
    empty = {
        "conflicts_count": 0,
        "schema_mismatches_count": 0,
        "schema_mismatch_rows_count": 0,
        "total": 0,
        "limit": safe_limit,
        "offset": safe_offset,
        "groups": [],
    }
    if not _table_exists(conn, "contradiction_groups") or not _table_exists(conn, "contradiction_group_members"):
        return empty

    excluded_docs = _excluded_document_ids(conn, include_hidden=include_hidden, kb_id=int(kb_id))
    doc_map = _logical_doc_map(conn, kb_id=int(kb_id), include_hidden=include_hidden, hidden_doc_ids=excluded_docs)
    raw_groups = conn.execute(
        """
        SELECT group_id, kb_id, category, kind, severity, title, reason, witness_json, resolution_hint, proposition_count, updated_at
        FROM contradiction_groups
        WHERE kb_id = ?
        ORDER BY CASE WHEN category = 'conflict' THEN 0 ELSE 1 END, proposition_count DESC, group_id ASC
        """,
        (int(kb_id),),
    ).fetchall()
    if not raw_groups:
        return empty

    group_ids = [str(r["group_id"]) for r in raw_groups]
    members_by_group: dict[str, list[tuple[str, str, int]]] = {}
    all_prop_ids: list[str] = []
    for start in range(0, len(group_ids), 400):
        chunk = group_ids[start : start + 400]
        ph = ",".join("?" for _ in chunk)
        mrows = conn.execute(
            f"""
            SELECT group_id, proposition_id, role, step_order
            FROM contradiction_group_members
            WHERE kb_id = ? AND group_id IN ({ph})
            ORDER BY step_order ASC, proposition_id ASC
            """,
            (int(kb_id), *chunk),
        ).fetchall()
        for mr in mrows:
            pid = str(mr["proposition_id"])
            members_by_group.setdefault(str(mr["group_id"]), []).append((pid, str(mr["role"] or ""), int(mr["step_order"] or 0)))
            all_prop_ids.append(pid)

    props_by_id: dict[str, dict[str, Any]] = {}
    entity_ids: set[str] = set()
    uniq_pids = list(dict.fromkeys(all_prop_ids))
    if uniq_pids and _table_exists(conn, "propositions"):
        for start in range(0, len(uniq_pids), 400):
            chunk = uniq_pids[start : start + 400]
            ph = ",".join("?" for _ in chunk)
            prows = conn.execute(
                f"""
                SELECT id, subject_entity_id, predicate, object_entity_id, origin, rule_id, valid_from, valid_to, superseded_at
                FROM propositions
                WHERE kb_id = ? AND id IN ({ph})
                """,
                (int(kb_id), *chunk),
            ).fetchall()
            for pr in prows:
                if pr["superseded_at"] is not None:
                    continue
                if not include_inferred and str(pr["origin"] or "") == "rule_inferred":
                    continue
                vf = try_normalize_utc_instant(pr["valid_from"])
                vt = try_normalize_utc_instant(pr["valid_to"])
                if norm_as_of is not None and not _instant_in_bounds(norm_as_of, vf, vt):
                    continue
                subj = str(pr["subject_entity_id"])
                obj = str(pr["object_entity_id"]) if pr["object_entity_id"] is not None else ""
                props_by_id[str(pr["id"])] = {
                    "id": str(pr["id"]),
                    "from_id": subj,
                    "predicate": str(pr["predicate"]),
                    "to_id": obj,
                    "origin": str(pr["origin"] or "asserted"),
                    "rule_id": pr["rule_id"],
                    "valid_from": vf,
                    "valid_to": vt,
                }
                entity_ids.add(subj)
                if obj:
                    entity_ids.add(obj)

    ent_map: dict[str, tuple[str, str]] = {}
    ent_list = sorted(entity_ids)
    for start in range(0, len(ent_list), 400):
        chunk = ent_list[start : start + 400]
        ph = ",".join("?" for _ in chunk)
        for er in conn.execute(f"SELECT id, name, type FROM entities WHERE kb_id = ? AND id IN ({ph})", (int(kb_id), *chunk)).fetchall():
            ent_map[str(er["id"])] = (str(er["name"] or er["id"]), str(er["type"] or ""))

    ev_by_prop: dict[str, list[tuple[str | None, str]]] = {}
    all_doc_ids: set[str] = set()
    visible_pids = list(props_by_id.keys())
    if visible_pids and _table_exists(conn, "proposition_evidence"):
        for start in range(0, len(visible_pids), 400):
            chunk = visible_pids[start : start + 400]
            ph = ",".join("?" for _ in chunk)
            for evr in conn.execute(
                f"SELECT proposition_id, document_id, quote FROM proposition_evidence WHERE kb_id = ? AND proposition_id IN ({ph}) ORDER BY id ASC",
                (int(kb_id), *chunk),
            ).fetchall():
                raw_did = str(evr["document_id"]) if evr["document_id"] is not None else None
                log_did = doc_map.get(raw_did, raw_did) if raw_did else None
                if not include_hidden and log_did and log_did in excluded_docs:
                    continue
                if log_did:
                    all_doc_ids.add(log_did)
                ev_by_prop.setdefault(str(evr["proposition_id"]), []).append((log_did, str(evr["quote"] or "").strip()))

    doc_title_map: dict[str, str] = {}
    doc_list = sorted(all_doc_ids)
    if doc_list and _table_exists(conn, "documents"):
        for start in range(0, len(doc_list), 400):
            chunk = doc_list[start : start + 400]
            ph = ",".join("?" for _ in chunk)
            for dr in conn.execute(f"SELECT id, title FROM documents WHERE kb_id = ? AND id IN ({ph})", (int(kb_id), *chunk)).fetchall():
                doc_title_map[str(dr["id"])] = str(dr["title"] or "(제목 없음)")

    conflicts_count = 0
    schema_mismatches_count = 0
    schema_mismatch_rows_count = 0
    hydrated: list[dict[str, Any]] = []

    for gr in raw_groups:
        gid = str(gr["group_id"])
        cat = str(gr["category"])
        members = members_by_group.get(gid, ())
        matched_assertions: list[dict[str, Any]] = []
        seen_triples: set[tuple[str, str, str, str | None, str | None]] = set()
        involves_entity = entity_id is None
        visible_member_count = 0
        for pid, role, step_order in members:
            p = props_by_id.get(pid)
            if p is None:
                continue
            ev_list = ev_by_prop.get(pid, ())
            if not include_hidden and excluded_docs:
                # Hide proposition if it had evidence rows and none survived hidden filtering.
                if not ev_list and conn.execute("SELECT 1 FROM proposition_evidence WHERE kb_id = ? AND proposition_id = ? LIMIT 1", (int(kb_id), pid)).fetchone() is not None:
                    continue
            visible_member_count += 1
            if entity_id is not None and (p["from_id"] == entity_id or p["to_id"] == entity_id):
                involves_entity = True
            tkey = (p["from_id"], p["predicate"], p["to_id"], p["valid_from"], p["valid_to"])
            if tkey in seen_triples:
                continue
            if cat == "schema_mismatch" and len(matched_assertions) >= max_schema_samples:
                continue
            seen_triples.add(tkey)
            doc_ids = list(dict.fromkeys(d for d, _ in ev_list if d))
            first_doc_id = doc_ids[0] if doc_ids else None
            first_quote = next((q for _, q in ev_list if q), "")
            f_label, f_type = ent_map.get(p["from_id"], (p["from_id"], ""))
            t_label, t_type = ent_map.get(p["to_id"], (p["to_id"], ""))
            matched_assertions.append({
                "prop_id": pid,
                "from_id": p["from_id"],
                "from_label": f_label,
                "from_type": f_type,
                "predicate": p["predicate"],
                "to_id": p["to_id"],
                "to_label": t_label,
                "to_type": t_type,
                "origin": p["origin"],
                "rule_id": p["rule_id"],
                "valid_from": p["valid_from"],
                "valid_to": p["valid_to"],
                "role": role,
                "step_order": step_order,
                "doc_ids": doc_ids,
                "doc_id": first_doc_id,
                "doc_title": doc_title_map.get(first_doc_id, "") if first_doc_id else "",
                "quote": first_quote,
            })

        if not involves_entity or visible_member_count == 0:
            continue
        if cat == "conflict" and len(members) >= 2 and visible_member_count < 2:
            continue

        try:
            witness = json.loads(gr["witness_json"] or "{}")
        except (TypeError, ValueError):
            witness = {}
        if not isinstance(witness, dict):
            witness = {}
        raw_nodes_val = witness.get("nodes")
        w_nodes_raw: list[Any] = raw_nodes_val if isinstance(raw_nodes_val, list) else []
        w_nodes: list[dict[str, str]] = []
        for wn in w_nodes_raw:
            if isinstance(wn, dict) and wn.get("id"):
                wid = str(wn["id"])
                en, et = ent_map.get(wid, (str(wn.get("name") or wid), str(wn.get("type") or "")))
                w_nodes.append({"id": wid, "name": en, "type": et})
            elif isinstance(wn, str) and wn:
                en, et = ent_map.get(wn, (wn, ""))
                w_nodes.append({"id": wn, "name": en, "type": et})
        w_edges = [str(e) for e in (witness.get("edges") or []) if e]
        w_pattern = witness.get("pattern") if isinstance(witness.get("pattern"), dict) else None
        witness_norm = {"nodes": w_nodes, "edges": w_edges, "pattern": w_pattern}

        prop_count = int(gr["proposition_count"]) if (include_hidden and norm_as_of is None and include_inferred) else visible_member_count
        if cat == "conflict":
            conflicts_count += 1
        else:
            schema_mismatches_count += 1
            schema_mismatch_rows_count += prop_count

        if category is not None and cat != category:
            continue
        hydrated.append({
            "group_id": gid,
            "kb_id": int(gr["kb_id"]),
            "category": cat,
            "kind": str(gr["kind"]),
            "severity": str(gr["severity"]),
            "title": str(gr["title"]),
            "reason": str(gr["reason"]),
            "resolution_hint": str(gr["resolution_hint"]),
            "proposition_count": prop_count,
            "updated_at": float(gr["updated_at"]),
            "witness": witness_norm,
            "witness_nodes": [wn["id"] for wn in w_nodes],
            "witness_edges": w_edges,
            "assertions": matched_assertions,
        })

    total = len(hydrated)
    page = hydrated[safe_offset : safe_offset + safe_limit]
    return {
        "conflicts_count": conflicts_count,
        "schema_mismatches_count": schema_mismatches_count,
        "schema_mismatch_rows_count": schema_mismatch_rows_count,
        "total": total,
        "limit": safe_limit,
        "offset": safe_offset,
        "groups": page,
    }
