"""Contributions to a shared knowledge base (SHARED_KNOWLEDGE_BASES_AND_THEMES_DESIGN.md Sections 9.1, 9.4 to 9.6; unit CT-4).

A contribution is a copy of a document of a personal knowledge base in a shared knowledge base K. The copy has its own document ID, its own files, and its own graph in K.

- ``contribute_direct`` copies the document row and its latest extraction and adds the contribution and its merge job, in one transaction.
- ``run_merge_job`` builds the graph of K from the copied extraction. It makes no LLM call (CT24): there is no new extraction, no judge of same entities, and no judge of relations. Embeddings use the fixed embedding model of K and the provider of the server.
- The review actions (Section 9.6), the withdrawal (Section 9.4), and the revisions (Section 9.5) are the other functions of this module.

Facts that this unit checked in the code:
- ``extractions.raw_response`` is the JSON of ``ExtractionResult`` (summary, entities, relations), so the graph comes from it without the model.
- Files are named by the document ID (``data/images/<id>_<n>``, ``data/raw/artifacts/<id>.txt.zst``, ``data/raw/attachments/<id>/``), and a purge deletes them by that ID. Thus the copy gets copies of the files. The uploaded source file of ``raw_inbox`` is not copied.
- ``documents.content_hash`` is the hash of the fetched source text (``ingest.normalize.content_hash``). Regenerate does not change it.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import shutil
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from . import worldview
from ..extract.decision import EXTRACTED_NAME_KEY, Provenance
from ..extract.provider import ExtractionResult
from ..extract.resolver import _call_provider_embed, resolve_or_create
from ..ontology.base import Entity, Relation, new_id
from ..ontology.registry import classify_entity_type, classify_relation_type
from ..ontology.tbox import get_tbox
from ..store import db as dbm
from ..store import document_merge
from ..store import inference as tbox_inference
from ..store import kb_collab
from ..store.temporal import TemporalValidationError, try_normalize_utc_instant, validate_temporal_interval
from ..store.vectors import EmbeddingModelMismatch, is_kb_active_space_eos, make_vector_store, read_embed_pin, read_kb_embedding_spaces, resolve_embed_identity

log = logging.getLogger("claire.contributions")

MERGE_JOB = "contribution_merge"
# A job that is ``running`` for longer than this did not end (its process stopped): the next sweep takes it again.
STALE_JOB_SECONDS = 15 * 60
# Reason codes for reject and remove (design Section 9.3 rule 3).
REASON_CODES = ("off_subject", "wrong_knowledge_type", "duplicate", "low_quality", "spam", "other")
# Keys of ``documents.meta`` that are results of the work in the source knowledge base. The copy does not take them: K makes its own.
_SOURCE_ONLY_META = ("focus", "resolution_log", "heatmap_matrix", "syndication", "model_lineage", "cross_layer_bridges", "bridge_targets", "cross_layer_bridge_suggestions")
_BRIDGE_PAYLOAD_KEYS = frozenset({"cross_layer_bridges", "bridge_targets", "cross_layer_bridge_suggestions"})
# Columns of ``documents`` that the copy does not take from the source.
_COPY_OVERRIDES = {"seen": 1, "watch_enabled": 0, "watch_interval": None, "last_watched_at": None, "watch_reason": None, "pinned": 0, "extraction_status": "extracted", "claim_token": None, "lease_expires_at": None, "claimed_by_client_id": None}


class ContributionError(Exception):
    """A refusal with an HTTP status and a code. ``extra`` goes into the response body."""

    def __init__(self, status: int, code: str, **extra: Any) -> None:
        super().__init__(code)
        self.status = status
        self.code = code
        self.extra = extra


def _check_firewall(conn: sqlite3.Connection, *, source_worldview: str, target_kb_id: int, operation: str) -> None:
    """Enforce the unidirectional ``real -> fictional`` firewall against ``target_kb_id`` and translate refusals to ``ContributionError``."""
    try:
        target_worldview = worldview.effective_worldview(conn, int(target_kb_id))
        worldview.check_worldview_firewall(source_worldview, target_worldview, operation=operation)
    except worldview.WorldviewFirewallError as exc:
        raise ContributionError(exc.status_code, exc.code, **exc.to_details()) from exc


@dataclass(frozen=True, slots=True)
class MergeResult:
    state: str  # the state of the contribution after the job
    error: str = ""  # the code of a failure
    entities: int = 0
    relations: int = 0


# --- copy ------------------------------------------------------------------------------------------------------------


def strip_cross_layer_bridges(payload: Any) -> Any:
    """Return a copy of an extraction, document, contribution, or Offer payload without personal cross-layer bridges."""
    if isinstance(payload, list):
        return [strip_cross_layer_bridges(item) for item in payload]
    if not isinstance(payload, dict):
        return payload
    cleaned: dict[str, Any] = {}
    for key, value in payload.items():
        if key in _BRIDGE_PAYLOAD_KEYS:
            continue
        if key in ("entities", "claire:entities") and isinstance(value, list):
            cleaned[key] = [
                {ek: ev for ek, ev in item.items() if ek not in _BRIDGE_PAYLOAD_KEYS} if isinstance(item, dict) else item
                for item in value
            ]
        elif key in ("meta", "object", "claire:document", "claire:extraction") and isinstance(value, dict):
            cleaned[key] = strip_cross_layer_bridges(value)
        else:
            cleaned[key] = value
    return cleaned


def _strip_bridges_from_raw_response(raw_response: str) -> str:
    """Strip personal cross-layer bridge fields from a stored extraction JSON string before copying into another knowledge base."""
    try:
        parsed = json.loads(raw_response)
    except (TypeError, ValueError):
        return raw_response
    if not isinstance(parsed, dict):
        return raw_response
    cleaned = strip_cross_layer_bridges(parsed)
    if cleaned == parsed:
        return raw_response
    return json.dumps(cleaned, ensure_ascii=False)


def _document_columns(conn: sqlite3.Connection) -> list[str]:
    return [str(r[1]) for r in conn.execute("PRAGMA table_info(documents)")]


def copy_document(conn: sqlite3.Connection, *, source_document_id: str, source_kb_id: int, target_kb_id: int, hidden: bool) -> str:
    """Copy one ``documents`` row and its latest ``extractions`` row into ``target_kb_id`` with a new document ID. No graph, no files, no commit.

    ``ContributionError(409, "document_not_extracted")`` when the source has no extraction.
    """
    columns = _document_columns(conn)
    row = conn.execute(f"SELECT {', '.join(columns)} FROM documents WHERE id=? AND kb_id=?", (source_document_id, int(source_kb_id))).fetchone()
    if row is None:
        raise ContributionError(404, "document_not_found")
    values = dict(zip(columns, tuple(row)))
    if str(values.get("extraction_status") or "extracted") != "extracted":
        raise ContributionError(409, "document_not_extracted")
    extraction = conn.execute(
        "SELECT provider, model, prompt_version, raw_response FROM extractions WHERE document_id=? AND kb_id=? ORDER BY id DESC LIMIT 1",
        (source_document_id, int(source_kb_id)),
    ).fetchone()
    if extraction is None or not str(extraction["raw_response"] or "").strip():
        raise ContributionError(409, "document_not_extracted")
    target_id = new_id("doc")
    try:
        meta = json.loads(values.get("meta") or "{}")
    except (TypeError, ValueError):
        meta = {}
    if not isinstance(meta, dict):
        meta = {}
    for key in _SOURCE_ONLY_META:
        meta.pop(key, None)
    values.update(_COPY_OVERRIDES)
    values.update({"id": target_id, "kb_id": int(target_kb_id), "hidden": 1 if hidden else 0, "meta": json.dumps(meta, ensure_ascii=False)})
    conn.execute(f"INSERT INTO documents ({', '.join(columns)}) VALUES ({', '.join('?' for _ in columns)})", tuple(values[c] for c in columns))
    cleaned_raw_response = _strip_bridges_from_raw_response(str(extraction["raw_response"]))
    conn.execute(
        "INSERT INTO extractions (kb_id, document_id, provider, model, prompt_version, raw_response, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (int(target_kb_id), target_id, extraction["provider"], extraction["model"], extraction["prompt_version"], cleaned_raw_response, time.time()),
    )
    if str(values.get("detail") or "").strip():
        from ..extract.rendition_templates import PRIMARY_RENDITION_TEMPLATE
        from ..store import document_renditions as renditions_store

        primary = renditions_store.get_rendition(conn, source_document_id, int(source_kb_id), PRIMARY_RENDITION_TEMPLATE)
        if primary is not None:
            now_ts = time.time()
            conn.execute(
                "INSERT INTO document_renditions (document_id, kb_id, template, template_version, detail, detail_html, model_lineage, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, NULL, NULL, ?, ?, ?) "
                "ON CONFLICT(document_id, template) DO UPDATE SET template_version=excluded.template_version, model_lineage=excluded.model_lineage, updated_at=excluded.updated_at",
                (target_id, int(target_kb_id), PRIMARY_RENDITION_TEMPLATE, primary.template_version, json.dumps(primary.model_lineage, ensure_ascii=False, sort_keys=True), now_ts, now_ts),
            )
        else:
            renditions_store.record_primary(conn, target_id, int(target_kb_id), lineage={})
    return target_id


def copy_document_files(conn: sqlite3.Connection, data_dir: Path, *, source_document_id: str, target_document_id: str, kb_id: int) -> int:
    """Give the copy its own files: local images, the text artifact, and the attachments. Return the count of copied files. The caller commits.

    A file that is not there is skipped: the document then shows the remote image URL, as after a failed download.
    The body of the copy (``detail``, ``detail_html``) has the image paths of the source (``images/<source ID>_<n>``, also in the form ``/image?p=images/...``). For each image file that is copied, these paths change to the path of the copy; a path of a file that is not copied stays.
    """
    data_dir = Path(data_dir)
    copied = 0
    renamed: dict[str, str] = {}
    row = conn.execute("SELECT meta FROM documents WHERE id=? AND kb_id=?", (target_document_id, int(kb_id))).fetchone()
    try:
        meta = json.loads(row["meta"] or "{}") if row is not None else {}
    except (TypeError, ValueError):
        meta = {}
    images = meta.get("images") if isinstance(meta, dict) else None
    if isinstance(images, list):
        prefix = f"images/{source_document_id}_"
        for image in images:
            local = image.get("local") if isinstance(image, dict) else None
            if not isinstance(local, str) or not local.startswith(prefix):
                continue
            target_local = f"images/{target_document_id}_{local[len(prefix):]}"
            source_path = data_dir / local
            if source_path.is_file():
                (data_dir / "images").mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source_path, data_dir / target_local)
                image["local"] = target_local
                renamed[local] = target_local
                copied += 1
            else:
                image.pop("local", None)
        conn.execute("UPDATE documents SET meta=? WHERE id=? AND kb_id=?", (json.dumps(meta, ensure_ascii=False), target_document_id, int(kb_id)))
    if renamed:
        _rewrite_image_paths(conn, document_id=target_document_id, kb_id=int(kb_id), renamed=renamed)
    artifacts = data_dir / "raw" / "artifacts"
    for suffix in (".txt.zst", ".txt.gz"):
        source_path = artifacts / f"{source_document_id}{suffix}"
        if source_path.is_file():
            shutil.copyfile(source_path, artifacts / f"{target_document_id}{suffix}")
            copied += 1
    attachments = data_dir / "raw" / "attachments" / source_document_id
    if attachments.is_dir():
        shutil.copytree(attachments, data_dir / "raw" / "attachments" / target_document_id, dirs_exist_ok=True)
        copied += sum(1 for p in attachments.rglob("*") if p.is_file())
    return copied


def _rewrite_image_paths(conn: sqlite3.Connection, *, document_id: str, kb_id: int, renamed: dict[str, str]) -> None:
    """Replace each image path of ``renamed`` (old path → new path) in the body columns of one document. A longer file name that starts with an old path is not changed."""
    body = conn.execute("SELECT detail, detail_html FROM documents WHERE id=? AND kb_id=?", (document_id, kb_id)).fetchone()
    if body is None:
        return
    pattern = re.compile("(?:" + "|".join(re.escape(old) for old in sorted(renamed, key=len, reverse=True)) + r")(?![\w-]|\.\w)")
    for column in ("detail", "detail_html"):
        text = body[column]
        if not isinstance(text, str) or not text:
            continue
        changed = pattern.sub(lambda m: renamed[m.group(0)], text)
        if changed != text:
            conn.execute(f"UPDATE documents SET {column}=? WHERE id=? AND kb_id=?", (changed, document_id, kb_id))


# --- direct contribution (Section 9.1) -------------------------------------------------------------------------------


def find_duplicate(conn: sqlite3.Connection, kb_id: int, *, canonical_url: str | None, content_hash: str | None) -> str | None:
    """The ID of a document of the knowledge base with the same ``canonical_url`` or ``content_hash``, or None."""
    conditions, params = [], []
    if canonical_url:
        conditions.append("canonical_url=?")
        params.append(canonical_url)
    if content_hash:
        conditions.append("content_hash=?")
        params.append(content_hash)
    if not conditions:
        return None
    row = conn.execute(f"SELECT id FROM documents WHERE kb_id=? AND ({' OR '.join(conditions)}) ORDER BY id LIMIT 1", (int(kb_id), *params)).fetchone()
    return None if row is None else str(row[0])


def check_new_source(conn: sqlite3.Connection, kb_id: int, *, canonical_url: str | None, content_hash: str | None) -> None:
    """The duplicate and tombstone checks of a new copy in K (Sections 9.1 and 9.6): ``ContributionError(409, "contribution_duplicate")`` with the document, or ``ContributionError(409, "contribution_tombstoned")``."""
    duplicate = find_duplicate(conn, kb_id, canonical_url=canonical_url, content_hash=content_hash)
    if duplicate is not None:
        hidden = conn.execute("SELECT hidden FROM documents WHERE id=? AND kb_id=?", (duplicate, int(kb_id))).fetchone()
        raise ContributionError(409, "contribution_duplicate", document=duplicate, visible=hidden is not None and not hidden[0])
    # A removed contribution leaves a tombstone: the same source does not come back (Section 9.6).
    by_url = bool(canonical_url)
    if dbm.is_tombstoned(conn, canonical_url=canonical_url if by_url else None, content_hash=None if by_url else content_hash, kb_id=int(kb_id)):
        raise ContributionError(409, "contribution_tombstoned")


def contribute_direct(
    conn: sqlite3.Connection,
    *,
    kb_id: int,
    source_kb_id: int,
    source_document_id: str,
    contributor_account_id: int,
    approved: bool,
    now: float | None = None,
    origin: str = "direct",
    pending: bool = False,
    submission_item_id: int | None = None,
) -> dict[str, Any]:
    """Copy a document of the personal knowledge base ``source_kb_id`` into the shared knowledge base ``kb_id`` as a direct contribution, with its merge job (design Section 9.1 steps 1 and 2). One transaction; the caller commits.

    ``approved``: the contributor is a reviewer of K, so the contribution needs no approval (Section 6.2 rule 2). Else ``approved_at`` stays NULL and the contributor can withdraw (CT7).
    The checks of the capability, the scope, and the state of K are of the caller (``kb_access.decide``).
    ``pending`` (a contribution to a theme by an account that is not a reviewer of K, Section 9.2 rule 5): the copy stays hidden, the state is ``pending``, and no merge job starts until a reviewer approves.
    """
    if pending and approved:
        raise ValueError("a pending contribution is not approved")
    ts = time.time() if now is None else now
    return _add_copy(
        conn, kb_id=kb_id, source_kb_id=source_kb_id, source_document_id=source_document_id, origin=origin, contributor_account_id=contributor_account_id, curator_account_id=None,
        root_kb_id=source_kb_id, root_document_id=source_document_id, approved_by_account_id=contributor_account_id if approved else None, pending=pending, submission_item_id=submission_item_id, ts=ts,
    )


def _add_copy(
    conn: sqlite3.Connection,
    *,
    kb_id: int,
    source_kb_id: int,
    source_document_id: str,
    origin: str,
    contributor_account_id: int | None,
    curator_account_id: int | None,
    root_kb_id: int | None,
    root_document_id: str | None,
    approved_by_account_id: int | None,
    pending: bool,
    submission_item_id: int | None,
    ts: float,
) -> dict[str, Any]:
    """The common part of a direct contribution, a contribution to a theme, and a curation: the duplicate and tombstone checks, the hidden copy, the contribution, and its merge job (not for a pending one)."""
    source = conn.execute("SELECT canonical_url, content_hash FROM documents WHERE id=? AND kb_id=?", (source_document_id, int(source_kb_id))).fetchone()
    if source is None:
        raise ContributionError(404, "document_not_found")
    source_wv = worldview.document_worldview(conn, int(source_kb_id), source_document_id)
    _check_firewall(conn, source_worldview=source_wv, target_kb_id=int(kb_id), operation="curate" if origin == "curation" else "contribute")
    check_new_source(conn, kb_id, canonical_url=source["canonical_url"], content_hash=source["content_hash"])
    # The copy is hidden until the merge job completes: a document without a graph is not a visible contribution.
    target_id = copy_document(conn, source_document_id=source_document_id, source_kb_id=source_kb_id, target_kb_id=kb_id, hidden=True)
    public_id = kb_collab.add_contribution(
        conn,
        kb_id=kb_id,
        document_id=target_id,
        origin=origin,
        state="pending" if pending else "merging",
        contributor_account_id=contributor_account_id,
        curator_account_id=curator_account_id,
        source_kb_id=source_kb_id,
        source_document_id=source_document_id,
        root_kb_id=root_kb_id,
        root_document_id=root_document_id,
        approved_at=ts if approved_by_account_id is not None else None,
        approved_by_account_id=approved_by_account_id,
        submission_item_id=submission_item_id,
        now=ts,
    )
    if not pending:
        add_merge_job(conn, kb_id=kb_id, contribution=public_id, now=ts)
    contribution = kb_collab.get_contribution(conn, public_id)
    assert contribution is not None
    return contribution


def add_merge_job(conn: sqlite3.Connection, *, kb_id: int, contribution: int, revision: int | None = None, now: float | None = None) -> int:
    """Add one ``contribution_merge`` job. ``revision``: the row of ``kb_contribution_revisions`` that the job applies."""
    ts = time.time() if now is None else now
    payload = {"contribution": int(contribution)}
    if revision is not None:
        payload["revision"] = int(revision)
    cur = conn.execute(
        "INSERT INTO jobs (kb_id, payload, source_type, status, created_at, updated_at) VALUES (?, ?, ?, 'pending', ?, ?)",
        (int(kb_id), json.dumps(payload), MERGE_JOB, ts, ts),
    )
    return int(cur.lastrowid)


def claim_job(conn: sqlite3.Connection, job_id: int) -> bool:
    """Take one pending job for this process. False when another process has it. Commits."""
    taken = conn.execute("UPDATE jobs SET status='running', updated_at=? WHERE id=? AND status='pending'", (time.time(), int(job_id))).rowcount == 1
    conn.commit()
    return taken


def has_pending_merge_jobs(conn: sqlite3.Connection) -> bool:
    row = conn.execute("SELECT 1 FROM jobs WHERE source_type=? AND (status='pending' OR (status='running' AND updated_at < ?)) LIMIT 1", (MERGE_JOB, time.time() - STALE_JOB_SECONDS)).fetchone()
    return row is not None


def pending_merge_jobs(conn: sqlite3.Connection, *, kb_id: int | None = None) -> list[dict[str, Any]]:
    """The merge jobs that did not run to the end, oldest first. A job that is ``running`` for too long becomes ``pending`` again."""
    conn.execute("UPDATE jobs SET status='pending' WHERE source_type=? AND status='running' AND updated_at < ?", (MERGE_JOB, time.time() - STALE_JOB_SECONDS))
    conn.commit()
    sql = "SELECT id, kb_id, payload FROM jobs WHERE source_type=? AND status='pending'"
    params: list[Any] = [MERGE_JOB]
    if kb_id is not None:
        sql += " AND kb_id=?"
        params.append(int(kb_id))
    jobs = []
    for row in conn.execute(sql + " ORDER BY id", params).fetchall():
        try:
            payload = json.loads(row["payload"] or "{}")
        except ValueError:
            payload = {}
        jobs.append({"id": int(row["id"]), "kb_id": int(row["kb_id"]), "contribution": payload.get("contribution"), "revision": payload.get("revision")})
    return jobs


# --- merge job (Section 9.1 step 3) ----------------------------------------------------------------------------------


def _parse_extraction_with_raw(raw_response: str) -> tuple[ExtractionResult, list[dict[str, Any]], list[dict[str, Any]]]:
    try:
        data = json.loads(raw_response)
    except ValueError as exc:
        raise ContributionError(409, "extraction_unreadable") from exc
    if not isinstance(data, dict):
        raise ContributionError(409, "extraction_unreadable")
    data = strip_cross_layer_bridges(data)
    try:
        parsed = ExtractionResult.model_validate({k: data[k] for k in ("summary", "key_claims", "entities", "relations") if k in data})
    except Exception as exc:  # noqa: BLE001 - a validation error of the stored JSON
        raise ContributionError(409, "extraction_unreadable") from exc
    raw_entities = [e if isinstance(e, dict) else {} for e in (data.get("entities") or [])] if isinstance(data.get("entities"), list) else []
    raw_relations = [r if isinstance(r, dict) else {} for r in (data.get("relations") or [])] if isinstance(data.get("relations"), list) else []
    return parsed, raw_entities, raw_relations


def _parse_extraction(raw_response: str) -> ExtractionResult:
    parsed, _, _ = _parse_extraction_with_raw(raw_response)
    return parsed


def build_graph_from_extraction(conn: sqlite3.Connection, provider: Any, settings: Any, *, kb_id: int, document_id: str, heartbeat: Callable[[], None] | None = None, decisions: list[Any] | None = None) -> tuple[int, int]:
    """Build the graph of ``kb_id`` for one copied document from its stored extraction. No LLM call (CT24).

    ``provider`` is the provider of the server: only its embedding function is used, and only when its embedding model is the fixed model of the knowledge base (else ``ContributionError(409, "embedding_model_unavailable")``). Entities merge by the rules that need no judge (name, alias, and the automatic threshold); relations come from the extraction only.
    Return the counts of touched entities and of new relations. Each entity and each relation is its own commit (``upsert_entity``, ``upsert_relation``), so the function is not one transaction.
    The log of the entity decisions goes into ``documents.meta`` also when the function fails part-way, so that the rollback of the copy can undo the merges that were made. ``decisions``: the caller gets each decision in this list (also on a failure). ``heartbeat`` is called after each entity and each relation.
    """
    extraction = conn.execute("SELECT id, raw_response FROM extractions WHERE document_id=? AND kb_id=? ORDER BY id DESC LIMIT 1", (document_id, int(kb_id))).fetchone()
    if extraction is None:
        raise ContributionError(409, "document_not_extracted")
    ext_id = int(extraction["id"]) if extraction["id"] is not None else None
    result, raw_entities, raw_relations = _parse_extraction_with_raw(str(extraction["raw_response"] or ""))
    doc = dbm.get_document(conn, document_id, kb_id=kb_id)
    if doc is None:
        raise ContributionError(404, "document_not_found")
    doc_row = dbm.get_document_row(conn, document_id, kb_id=kb_id)
    if doc_row is not None and "extraction_status" in doc_row.keys() and str(doc_row["extraction_status"] or "extracted") != "extracted":
        raise ContributionError(409, "document_not_extracted")

    # The same rule as the ingest pipeline: a provider without the function embeds.
    has_embed = bool(provider.has_embed_capability()) if hasattr(provider, "has_embed_capability") else True
    pin = resolve_embed_identity(provider, settings)
    fixed = read_embed_pin(conn, kb_id)
    active_sid, target_sid = read_kb_embedding_spaces(conn, kb_id)
    active_eos = is_kb_active_space_eos(conn, kb_id)
    target_matches_pin = bool(target_sid and pin.model and f":{pin.model}:" in target_sid)
    if has_embed and fixed is not None and fixed.model and fixed.model != pin.model and not active_eos and not target_matches_pin:
        raise ContributionError(409, "embedding_model_unavailable", model=fixed.model)
    eff_model = pin.model
    eff_provider = pin.provider
    if fixed is not None and fixed.model and fixed.model != pin.model and target_matches_pin and not active_eos:
        eff_model = fixed.model
        eff_provider = fixed.provider or pin.provider
    vstore = make_vector_store(conn, "brute", kb_id=kb_id)

    name_to_id: dict[str, str] = {}
    name_to_entities: dict[str, list[Entity]] = {}
    decisions = [] if decisions is None else decisions
    # Authority identifiers of the entities of a copy from another server (federation design Section 10.4 rule 2, KD7). In fictional KBs, authority IDs record non-identical ``based_on`` references and never merge via ``same_as`` (Invariant W3).
    raw_extraction = str(extraction["raw_response"] or "")
    same_as = _stored_authority_ids(raw_extraction)
    based_on_map = _stored_based_on_ids(raw_extraction)
    kb_wv = worldview.effective_worldview(conn, int(kb_id))
    tbox = get_tbox()
    has_propositions = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='propositions' LIMIT 1").fetchone() is not None
    try:
        for idx, extracted in enumerate(result.entities):
            raw_ent = raw_entities[idx] if idx < len(raw_entities) else {}
            raw_obs_meta = raw_ent.get("observation_metadata")
            obs_meta: list[Any] = raw_obs_meta if isinstance(raw_obs_meta, list) else []
            raw_ent_ev = raw_ent.get("evidence")
            ent_evidence: list[dict[str, Any]] = [sp for sp in raw_ent_ev if isinstance(sp, dict)] if isinstance(raw_ent_ev, list) else []
            clean_obs: list[str] = []
            seen_obs: set[str] = set()
            for o in extracted.observations:
                if isinstance(o, str) and o.strip() and o.strip() not in seen_obs:
                    seen_obs.add(o.strip())
                    clean_obs.append(o.strip())
            for om in obs_meta:
                if isinstance(om, dict) and isinstance(om.get("text"), str) and om["text"].strip() and om["text"].strip() not in seen_obs:
                    seen_obs.add(om["text"].strip())
                    clean_obs.append(om["text"].strip())

            etype, provisional = classify_entity_type(extracted.type)
            if kb_wv == "real":
                authority = same_as.get(extracted.name, [])
                based_on = based_on_map.get(extracted.name, [])
                # An entity of K with the same authority identifier, the same type, and a name or an alias that agrees is matched first: its name goes to the resolver, which then merges by the name; the name of the extraction becomes an alias. Without such an entity the keys decide, as for each other entity (federation design Section 10.4, KS4: an identifier of another server alone makes no merge).
                matched_name = _entity_with_authority_id(conn, kb_id, authority, etype=etype, names=[extracted.name, *extracted.aliases]) if authority else None
            else:
                authority = []
                based_on = authority_ids([*same_as.get(extracted.name, []), *based_on_map.get(extracted.name, [])])
                matched_name = None
            embed_fn = None
            if has_embed and not active_eos:
                def _embed(extracted=extracted, _model=eff_model, _obs=clean_obs):
                    from ..extract.frame import format_entity_frame

                    return _call_provider_embed(provider, format_entity_frame(extracted.model_copy(update={"observations": _obs})), title=extracted.name, model=_model if _model and _model != pin.model else None)

                embed_fn = _embed
            try:
                resolved = resolve_or_create(
                    conn, vstore,
                    name=matched_name or extracted.name, etype=etype, aliases=extracted.aliases if matched_name is None else [*extracted.aliases, extracted.name], observations=clean_obs,
                    document_id=document_id, embed_fn=embed_fn, judge_fn=None, provisional=provisional, shadow=None,
                    kb_id=kb_id, embed_model=eff_model, embed_provider=eff_provider, provider=provider if has_embed else None,
                    worldview=kb_wv,
                )
            except EmbeddingModelMismatch as exc:
                raise ContributionError(409, "embedding_model_unavailable") from exc
            name_to_id[extracted.name] = resolved.entity.id
            ent_bucket = name_to_entities.setdefault(extracted.name, [])
            if all(existing_e.id != resolved.entity.id for existing_e in ent_bucket):
                ent_bucket.append(resolved.entity)
            # The identifiers go to the entity only when it matched by them or is new: a match by the name alone does not prove that the entity of K is the thing of the identifier.
            if kb_wv == "real" and authority and (matched_name is not None or bool(getattr(resolved, "created", False))):
                _add_authority_ids(conn, kb_id, resolved.entity.id, authority, prop_key=_ENTITY_SAME_AS)
            if based_on:
                _add_authority_ids(conn, kb_id, resolved.entity.id, based_on, prop_key=_ENTITY_BASED_ON)
            if has_propositions:
                obs_entries: list[tuple[str, str | None, str | None, list[dict[str, Any]]]] = []
                meta_obs_texts: set[str] = set()
                for om in obs_meta:
                    if not isinstance(om, dict):
                        continue
                    om_text = str(om.get("text") or "").strip()
                    if not om_text:
                        continue
                    meta_obs_texts.add(om_text)
                    try:
                        om_vf, om_vt = validate_temporal_interval(om.get("valid_from"), om.get("valid_to"))
                    except TemporalValidationError:
                        om_vf, om_vt = None, None
                    raw_om_ev = om.get("evidence")
                    om_ev = [sp for sp in raw_om_ev if isinstance(sp, dict)] if isinstance(raw_om_ev, list) and raw_om_ev else ent_evidence
                    obs_entries.append((om_text, om_vf, om_vt, om_ev))
                for obs_text in clean_obs:
                    if obs_text not in meta_obs_texts:
                        obs_entries.append((obs_text, None, None, ent_evidence))
                obs_prov = bool(provisional or resolved.entity.provisional or (extracted.proposed_type and str(extracted.proposed_type).strip()))
                for obs_text, om_vf, om_vt, obs_spans in obs_entries:
                    obs_prop = dbm.upsert_proposition(conn, kb_id=int(kb_id), subject_entity_id=resolved.entity.id, predicate="observation", object_entity_id=None, literal_text=obs_text, origin="asserted", provisional=obs_prov, confidence=1.0, valid_from=om_vf, valid_to=om_vt, commit=False)
                    if obs_spans:
                        for sp in obs_spans:
                            dbm.add_proposition_evidence(conn, proposition_id=str(obs_prop["id"]), kb_id=int(kb_id), document_id=document_id, extraction_id=ext_id, quote=sp.get("quote"), span_start=sp.get("span_start", sp.get("start")), span_end=sp.get("span_end", sp.get("end")), commit=False)
                    else:
                        dbm.add_proposition_evidence(conn, proposition_id=str(obs_prop["id"]), kb_id=int(kb_id), document_id=document_id, extraction_id=ext_id, commit=False)
            if getattr(resolved, "decision", None) is not None:
                if matched_name is not None and matched_name != extracted.name:
                    # The resolver got the name of the entity of K: the log keeps the name of the extracted entity, so that a rollback finds what this copy gave (``extract.decision.Provenance``).
                    resolved.decision.rollback_payload = {**(resolved.decision.rollback_payload or {}), EXTRACTED_NAME_KEY: extracted.name}
                decisions.append(resolved.decision)
            if heartbeat is not None:
                heartbeat()
    finally:
        # The log lets a later purge of this copy undo its merges (``rollback_document_graph_contributions``). It is written also on a failure: the merges that were made are committed. An old log (of a try before) is replaced, also by an empty one.
        if decisions or (doc.meta or {}).get("resolution_log"):
            from ..extract.decision import attach_resolution_meta

            attach_resolution_meta(doc, decisions)
            dbm.update_document_meta(conn, document_id, doc.meta, kb_id=kb_id)
            conn.commit()

    def _pick_endpoint(raw_name: str, allowed_types: frozenset[str] | None) -> Entity | None:
        cands = list(name_to_entities.get(raw_name, []))
        if not cands and raw_name in name_to_id:
            found = dbm.get_entity(conn, name_to_id[raw_name], kb_id=kb_id)
            if found is not None:
                cands = [found]
        if not cands:
            return None
        if len(cands) > 1 and allowed_types is not None:
            typed = [c for c in cands if (c_canon := tbox.canonical_class_name(c.type)) is not None and any(tbox.is_subclass_of(c_canon, allowed) for allowed in allowed_types)]
            if typed:
                return typed[0]
        return cands[0]

    relations = 0
    for idx, extracted in enumerate(result.relations):
        raw_rel = raw_relations[idx] if idx < len(raw_relations) else {}
        rtype, r_cls_prov = classify_relation_type(extracted.type)
        rdef = tbox.get_relation(rtype)
        source = _pick_endpoint(extracted.source, rdef.domain_types if rdef is not None else None)
        target = _pick_endpoint(extracted.target, rdef.range_types if rdef is not None else None)
        if source is None or target is None or source.id == target.id:
            continue
        rel_prov = bool(r_cls_prov or (extracted.proposed_type and str(extracted.proposed_type).strip()))
        raw_vf = raw_rel.get("valid_from") if raw_rel.get("valid_from") is not None else raw_rel.get("valid_at")
        raw_vt = raw_rel.get("valid_to") if raw_rel.get("valid_to") is not None else raw_rel.get("invalid_at")
        raw_fact = raw_rel.get("fact")
        lit_fact = raw_fact.strip() if isinstance(raw_fact, str) and raw_fact.strip() else None
        raw_conf = raw_rel.get("confidence")
        conf = max(0.0, min(1.0, float(raw_conf))) if isinstance(raw_conf, (int, float)) and not isinstance(raw_conf, bool) else 1.0
        try:
            ev = tbox_inference.validate_edge_for_commit(
                conn,
                kb_id=int(kb_id),
                source_id=source.id,
                target_id=target.id,
                rel_type=rtype,
                source_type=source.type,
                target_type=target.type,
                provisional=rel_prov,
                valid_from=raw_vf,
                valid_to=raw_vt,
                check_cycle=True,
            )
        except (TemporalValidationError, tbox_inference.TBoxValidationError):
            continue
        props: dict[str, Any] = {}
        if lit_fact:
            props["fact"] = lit_fact
        if ev.valid_from is not None:
            props["valid_from"] = ev.valid_from
        if ev.valid_to is not None:
            props["valid_to"] = ev.valid_to
        if isinstance(raw_rel.get("valid_at"), str) and raw_rel["valid_at"].strip():
            props["valid_at"] = raw_rel["valid_at"].strip()
        if isinstance(raw_rel.get("invalid_at"), str) and raw_rel["invalid_at"].strip():
            props["invalid_at"] = raw_rel["invalid_at"].strip()
        if extracted.proposed_type and str(extracted.proposed_type).strip():
            props["proposed_type"] = str(extracted.proposed_type).strip()
        raw_ev = raw_rel.get("evidence")
        evidence_dicts = [
            {
                "document_id": document_id,
                "extraction_id": ext_id,
                "quote": sp.get("quote"),
                "span_start": sp.get("span_start", sp.get("start")),
                "span_end": sp.get("span_end", sp.get("end")),
            }
            for sp in (raw_ev if isinstance(raw_ev, list) else [])
            if isinstance(sp, dict)
        ]
        # A relation that is there gets this document as one more source and does not count.
        if dbm.upsert_relation(
            conn,
            Relation(type=ev.canonical_type, source_id=source.id, target_id=target.id, props=props, sources=[document_id], confidence=conf, provisional=ev.provisional),
            kb_id=int(kb_id),
            origin="asserted",
            valid_from=ev.valid_from,
            valid_to=ev.valid_to,
            literal_text=lit_fact,
            extraction_id=ext_id,
            evidence=evidence_dicts or None,
            commit=False,
        ):
            relations += 1
        tbox_inference.materialize_symmetry_for_edge(
            conn,
            kb_id=int(kb_id),
            source_id=source.id,
            target_id=target.id,
            rel_type=ev.canonical_type,
            confidence=conf,
            provisional=ev.provisional,
            valid_from=ev.valid_from,
            valid_to=ev.valid_to,
            sources=[document_id],
            commit=False,
        )
        if heartbeat is not None:
            heartbeat()
    if has_propositions and (result.relations or result.entities):
        tbox_inference.detect_and_tag_contradictions(conn, kb_id=int(kb_id), dry_run=False, commit=False)
    conn.commit()
    # Detect of the alias correction on the entities of this copy (ALIAS_CORRECTION_DESIGN.md Section 7). A failure only writes a warning.
    from ..ingest.pipeline import detect_alias_corrections_after_ingest

    detect_alias_corrections_after_ingest(conn, kb_id=kb_id, document_id=document_id, decisions=decisions)
    return len(name_to_id), relations


def _finish_job(conn: sqlite3.Connection, job_id: int | None, *, error: str = "") -> None:
    if job_id is not None:
        conn.execute("UPDATE jobs SET status=?, error=?, updated_at=? WHERE id=?", ("error" if error else "done", error or None, time.time(), int(job_id)))


def run_merge_job(conn: sqlite3.Connection, provider: Any, settings: Any, *, contribution: int, job_id: int | None = None, revision: int | None = None) -> MergeResult:
    """Run the merge job of one contribution: give the copy its files (the files of ``copy_origin``), build its graph, and make it visible. Commits.

    With ``job_id`` the job is taken first (``claim_job``); when another process has it, the result has the error ``job_taken`` and nothing changes.

    With ``revision`` the job applies a revision (Section 9.5 rule 3): the graph of the new copy is built, the contribution points to it, and the old copy is purged. The state stays (a hidden contribution stays hidden).
    A failure sets the state ``failed`` (a first merge) or keeps the old copy (a revision) and records the code; ``retry_merge`` tries again.
    """
    if job_id is not None and not claim_job(conn, job_id):
        current = kb_collab.get_contribution(conn, contribution)
        return MergeResult(str(current["state"]) if current is not None else "removed", "job_taken")
    data_dir = Path(settings.data_dir)
    row = kb_collab.get_contribution(conn, contribution)
    if row is None:
        # The contribution was withdrawn. The withdrawal purges the copies; a revision copy that is still there (its row did not go with the contribution) is purged here.
        waiting = kb_collab.get_revision(conn, int(revision)) if revision is not None else None
        if waiting is not None and waiting["state"] == "merging":
            kb_collab.complete_revision(conn, int(revision), state="failed")
        _finish_job(conn, job_id, error="contribution_not_found")
        conn.commit()
        if waiting is not None and waiting["state"] == "merging":
            _drop_copy(conn, data_dir, document_id=str(waiting["document_id"]), decisions=[], reason="contribution_revision_dropped")
        return MergeResult("removed", "contribution_not_found")
    kb_id = int(row["kb_id"])
    if revision is not None:
        return _run_revision(conn, provider, settings, row=row, revision_id=int(revision), job_id=job_id, data_dir=data_dir)
    if row["state"] not in ("merging", "failed"):
        # The job is not for this state (for example the contribution was withdrawn or is pending): nothing to do.
        _finish_job(conn, job_id)
        conn.commit()
        return MergeResult(str(row["state"]))
    document_id, from_state = str(row["document_id"]), str(row["state"])
    decisions: list[Any] = []
    code = ""
    entities = relations = 0
    try:
        # A retry starts from a clean graph: the first try can have left some entities of this copy.
        dbm.rollback_document_graph_contributions(conn, [document_id], prune_orphans=True, kb_id=kb_id)
        origin = copy_origin(row)
        if origin is not None:
            copy_document_files(conn, data_dir, source_document_id=origin, target_document_id=document_id, kb_id=kb_id)
        entities, relations = build_graph_from_extraction(conn, provider, settings, kb_id=kb_id, document_id=document_id, heartbeat=_heartbeat(conn, job_id), decisions=decisions)
    except ContributionError as exc:
        conn.rollback()
        code = exc.code
    except Exception as exc:  # noqa: BLE001 - the job records each failure; the server continues
        conn.rollback()
        log.warning("merge job of contribution %s failed: %s", contribution, type(exc).__name__)
        code = "merge_failed"
    # The graph steps commit for each row, so the contribution can change while the job runs (a withdrawal, a removal). The state changes only when the contribution is still the one that the job started with.
    if not kb_collab.finish_merge(conn, contribution, from_state=from_state, document_id=document_id, state="failed" if code else "visible", decision_reason=code or None):
        _finish_job(conn, job_id, error="contribution_changed")
        conn.commit()
        _drop_copy(conn, data_dir, document_id=document_id, decisions=decisions, reason="contribution_merge_dropped")
        current = kb_collab.get_contribution(conn, contribution)
        return MergeResult(str(current["state"]) if current is not None else "removed", "contribution_changed")
    if code:
        _finish_job(conn, job_id, error=code)
        conn.commit()
        return MergeResult("failed", code)
    current = kb_collab.get_contribution(conn, contribution)
    if current is not None and current["origin_removed_at"] is not None and current["origin_decided_at"] is None:
        # The origin removed the document while the job ran (federation design Section 10.3): the copy stays hidden and waits in the review queue.
        kb_collab.update_contribution(conn, contribution, state="hidden")
        _finish_job(conn, job_id)
        conn.commit()
        return MergeResult("hidden", entities=entities, relations=relations)
    conn.execute("UPDATE documents SET hidden=0 WHERE id=? AND kb_id=?", (document_id, kb_id))
    _finish_job(conn, job_id)
    conn.commit()
    return MergeResult("visible", entities=entities, relations=relations)


def copy_origin(row: dict[str, Any]) -> str | None:
    """The document that the current copy of a contribution was copied from, for its files. None for a copy of a document of another server (it has no files on this server).

    A revision copies the root (``start_revisions``, ``_run_revision``) and sets ``revised_at``; the first copy is a copy of the source document. For a curation from a shared knowledge base the two are different documents.
    """
    origin = row["root_document_id"] if row["revised_at"] is not None else row["source_document_id"]
    return None if origin is None else str(origin)


def _heartbeat(conn: sqlite3.Connection, job_id: int | None) -> Callable[[], None] | None:
    """The progress signal of a running job: each call sets ``jobs.updated_at`` and commits. Thus only a job with no progress for ``STALE_JOB_SECONDS`` is taken again."""
    if job_id is None:
        return None

    def _beat() -> None:
        conn.execute("UPDATE jobs SET updated_at=? WHERE id=? AND status='running'", (time.time(), int(job_id)))
        conn.commit()

    return _beat


def _drop_copy(conn: sqlite3.Connection, data_dir: Path, *, document_id: str, decisions: list[Any], reason: str) -> None:
    """Remove a copy that a job made or built while its contribution went away: undo the merges of ``decisions`` (the document row and its log can be gone), then delete the graph sources, the rows, and the files of the copy. Commits.

    The copy is in the knowledge base of its document row; when the row is gone, the entities that have the document as a source tell the knowledge base. A copy that a contribution points to is not touched.
    """
    from ..extract.decision import rollback_resolution

    provenance: dict[int, Provenance] = {}
    for decision in reversed(decisions):
        owner = conn.execute("SELECT kb_id FROM entities WHERE id=?", (decision.target_entity_id,)).fetchone() if decision.target_entity_id else None
        if owner is not None:
            rollback_resolution(conn, decision, document_id=document_id, provenance=provenance.setdefault(int(owner[0]), Provenance(conn, int(owner[0]))))
    owners = {int(r[0]) for r in conn.execute("SELECT kb_id FROM documents WHERE id=?", (document_id,))}
    owners.update(int(r[0]) for r in conn.execute("SELECT DISTINCT kb_id FROM entities WHERE sources LIKE ?", (f'%"{document_id}"%',)))
    for kb_id in sorted(owners):
        if kb_collab.get_contribution_for_document(conn, kb_id, document_id) is not None:
            log.warning("copy %s is not dropped: a contribution has it", document_id)
            continue
        _purge_copy(conn, data_dir, kb_id=kb_id, document_id=document_id, tombstone=False, reason=reason)


def retry_merge(conn: sqlite3.Connection, *, contribution: int) -> int:
    """Add a new merge job for a failed contribution (Section 9.1 step 3). ``ContributionError(409, "contribution_not_failed")`` for each other state. The caller commits."""
    row = kb_collab.get_contribution(conn, contribution)
    if row is None:
        raise ContributionError(404, "contribution_not_found")
    if row["state"] != "failed":
        raise ContributionError(409, "contribution_not_failed")
    kb_collab.update_contribution(conn, contribution, state="merging", decision_reason="")
    return add_merge_job(conn, kb_id=int(row["kb_id"]), contribution=contribution)


def run_pending_merge_jobs(conn: sqlite3.Connection, provider_for_kb: Any, settings_for_kb: Any, *, kb_id: int | None = None) -> list[MergeResult]:
    """Run each merge job that is still ``pending`` (a job whose process stopped, or a job that waits). ``provider_for_kb(kb_id)`` gives the provider of the server and ``settings_for_kb(kb_id)`` the settings of that knowledge base."""
    results = []
    for job in pending_merge_jobs(conn, kb_id=kb_id):
        if job["contribution"] is None:
            _finish_job(conn, job["id"], error="job_payload_invalid")
            conn.commit()
            continue
        results.append(run_merge_job(conn, provider_for_kb(job["kb_id"]), settings_for_kb(job["kb_id"]), contribution=int(job["contribution"]), job_id=job["id"], revision=job["revision"]))
    return results


# --- review actions, withdrawal (Sections 9.4, 9.6) ------------------------------------------------------------------


def _purge_copy(conn: sqlite3.Connection, data_dir: Path, *, kb_id: int, document_id: str, tombstone: bool, reason: str) -> None:
    """Delete one copy from K: its graph sources, its embeddings, its rows, and its files. Commits."""
    dbm.rollback_document_graph_contributions(conn, [document_id], prune_orphans=True, kb_id=kb_id)
    # The step before cleaned the graph of this copy, so the purge runs no graph heal; and a review action runs no ``VACUUM`` of the database.
    dbm.purge_document_cascade(conn, data_dir=Path(data_dir), target_ids=[document_id], reason=reason, tombstone=tombstone, kb_id=kb_id, heal=False, vacuum=False)


def _contribution_in(conn: sqlite3.Connection, kb_id: int, contribution: int) -> dict[str, Any]:
    row = kb_collab.get_contribution(conn, contribution)
    if row is None or int(row["kb_id"]) != int(kb_id):
        raise ContributionError(404, "contribution_not_found")
    return row


def _waiting_revision_copies(conn: sqlite3.Connection, contribution: int, *, keep: int | None = None) -> list[str]:
    """Close each revision of the contribution that still waits for its merge job (state ``merging``), but not the revision ``keep``, and return the copies of the closed revisions. The caller commits and then purges the copies. The job of a closed revision does nothing."""
    copies = []
    for revision in kb_collab.list_revisions(conn, contribution):
        if revision["state"] != "merging" or (keep is not None and int(revision["id"]) == int(keep)):
            continue
        kb_collab.complete_revision(conn, int(revision["id"]), state="failed")
        copies.append(str(revision["document_id"]))
    return copies


def withdraw(conn: sqlite3.Connection, data_dir: Path, *, kb_id: int, contribution: int, account_id: int) -> dict[str, Any]:
    """The contributor withdraws its contribution while it is not approved (CT7). The copy, the copies of its revisions that wait, and the row are deleted. Commits.

    After the approval: ``ContributionError(409, "contribution_approved")``. A contribution of another account: 404.
    An automatic contribution (origin ``auto``): the source document gets the flag "never contribute", because the row that keeps the document out of the next run of the rule is deleted (design Section 9.9 rules 2 and 6). The account can clear the flag. The result tells it: ``{"contribution_blocked": bool}``.
    """
    row = _contribution_in(conn, kb_id, contribution)
    if row["contributor_account_id"] != account_id:
        raise ContributionError(404, "contribution_not_found")
    if row["approved_at"] is not None:
        raise ContributionError(409, "contribution_approved")
    if row["state"] in ("removed", "rejected"):
        raise ContributionError(409, "contribution_closed")
    copies = _waiting_revision_copies(conn, contribution)
    # The row goes first: the purge then finds no contribution of this document and leaves no state behind.
    kb_collab.delete_contribution(conn, contribution)
    blocked = row["origin"] == "auto" and bool(row["source_document_id"])
    if blocked:
        kb_collab.set_contribution_block(conn, account_id=account_id, document_id=str(row["source_document_id"]), blocked=True)
    conn.commit()
    if row["document_id"]:
        copies.append(str(row["document_id"]))
    for copy_id in copies:
        _purge_copy(conn, data_dir, kb_id=kb_id, document_id=copy_id, tombstone=False, reason="contribution_withdrawn")
    return {"contribution_blocked": blocked}


def approve(conn: sqlite3.Connection, *, kb_id: int, contribution: int, account_id: int, is_admin: bool, now: float | None = None) -> dict[str, Any]:
    """Accept the donation (Section 9.6). An approval is final. A pending contribution gets its merge job. The caller commits."""
    row = _contribution_in(conn, kb_id, contribution)
    if row["state"] in ("removed", "rejected"):
        raise ContributionError(409, "contribution_closed")
    if row["approved_at"] is not None:
        raise ContributionError(409, "contribution_approved")
    if row["contributor_account_id"] is not None and int(row["contributor_account_id"]) == int(account_id) and not is_admin:
        # A reviewer does not approve its own contribution: with the reputation ``low`` the contribution of a collaborator or a moderator waits for the approval of another reviewer (design Section 8.6).
        raise ContributionError(403, "own_contribution")
    ts = time.time() if now is None else now
    changes: dict[str, Any] = {"approved_at": ts, "approved_by_account_id": account_id, "decided_at": ts}
    if row["state"] == "pending":
        changes["state"] = "merging"
        add_merge_job(conn, kb_id=kb_id, contribution=contribution, now=ts)
    kb_collab.update_contribution(conn, contribution, now=ts, **changes)
    kb_collab.log_moderation(conn, kb_id=kb_id, actor_account_id=account_id, action="contribution_approve", target=str(contribution), now=ts)
    return kb_collab.get_contribution(conn, contribution) or row


def reject(conn: sqlite3.Connection, data_dir: Path, *, kb_id: int, contribution: int, account_id: int, reason: str) -> None:
    """Reject a pending contribution with a reason code: the copy is deleted, the state is ``rejected`` (Section 9.6). Commits."""
    if reason not in REASON_CODES:
        raise ContributionError(400, "reason_invalid")
    row = _contribution_in(conn, kb_id, contribution)
    if row["state"] != "pending":
        raise ContributionError(409, "contribution_not_pending")
    ts = time.time()
    document_id = row["document_id"]
    kb_collab.update_contribution(conn, contribution, now=ts, state="rejected", decision_reason=reason, decided_at=ts, document_id=None)
    kb_collab.log_moderation(conn, kb_id=kb_id, actor_account_id=account_id, action="contribution_reject", target=str(contribution), reason=reason, now=ts)
    conn.commit()
    if document_id:
        _purge_copy(conn, data_dir, kb_id=kb_id, document_id=str(document_id), tombstone=False, reason="contribution_rejected")


def set_hidden(conn: sqlite3.Connection, *, kb_id: int, contribution: int, account_id: int, hidden: bool) -> dict[str, Any]:
    """Hide or unhide a contribution (Section 9.6): ``documents.hidden`` and the state ``hidden`` or ``visible``. Reversible. The caller commits."""
    row = _contribution_in(conn, kb_id, contribution)
    expected = "visible" if hidden else "hidden"
    if row["state"] != expected:
        raise ContributionError(409, "contribution_not_visible" if hidden else "contribution_not_hidden")
    conn.execute("UPDATE documents SET hidden=? WHERE id=? AND kb_id=?", (1 if hidden else 0, row["document_id"], int(kb_id)))
    if row["document_id"]:
        document_merge.handle_member_hidden_change(conn, str(row["document_id"]), hidden, kb_id=int(kb_id))
    changes: dict[str, Any] = {"state": "hidden" if hidden else "visible"}
    if not hidden and row["origin_removed_at"] is not None and row["origin_decided_at"] is None:
        # The decision "show again" for a copy whose origin removed the document (federation design Section 10.3): the copy leaves the review queue.
        changes["origin_decided_at"] = time.time()
    kb_collab.update_contribution(conn, contribution, **changes)
    kb_collab.log_moderation(conn, kb_id=kb_id, actor_account_id=account_id, action="contribution_hide" if hidden else "contribution_unhide", target=str(contribution))
    return kb_collab.get_contribution(conn, contribution) or row


def set_updates_frozen(conn: sqlite3.Connection, *, kb_id: int, contribution: int, account_id: int, frozen: bool) -> dict[str, Any]:
    """Stop or restart the updates of a contribution (Sections 9.5 rule 6 and 9.6). The caller commits."""
    row = _contribution_in(conn, kb_id, contribution)
    if row["state"] in ("removed", "rejected"):
        raise ContributionError(409, "contribution_closed")
    kb_collab.update_contribution(conn, contribution, updates_frozen=1 if frozen else 0)
    kb_collab.log_moderation(conn, kb_id=kb_id, actor_account_id=account_id, action="contribution_stop_updates" if frozen else "contribution_restart_updates", target=str(contribution))
    return kb_collab.get_contribution(conn, contribution) or row


def remove(conn: sqlite3.Connection, data_dir: Path, *, kb_id: int, contribution: int, account_id: int, reason: str) -> None:
    """Remove a contribution with a reason code (Section 9.6): the document is purged in K, a tombstone keeps the same source out, and the state is ``removed``. Commits."""
    if reason not in REASON_CODES:
        raise ContributionError(400, "reason_invalid")
    row = _contribution_in(conn, kb_id, contribution)
    if row["state"] in ("removed", "rejected"):
        raise ContributionError(409, "contribution_closed")
    ts = time.time()
    document_id = row["document_id"]
    copies = _waiting_revision_copies(conn, contribution)
    kb_collab.update_contribution(conn, contribution, now=ts, state="removed", decision_reason=reason, decided_at=ts, document_id=None)
    kb_collab.log_moderation(conn, kb_id=kb_id, actor_account_id=account_id, action="contribution_remove", target=str(contribution), reason=reason, now=ts)
    conn.commit()
    if document_id:
        _purge_copy(conn, data_dir, kb_id=kb_id, document_id=str(document_id), tombstone=True, reason=f"contribution_removed:{reason}")
    for copy_id in copies:
        _purge_copy(conn, data_dir, kb_id=kb_id, document_id=copy_id, tombstone=False, reason="contribution_revision_dropped")


# --- revisions (Section 9.5) -----------------------------------------------------------------------------------------


def start_revisions(conn: sqlite3.Connection, data_dir: Path, *, root_kb_id: int, root_document_id: str) -> list[int]:
    """The content of a root document changed: start the revision of each contribution that follows it (Section 9.5 rules 2 to 4). Commits. Return the IDs of the new merge jobs.

    - A contribution with stopped updates, and a closed one (``removed``, ``rejected``), keeps its version.
    - A visible or hidden contribution: the new version and its extraction are copied into K without graph; the merge job applies it. No approval; the state stays.
    - A contribution in ``merging``: its merge job can run now, so its copy is not replaced. The new version waits as a revision; its job runs after the merge (``_run_revision`` puts the job back while the state is ``merging``). When the merge fails, the new version replaces the failed copy and a retry merges it.
    - A pending contribution: the new version replaces the pending copy.
    - A contribution in ``failed``: its copy has no complete graph and no job, so the new version replaces the copy and a new merge job starts.
    - The newest version wins: a revision of the contribution that still waits is closed and its copy is purged, but a revision that waits with this same version stays and no second one starts.
    """
    root = conn.execute("SELECT content_hash FROM documents WHERE id=? AND kb_id=?", (root_document_id, int(root_kb_id))).fetchone()
    if root is None:
        return []
    content_hash = str(root["content_hash"] or "")
    source_wv = worldview.document_worldview(conn, int(root_kb_id), root_document_id)
    jobs: list[int] = []
    for row in kb_collab.contributions_of_root(conn, root_document_id):
        if row["updates_frozen"] or row["state"] in ("removed", "rejected") or not row["document_id"]:
            continue
        kb_id = int(row["kb_id"])
        old_copy = str(row["document_id"])
        public_id = int(row["public_id"])
        try:
            worldview.check_worldview_firewall(source_wv, worldview.effective_worldview(conn, kb_id), operation="revision")
        except worldview.WorldviewFirewallError:
            kb_collab.update_contribution(conn, public_id, updates_frozen=1)
            stale = _waiting_revision_copies(conn, public_id)
            kb_collab.log_moderation(conn, kb_id=kb_id, actor_account_id=None, action="contribution_stop_updates", target=str(public_id), reason="wrong_knowledge_type")
            conn.commit()
            for copy_id in stale:
                _purge_copy(conn, data_dir, kb_id=kb_id, document_id=copy_id, tombstone=False, reason="contribution_revision_dropped")
            continue
        current = conn.execute("SELECT content_hash FROM documents WHERE id=? AND kb_id=?", (row["document_id"], kb_id)).fetchone()
        same_as_copy = current is not None and str(current["content_hash"] or "") == content_hash
        # The revision that waits with this version, when the copy does not have it: it stays.
        queued = None if same_as_copy else next((int(r["id"]) for r in kb_collab.list_revisions(conn, public_id) if r["state"] == "merging" and str(r["content_hash"] or "") == content_hash), None)
        stale = _waiting_revision_copies(conn, public_id, keep=queued)
        if same_as_copy or queued is not None:
            # The copy has this version (Section 9.5 rule 1: the same content makes no revision), or its revision waits.
            conn.commit()
            for copy_id in stale:
                _purge_copy(conn, data_dir, kb_id=kb_id, document_id=copy_id, tombstone=False, reason="contribution_revision_dropped")
            continue
        try:
            new_copy = copy_document(conn, source_document_id=root_document_id, source_kb_id=root_kb_id, target_kb_id=kb_id, hidden=True)
        except ContributionError as exc:
            conn.rollback()
            log.warning("revision of contribution %s did not start: %s", public_id, exc.code)
            continue
        if row["state"] in ("visible", "hidden", "merging"):
            revision = kb_collab.add_revision(conn, contribution_public_id=public_id, previous_document_id=old_copy, document_id=new_copy, content_hash=content_hash)
            jobs.append(add_merge_job(conn, kb_id=kb_id, contribution=public_id, revision=revision))
            conn.commit()
        else:
            # pending, failed: the copy has no complete graph and no job runs for it. The new version replaces it.
            kb_collab.update_contribution(conn, public_id, document_id=new_copy, revised_at=time.time(), **({"state": "merging", "decision_reason": ""} if row["state"] == "failed" else {}))
            if row["state"] == "failed":
                jobs.append(add_merge_job(conn, kb_id=kb_id, contribution=public_id))
            conn.commit()
            stale.append(old_copy)
        for copy_id in stale:
            _purge_copy(conn, data_dir, kb_id=kb_id, document_id=copy_id, tombstone=False, reason="contribution_revised")
    return jobs


def _run_revision(conn: sqlite3.Connection, provider: Any, settings: Any, *, row: dict[str, Any], revision_id: int, job_id: int | None, data_dir: Path) -> MergeResult:
    """Apply one revision: build the graph of the new copy, point the contribution to it, and purge the old copy. A failure keeps the old copy.

    A revision that waited behind the first merge of a contribution that then failed is not applied: its copy replaces the failed copy (``kb_collab.replace_failed_copy``), the state ``failed`` and its reason stay, and the old copy is purged. A retry then merges the newest version.
    """
    public_id, kb_id = int(row["public_id"]), int(row["kb_id"])
    revision = next((r for r in kb_collab.list_revisions(conn, public_id) if int(r["id"]) == revision_id), None)
    if revision is None or revision["state"] != "merging":
        _finish_job(conn, job_id)
        conn.commit()
        if revision is not None and revision["state"] == "failed":
            # A revision that was closed before its job ran. The code that closes a revision in a request purges its copy; a handler of the inbox journal cannot (it must not commit), so the copy is removed here. A copy that is gone, or that a contribution has, does not change.
            _drop_copy(conn, data_dir, document_id=str(revision["document_id"]), decisions=[], reason="contribution_revision_dropped")
        return MergeResult(str(row["state"]))
    new_copy, old_copy = str(revision["document_id"]), revision["previous_document_id"]
    if row["state"] == "merging" and not row["updates_frozen"] and row["document_id"] == old_copy:
        # The first merge of the contribution is not complete: the revision waits. The job goes back and the next sweep takes it.
        if job_id is not None:
            conn.execute("UPDATE jobs SET status='pending', updated_at=? WHERE id=?", (time.time(), int(job_id)))
        conn.commit()
        return MergeResult("merging", "revision_waits")
    if row["state"] == "failed" and not row["updates_frozen"] and row["document_id"] == old_copy:
        # The first merge failed while the revision waited: the new version replaces the copy, as a new version of a failed contribution does (``start_revisions``). No merge job starts; a retry merges this version. The old copy goes with the graph that the failed merge made.
        replaced = kb_collab.replace_failed_copy(conn, revision_id)
        _finish_job(conn, job_id, error="" if replaced else "revision_superseded")
        conn.commit()
        if replaced:
            _purge_copy(conn, data_dir, kb_id=kb_id, document_id=str(old_copy), tombstone=False, reason="contribution_revised")
            return MergeResult("failed")
        _drop_copy(conn, data_dir, document_id=new_copy, decisions=[], reason="contribution_revision_dropped")
        current = kb_collab.get_contribution(conn, public_id)
        return MergeResult(str(current["state"]) if current is not None else "removed", "revision_superseded")
    if row["state"] not in ("visible", "hidden") or row["updates_frozen"] or row["document_id"] != old_copy:
        # The contribution changed after the revision started (removed, updates stopped, a failed merge, or a newer revision): this new copy is not used.
        kb_collab.complete_revision(conn, revision_id, state="failed")
        _finish_job(conn, job_id, error="revision_superseded")
        conn.commit()
        _purge_copy(conn, data_dir, kb_id=kb_id, document_id=new_copy, tombstone=False, reason="contribution_revision_dropped")
        return MergeResult(str(row["state"]), "revision_superseded")
    decisions: list[Any] = []
    try:
        if row["root_document_id"]:
            # A copy of a document of another server has no root files on this server.
            copy_document_files(conn, data_dir, source_document_id=str(row["root_document_id"]), target_document_id=new_copy, kb_id=kb_id)
        entities, relations = build_graph_from_extraction(conn, provider, settings, kb_id=kb_id, document_id=new_copy, heartbeat=_heartbeat(conn, job_id), decisions=decisions)
    except Exception as exc:  # noqa: BLE001 - the old copy stays; the job records the failure
        conn.rollback()
        code = exc.code if isinstance(exc, ContributionError) else "merge_failed"
        kb_collab.complete_revision(conn, revision_id, state="failed")
        _finish_job(conn, job_id, error=code)
        conn.commit()
        _drop_copy(conn, data_dir, document_id=new_copy, decisions=decisions, reason="contribution_revision_failed")
        return MergeResult(str(row["state"]), code)
    ts = time.time()
    # The graph steps commit for each row, so the contribution and the revision can change while the job runs. The contribution points to the new copy only when both are still as the job found them; this is before the purge of the old copy, so the purge finds no contribution of the old document.
    if not kb_collab.apply_revision(conn, revision_id, now=ts):
        _finish_job(conn, job_id, error="revision_superseded")
        conn.commit()
        _drop_copy(conn, data_dir, document_id=new_copy, decisions=decisions, reason="contribution_revision_dropped")
        current = kb_collab.get_contribution(conn, public_id)
        return MergeResult(str(current["state"]) if current is not None else "removed", "revision_superseded")
    state = str((kb_collab.get_contribution(conn, public_id) or row)["state"])
    conn.execute("UPDATE documents SET hidden=? WHERE id=? AND kb_id=?", (1 if state == "hidden" else 0, new_copy, kb_id))
    if old_copy:
        document_merge.handle_contribution_revision(conn, str(old_copy), new_copy, kb_id=kb_id, now=ts)
    _finish_job(conn, job_id)
    conn.commit()
    if old_copy:
        _purge_copy(conn, data_dir, kb_id=kb_id, document_id=str(old_copy), tombstone=False, reason="contribution_revised")
    return MergeResult(state, entities=entities, relations=relations)


# --- contribution to a theme (Section 9.2) ---------------------------------------------------------------------------

# Admin setting in ``server_settings``: the documents of one submission. The limit of the pending contributions of one account in one knowledge base comes from the reputation (``reputation.pending_limit``).
# The other keys are the limits for contributions that accounts of other servers offer (federation design KS2, KS3): the pending contributions of one remote account in one knowledge base (the lower value of this limit and of the limit of its reputation applies), the pending contributions of all accounts of one domain on this server, and the offers of one domain in 24 hours.
# The limits of the federation of shared knowledge for each other server (federation design KS2): the activities of one registrable domain in 24 hours and their bytes (the inbox journal), the followers of one knowledge base actor and of one registrable domain, the minimum time in seconds between two revisions of one copy from its origin, and the revisions from the knowledge base actors of one registrable domain in 24 hours.
LIMITS = {
    "submission_max_documents": 20, "remote_account_pending_limit": 20, "remote_domain_pending_limit": 200, "remote_domain_daily_offers": 500,
    "remote_domain_daily_activities": 10000, "remote_domain_daily_bytes": 100 * 1024 * 1024, "kb_followers_limit": 1000, "remote_domain_followers_limit": 1000,
    "remote_revision_min_seconds": 300, "remote_domain_daily_revisions": 200,
}
# The lowest value of a limit. Each limit that is not in this table has 1. ``remote_revision_min_seconds`` 0: a revision can follow the one before at once.
_LIMIT_MINIMUM = {"remote_revision_min_seconds": 0}


def read_limits(conn: sqlite3.Connection) -> dict[str, int]:
    """The limits of contributions. A stored value that is not an integer of its lowest value or more is a defect of the data: ``RuntimeError``."""
    values = dict(LIMITS)
    for key in LIMITS:
        row = conn.execute("SELECT value FROM server_settings WHERE key=?", (key,)).fetchone()
        if row is None:
            continue
        try:
            value = int(row[0])
        except (TypeError, ValueError):
            raise RuntimeError(f"server_settings.{key} is not an integer: {row[0]!r}") from None
        if value < _LIMIT_MINIMUM.get(key, 1):
            raise RuntimeError(f"server_settings.{key} is out of range: {value!r}")
        values[key] = value
    return values


def write_limit(conn: sqlite3.Connection, key: str, value: Any, *, updated_by: int | None) -> None:
    """Set one limit of contributions. ``ValueError`` for an unknown key or a value that is not an integer of its lowest value (1, or 0 for ``remote_revision_min_seconds``) or more. No commit."""
    if key not in LIMITS:
        raise ValueError(f"unknown contribution limit: {key!r}")
    minimum = _LIMIT_MINIMUM.get(key, 1)
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ValueError(f"{key} must be an integer of {minimum} or more")
    conn.execute(
        "INSERT INTO server_settings (key, value, updated_at, updated_by) VALUES (?, ?, ?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at, updated_by=excluded.updated_by",
        (key, str(value), time.time(), updated_by),
    )


def submit_to_themes(
    conn: sqlite3.Connection,
    *,
    account_id: int,
    is_admin: bool,
    personal_kb_id: int,
    documents: list[str],
    theme_id: int | None,
    origin: str | None,
    remote_kb_id: int | None = None,
    now: float | None = None,
) -> int:
    """Contribute documents of the personal knowledge base of the account to themes (design Section 9.2). Return the public ID of the submission. One transaction; the caller commits and then runs the merge jobs.

    ``origin`` is the canonical origin of this server (``canonical_origin``), or None when the server has none: then no offer goes to another server. With an origin and the switch ``federation`` on, each remote knowledge base that is a member of the theme of an item is a target too (federation design Section 12.1): the account actor sends an ``Offer`` (``knowledge_federation.offers.send``), and the reviewers of the other server decide.
    ``remote_kb_id`` (not with ``theme_id``): the direct choice of one shared knowledge base of another server. It needs a grant of that knowledge base in its term (403 ``grant_required``), because only a collaborator has ``contribute_direct`` without a membership (federation design Section 12.2 rule 4); the items have no theme.

    For each document: the theme is ``theme_id`` (the account selected it) or the theme match of the document (the server routes it). Without a theme the item has no target (the response gives ``no_theme``). The targets are the active shared knowledge bases of the theme where the account is not banned. In each target: a duplicate, a tombstone, and the pending limit skip the target with the reason; a reviewer of the target contributes without approval; each other account makes a pending contribution with a hidden copy and no graph.
    """
    from . import reputation, theme_judgement
    from ..store import themes as themes_store

    ts = time.time() if now is None else now
    limits = read_limits(conn)
    level = reputation.level(conn, account_id, now=ts)
    pending_limit = reputation.pending_limit(reputation.read_settings(conn), level)
    if not documents or len(documents) > limits["submission_max_documents"]:
        raise ContributionError(400, "documents_invalid", limit=limits["submission_max_documents"])
    if len(set(documents)) != len(documents):
        raise ContributionError(400, "documents_invalid", limit=limits["submission_max_documents"])
    for document_id in documents:
        if conn.execute("SELECT 1 FROM documents WHERE id=? AND kb_id=?", (document_id, int(personal_kb_id))).fetchone() is None:
            raise ContributionError(404, "document_not_found", document=document_id)
    # A target on another server needs the canonical origin of this server.
    remote_on = origin is not None
    direct_remote = None
    if origin is not None:
        from ..federation.knowledge import grants, offers, remote_kbs

    if remote_kb_id is not None:
        if theme_id is not None:
            raise ValueError("a submission has a theme or a remote knowledge base, not the two")
        direct_remote = remote_kbs.get(conn, int(remote_kb_id)) if remote_on else None
        if direct_remote is None:
            raise ContributionError(404, "knowledge_base_not_found")
        if grants.capability_for(conn, account_id=account_id, kb_iri=direct_remote.iri, now=ts) is None:
            raise ContributionError(403, "grant_required")
    submission = kb_collab.add_submission(conn, account_id=account_id, now=ts)
    for document_id in documents:
        if direct_remote is not None:
            item_id = kb_collab.add_submission_item(conn, submission_public_id=submission, source_document_id=document_id, theme_id=None, routed_by="account", match_score=None)
            assert origin is not None
            offers.send(conn, account_id=account_id, source_kb_id=personal_kb_id, source_document_id=document_id, remote_kb=direct_remote, submission_item_id=item_id, pending_limit=pending_limit, automatic=False, origin=origin, now=ts)
            continue
        if theme_id is not None:
            item_theme, routed_by, score = theme_id, "account", None
        else:
            match = theme_judgement.match_document(conn, kb_id=personal_kb_id, document_id=document_id, now=ts)
            item_theme, routed_by, score = match.theme_id, "server", match.score
        item_id = kb_collab.add_submission_item(conn, submission_public_id=submission, source_document_id=document_id, theme_id=item_theme, routed_by=routed_by, match_score=score)
        if item_theme is None:
            continue
        doc_wv = worldview.document_worldview(conn, int(personal_kb_id), document_id)
        theme_row = themes_store.get_theme(conn, int(item_theme))
        theme_blocked = theme_row is not None and theme_row["knowledge_type"] == "real" and doc_wv != "real"
        targets: list[int] = []
        skipped: list[dict[str, Any]] = []
        for member in themes_store.theme_members(conn, item_theme):
            kb = conn.execute("SELECT id, is_personal, account_id, state FROM knowledge_bases WHERE id=?", (int(member["kb_id"]),)).fetchone()
            if kb is None or kb["is_personal"] or kb["account_id"] is not None or kb["state"] != "active":
                continue  # only an active shared knowledge base is a target
            kb_id = int(kb["id"])
            membership = kb_collab.get_membership(conn, kb_id, account_id)
            if membership is not None and membership["state"] == "banned":
                continue
            targets.append(kb_id)
            if theme_blocked or (doc_wv != "real" and worldview.effective_worldview(conn, kb_id) == "real"):
                skipped.append({"kb_id": kb_id, "reason": "wrong_knowledge_type"})
                continue
            # With the reputation ``low`` the contribution of a collaborator or a moderator also waits for approval (Section 8.6). The admin has no reputation rule.
            reviewer = is_admin or (membership is not None and membership["state"] == "active" and membership["role"] in ("collaborator", "moderator") and not reputation.needs_approval(level))
            if not reviewer and kb_collab.pending_count(conn, kb_id=kb_id, account_id=account_id) >= pending_limit:
                skipped.append({"kb_id": kb_id, "reason": "pending_limit"})
                continue
            try:
                contribute_direct(
                    conn, kb_id=kb_id, source_kb_id=personal_kb_id, source_document_id=document_id, contributor_account_id=account_id,
                    approved=reviewer, pending=not reviewer, origin="bulk", submission_item_id=item_id, now=ts,
                )
            except ContributionError as exc:
                if exc.code == "worldview_firewall_blocked":
                    skipped.append({"kb_id": kb_id, "reason": "wrong_knowledge_type"})
                    continue
                if exc.code not in ("contribution_duplicate", "contribution_tombstoned", "document_not_extracted"):
                    raise
                skipped.append({"kb_id": kb_id, "reason": exc.code})
        kb_collab.set_submission_item_targets(conn, item_id, target_kb_ids=targets, skipped=skipped)
        if remote_on:
            assert origin is not None
            for member in themes_store.remote_members(conn, theme_id=int(item_theme)):
                remote = remote_kbs.get(conn, int(member["remote_kb_id"]))
                if remote is not None:
                    if theme_blocked:
                        offers.skip(conn, account_id=account_id, kb_iri=remote.iri, domain=remote.domain, source_kb_id=personal_kb_id, source_document_id=document_id, submission_item_id=item_id, automatic=False, reason="wrong_knowledge_type", now=ts)
                    else:
                        offers.send(conn, account_id=account_id, source_kb_id=personal_kb_id, source_document_id=document_id, remote_kb=remote, submission_item_id=item_id, pending_limit=pending_limit, automatic=False, origin=origin, now=ts)
    return submission


def canonical_origin(settings: Any) -> str | None:
    """The canonical origin of this server from its settings, for a caller that is not an HTTP request (the CLI, the Telegram bot, an MCP tool). None when the settings give no valid public address: then the server has no actors, and no offer goes to another server."""
    from ..api.security import WebRuntimeConfig

    try:
        return WebRuntimeConfig.from_settings(settings).public_origin
    except (ValueError, RuntimeError):
        return None


def decision_of(row: dict[str, Any]) -> str:
    """The decision of the reviewers of one knowledge base on a contribution, for the review help (Section 9.3 rule 2)."""
    if row["state"] == "rejected":
        return "rejected"
    if row["state"] == "removed":
        return "removed"
    return "approved" if row["approved_at"] is not None else "pending"


def decision_agreement(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """For each shared knowledge base: the agreement of its decisions with the majority decision of the other knowledge bases on the same submission items, for items with 3 or more decisions (Section 9.3 rule 5).

    Only a decision of another account counts (``kb_collab.approved_by_another``): the approval that the contribution of a reviewer gets when it is made is no decision of that knowledge base.
    """
    rows = conn.execute("SELECT submission_item_id, kb_id, state, approved_at, decided_at, approved_by_account_id, contributor_account_id FROM kb_contributions WHERE submission_item_id IS NOT NULL").fetchall()
    by_item: dict[int, dict[int, str]] = {}
    for row in rows:
        decision = decision_of({"state": row["state"], "approved_at": row["approved_at"]})
        if decision == "rejected" or (decision == "approved" and kb_collab.approved_by_another(row)):
            by_item.setdefault(int(row["submission_item_id"]), {})[int(row["kb_id"])] = decision
    totals: dict[int, list[int]] = {}
    for decisions in by_item.values():
        if len(decisions) < 3:
            continue
        for kb_id, decision in decisions.items():
            others = [d for k, d in decisions.items() if k != kb_id]
            approved = others.count("approved")
            if approved * 2 == len(others):
                continue  # the other knowledge bases have no majority
            majority = "approved" if approved * 2 > len(others) else "rejected"
            entry = totals.setdefault(kb_id, [0, 0])
            entry[0] += 1
            entry[1] += 1 if decision == majority else 0
    return [{"kb_id": kb_id, "decisions": count, "agreement": agreed / count} for kb_id, (count, agreed) in sorted(totals.items())]


# --- curation (Section 9.7) ------------------------------------------------------------------------------------------


def curation_source(conn: sqlite3.Connection, *, kb_id: int, source_kb_id: int) -> dict[str, Any]:
    """The knowledge base S that a reviewer of K curates from: another knowledge base of a theme of K, shared or a public personal one (CT14).

    A private personal knowledge base gets 404 ``source_not_found`` (the same answer as for no knowledge base). A knowledge base that shares no theme with K gets 409 ``source_not_in_theme``.
    """
    from ..store import themes as themes_store

    row = conn.execute("SELECT id, is_personal, is_public, account_id FROM knowledge_bases WHERE id=?", (int(source_kb_id),)).fetchone()
    if row is None or (row["is_personal"] and not row["is_public"]):
        raise ContributionError(404, "source_not_found")
    if int(row["id"]) == int(kb_id):
        raise ContributionError(400, "source_invalid")
    _check_firewall(conn, source_worldview=worldview.effective_worldview(conn, int(row["id"])), target_kb_id=int(kb_id), operation="curate")
    if not themes_store.share_a_theme(conn, int(kb_id), int(source_kb_id)):
        raise ContributionError(409, "source_not_in_theme")
    if row["is_personal"] and row["account_id"] is not None:
        from . import reputation

        # With the reputation ``low`` the personal knowledge base has no theme attachment, thus it is no curation source (Section 8.6). The check here applies the level before the next judgement run.
        if not reputation.attaches_to_themes(reputation.level(conn, int(row["account_id"]))):
            raise ContributionError(409, "source_not_in_theme")
    return {"id": int(row["id"]), "is_personal": bool(row["is_personal"]), "account_id": row["account_id"]}


def curate(conn: sqlite3.Connection, *, kb_id: int, source: dict[str, Any], document_id: str, curator_account_id: int, now: float | None = None) -> dict[str, Any]:
    """Copy one visible document of S (``curation_source``) into K as a contribution with the origin ``curation`` (design Section 9.7 rules 3 and 4). The curator approves it; its merge job waits. The caller commits.

    The credit: for a shared S, the contributor of the document in S; for a personal S, the owner of S. The root: for a shared S, the root of the contribution in S; for a personal S, the document itself.
    """
    ts = time.time() if now is None else now
    source_kb_id = int(source["id"])
    visible = conn.execute("SELECT 1 FROM documents WHERE id=? AND kb_id=? AND hidden=0", (document_id, source_kb_id)).fetchone()
    if visible is None:
        raise ContributionError(404, "document_not_found")
    if source["is_personal"]:
        credit, root_kb_id, root_document_id = source["account_id"], source_kb_id, document_id
    else:
        origin = kb_collab.get_contribution_for_document(conn, source_kb_id, document_id)
        if origin is None or origin["state"] != "visible":
            raise ContributionError(404, "document_not_found")
        credit, root_kb_id, root_document_id = origin["contributor_account_id"], origin["root_kb_id"], origin["root_document_id"]
    row = _add_copy(
        conn, kb_id=kb_id, source_kb_id=source_kb_id, source_document_id=document_id, origin="curation", contributor_account_id=credit, curator_account_id=curator_account_id,
        root_kb_id=root_kb_id, root_document_id=root_document_id, approved_by_account_id=curator_account_id, pending=False, submission_item_id=None, ts=ts,
    )
    kb_collab.log_moderation(conn, kb_id=kb_id, actor_account_id=curator_account_id, action="curate", target=str(row["public_id"]), now=ts)
    return row


# --- copies of documents of another server (KNOWLEDGE_FEDERATION_DESIGN.md Sections 10 and 11, unit KF3) -------------------

# ``documents.source_type`` of a copy of a document of another server.
REMOTE_SOURCE_TYPE = "federation"
# Limits for one document of another server (federation design KS2). The limits of one field stop a document whose extraction is inside the counts but has very long values (each entity is an embedding call of the merge job).
REMOTE_CONTENT_MAX_BYTES = 512 * 1024
REMOTE_TITLE_MAX = 500
REMOTE_ENTITIES_MAX = 500
REMOTE_RELATIONS_MAX = 2000
REMOTE_URL_MAX = 2048
REMOTE_SUMMARY_MAX = 10000
REMOTE_KEY_CLAIMS_MAX = 200
REMOTE_CLAIM_MAX = 2000
REMOTE_NAME_MAX = 300
REMOTE_TYPE_MAX = 100
REMOTE_LIST_MAX = 50
REMOTE_OBSERVATION_MAX = 2000
# A revision whose time is more than this after the clock of this server is refused: an origin cannot stop each later revision with a time in the future.
REMOTE_FUTURE_SECONDS = 86400.0
# The authority identifiers that the merge job uses (federation design Section 10.4 rule 2, KD7): Wikidata, ISBN, ORCID. Another form is not stored. At most ``AUTHORITY_IDS_MAX`` for one entity.
AUTHORITY_ID_FORMS = worldview.AUTHORITY_ID_FORMS
AUTHORITY_IDS_MAX = worldview.AUTHORITY_IDS_MAX
authority_ids = worldview.authority_ids
# The keys of the stored extraction of a copy that keep authority identifiers: ``{entity name: [identifier, ...]}``. ``_parse_extraction`` does not read them.
_SAME_AS_KEY = "same_as"
_BASED_ON_KEY = "based_on"
# The keys of ``entities.props`` with the authority identifiers of an entity.
_ENTITY_SAME_AS = "same_as"
_ENTITY_BASED_ON = "based_on"


def _stored_entity_authority_map(raw_response: str, key: str) -> dict[str, list[str]]:
    try:
        data = json.loads(raw_response)
    except ValueError:
        return {}
    if not isinstance(data, dict):
        return {}
    out: dict[str, list[str]] = {}
    top = data.get(key)
    if isinstance(top, dict):
        for name, values in top.items():
            found = authority_ids(values)
            if found:
                out[str(name)] = found
    entities = data.get("entities")
    if isinstance(entities, list):
        for entity in entities:
            if not isinstance(entity, dict):
                continue
            name = entity.get("name")
            if not isinstance(name, str) or not name:
                continue
            found = authority_ids(entity.get(key))
            if found:
                out[name] = authority_ids([*out.get(name, []), *found])
    return out


def _stored_authority_ids(raw_response: str) -> dict[str, list[str]]:
    return _stored_entity_authority_map(raw_response, _SAME_AS_KEY)


def _stored_based_on_ids(raw_response: str) -> dict[str, list[str]]:
    return _stored_entity_authority_map(raw_response, _BASED_ON_KEY)


def _entities_with_authority_ids(conn: sqlite3.Connection, kb_id: int) -> list[tuple[str, str, str, str, list[str], list[str]]]:
    """The entities of K that have authority identifiers: ``(id, name, type, norm_name, aliases, identifiers)``."""
    out = []
    for row in conn.execute("SELECT id, name, type, norm_name, aliases, props FROM entities WHERE kb_id=? AND props LIKE ?", (int(kb_id), f'%"{_ENTITY_SAME_AS}"%')).fetchall():
        try:
            props = json.loads(row["props"] or "{}")
            aliases = json.loads(row["aliases"] or "[]")
        except ValueError:
            continue
        found = props.get(_ENTITY_SAME_AS) if isinstance(props, dict) else None
        if isinstance(found, list) and found:
            out.append((str(row["id"]), str(row["name"]), str(row["type"]), str(row["norm_name"]), [str(a) for a in aliases] if isinstance(aliases, list) else [], [str(v) for v in found]))
    return out


def _entity_with_authority_id(conn: sqlite3.Connection, kb_id: int, identifiers: list[str], *, etype: str, names: list[str]) -> str | None:
    """The name of an entity of K that has one of the authority identifiers, the same type, and a name or an alias that agrees with one of ``names`` (the name and the aliases of the received entity), or None (the entity with the lowest ID when there is more than one). Disabled in non-``real`` knowledge bases (Invariant W3)."""
    if worldview.effective_worldview(conn, int(kb_id)) != "real":
        return None
    from ..ontology.base import normalize_name

    wanted, keys = set(identifiers), {normalize_name(name) for name in names if name}
    for _id, name, entity_type, norm, aliases, found in sorted(_entities_with_authority_ids(conn, kb_id)):
        if entity_type == etype and wanted & set(found) and keys & {norm, *(normalize_name(a) for a in aliases)}:
            return name
    return None


def _add_authority_ids(conn: sqlite3.Connection, kb_id: int, entity_id: str, identifiers: list[str], *, prop_key: str = _ENTITY_SAME_AS) -> None:
    """Add authority identifiers to an entity of K, at most ``AUTHORITY_IDS_MAX``. Commits, as each other step of the graph build."""
    if prop_key not in (_ENTITY_SAME_AS, _ENTITY_BASED_ON):
        raise ValueError(f"invalid authority property key: {prop_key!r}")
    if prop_key == _ENTITY_SAME_AS and worldview.effective_worldview(conn, int(kb_id)) != "real":
        return
    clean = authority_ids(identifiers)
    if not clean:
        return
    row = conn.execute("SELECT props FROM entities WHERE id=? AND kb_id=?", (entity_id, int(kb_id))).fetchone()
    if row is None:
        return
    try:
        props = json.loads(row["props"] or "{}")
    except ValueError:
        props = {}
    if not isinstance(props, dict):
        props = {}
    current = props.get(prop_key) if isinstance(props.get(prop_key), list) else []
    merged = sorted({str(v) for v in current} | set(clean))[:AUTHORITY_IDS_MAX]
    if merged != current:
        props[prop_key] = merged
        conn.execute("UPDATE entities SET props=? WHERE id=? AND kb_id=?", (json.dumps(props, ensure_ascii=False), entity_id, int(kb_id)))
        conn.commit()


def remote_article_refusal(article: dict[str, Any]) -> str | None:
    """The limit that a document of another server is over (KS2), or None. The caller validated the ``Article`` with ``vocabulary.validate_object``.

    Codes: ``document_too_large`` (the content, or a ``url`` that is too long), ``title_too_long``, ``extraction_too_large`` (the counts of entities and relations, or a field of the extraction over its limit).
    """
    from ..federation.knowledge import vocabulary

    if len(str(article["content"]).encode("utf-8")) > REMOTE_CONTENT_MAX_BYTES or len(str(article.get("url") or "")) > REMOTE_URL_MAX:
        return "document_too_large"
    if len(str(article["name"])) > REMOTE_TITLE_MAX:
        return "title_too_long"
    extraction = article[vocabulary.EXTRACTION_OF]
    entities, relations, claims = extraction[vocabulary.ENTITIES], extraction[vocabulary.RELATIONS], extraction[vocabulary.KEY_CLAIMS]
    if len(entities) > REMOTE_ENTITIES_MAX or len(relations) > REMOTE_RELATIONS_MAX:
        return "extraction_too_large"
    if len(extraction["summary"]) > REMOTE_SUMMARY_MAX or len(claims) > REMOTE_KEY_CLAIMS_MAX or any(len(claim) > REMOTE_CLAIM_MAX for claim in claims):
        return "extraction_too_large"
    for entity in entities:
        names = [entity["name"], entity["norm_name"], *entity["aliases"]]
        types = [entity["type"], entity.get("proposed_type") or ""]
        if any(len(name) > REMOTE_NAME_MAX for name in names) or any(len(kind) > REMOTE_TYPE_MAX for kind in types):
            return "extraction_too_large"
        if len(entity["aliases"]) > REMOTE_LIST_MAX or len(entity["observations"]) > REMOTE_LIST_MAX or any(len(text) > REMOTE_OBSERVATION_MAX for text in entity["observations"]):
            return "extraction_too_large"
    for relation in relations:
        if any(len(relation[key]) > REMOTE_NAME_MAX for key in ("source", "target")) or any(len(kind) > REMOTE_TYPE_MAX for kind in (relation["type"], relation.get("proposed_type") or "")):
            return "extraction_too_large"
    return None


def remote_html(article: dict[str, Any]) -> str:
    """The HTML of a document of another server as this server stores it: ``sanitize_remote_html`` without the media proxy (KS2). No element loads a resource, so a reader and a reviewer of the copy make no request to the other server."""
    from ..api.usercontent import sanitize_remote_html

    return sanitize_remote_html(str(article["content"]))


def remote_content_hash(html: str, article: dict[str, Any]) -> str:
    """The content hash of a copy: the SHA-256 of the stored HTML (``remote_html``) and of the extraction that came, as one JSON array with sorted keys. This server computes it from the content that came; it does not use the hash that the other server declares (federation design Section 10.2). A new extraction with the same HTML is a new version: the graph comes from the extraction."""
    from ..federation.knowledge import vocabulary

    return hashlib.sha256(json.dumps([html, article[vocabulary.EXTRACTION_OF]], ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def remote_time(article: dict[str, Any]) -> float:
    """The time of the version of an ``Article`` at its origin: ``updated``, else ``published``, in seconds."""
    from ..federation.knowledge import vocabulary

    return vocabulary.time_seconds(article.get("updated") or article["published"])


def _same_origin(iri: Any, sender: str) -> bool:
    from ..federation.knowledge import access

    return isinstance(iri, str) and access.iri_origin(iri) is not None and access.iri_origin(iri) == access.iri_origin(sender)


def _credit_and_root(article: dict[str, Any], sender: str) -> tuple[str | None, str]:
    """The credit (``attributedTo``) and the root (``claire:root``) of a document of the actor ``sender``, as this server keeps them. A server is the authority for its own objects only (design Section 6.4): a credit on another server is not kept (None), and a root on another server becomes the document itself."""
    from ..federation.knowledge import vocabulary

    credit = article.get("attributedTo")
    root = article[vocabulary.ROOT]
    return (credit if _same_origin(credit, sender) else None), (str(root) if _same_origin(root, sender) else str(article["id"]))


def copy_remote_document(conn: sqlite3.Connection, *, article: dict[str, Any], sanitized_html: str, canonical_url: str | None, credit: str | None, root: str, target_kb_id: int, hidden: bool, now: float | None = None) -> str:
    """Make one ``documents`` row and its ``extractions`` row in ``target_kb_id`` from the ``Article`` of another server with its ``claire:Extraction``. No graph, no files, no commit.

    The caller validated the ``Article`` (``vocabulary.validate_object`` gives ``document``, with the extraction) and its limits (``remote_article_refusal``). ``sanitized_html`` is ``remote_html(article)``; the content hash is ``remote_content_hash`` of it and of the extraction. ``canonical_url`` is the address of the copy: the ``url`` of the first copy, also for a revision. ``credit`` and ``root`` are those of ``_credit_and_root``. The stored extraction has the form of ``ExtractionResult``, so the merge job builds the graph without an LLM call; in ``real`` knowledge bases authority identifiers go under ``same_as`` and ``based_on``, whereas in ``fictional`` knowledge bases all authority identifiers go under ``based_on`` and ``same_as`` stays empty.
    """
    from ..federation.knowledge import vocabulary

    ts = time.time() if now is None else now
    extraction = article[vocabulary.EXTRACTION_OF]
    target_wv = worldview.effective_worldview(conn, int(target_kb_id))
    same_as_out: dict[str, list[str]] = {}
    based_on_out: dict[str, list[str]] = {}
    for entity in extraction[vocabulary.ENTITIES]:
        name = str(entity["name"])
        found_same = authority_ids(entity.get("sameAs"))
        found_based = authority_ids(entity.get("basedOn"))
        if target_wv == "fictional":
            combined = authority_ids([*found_based, *found_same])
            if combined:
                based_on_out[name] = combined
        else:
            if found_same:
                same_as_out[name] = found_same
            if found_based:
                based_on_out[name] = found_based
    def _remote_relation_entry(r: dict[str, Any]) -> dict[str, Any]:
        entry: dict[str, Any] = {
            "source": r["source"],
            "target": r["target"],
            "type": r["type"],
            "proposed_type": r.get("proposed_type"),
        }
        if r.get("validFrom") is not None:
            norm_vf = try_normalize_utc_instant(r.get("validFrom"))
            entry["valid_from"] = norm_vf if norm_vf is not None else r.get("validFrom")
        if r.get("validTo") is not None:
            norm_vt = try_normalize_utc_instant(r.get("validTo"))
            entry["valid_to"] = norm_vt if norm_vt is not None else r.get("validTo")
        if isinstance(r.get("fact"), str) and r["fact"].strip():
            entry["fact"] = r["fact"].strip()
        return entry

    result: dict[str, Any] = {
        "summary": extraction["summary"],
        "key_claims": list(extraction[vocabulary.KEY_CLAIMS]),
        "entities": [{"name": e["name"], "type": e["type"], "aliases": list(e["aliases"]), "observations": list(e["observations"]), "proposed_type": e.get("proposed_type")} for e in extraction[vocabulary.ENTITIES]],
        "relations": [_remote_relation_entry(r) for r in extraction[vocabulary.RELATIONS]],
        _SAME_AS_KEY: same_as_out if target_wv == "real" else {},
    }
    if based_on_out:
        result[_BASED_ON_KEY] = based_on_out
    target_id = new_id("doc")
    meta = {"federation": {"origin": article["id"], "root": root, "attributed_to": credit}}
    conn.execute(
        "INSERT INTO documents (id, kb_id, url, canonical_url, title, published_at, fetched_at, raw_text, source_type, content_hash, partial, meta, detail_format, detail_html, seen, watch_enabled, pinned, hidden) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, 'adoc', ?, 1, 0, 0, ?)",
        (target_id, int(target_kb_id), canonical_url, canonical_url, article["name"], article["published"], ts, re.sub(r"\s+", " ", re.sub(r"<[^>]*>", " ", sanitized_html)).strip(), REMOTE_SOURCE_TYPE, remote_content_hash(sanitized_html, article), json.dumps(meta, ensure_ascii=False), sanitized_html, 1 if hidden else 0),
    )
    conn.execute(
        "INSERT INTO extractions (kb_id, document_id, provider, model, prompt_version, raw_response, created_at) VALUES (?, ?, ?, NULL, NULL, ?, ?)",
        (int(target_kb_id), target_id, REMOTE_SOURCE_TYPE, json.dumps(result, ensure_ascii=False), ts),
    )
    if str(sanitized_html or "").strip():
        from ..store import document_renditions as renditions_store

        renditions_store.record_primary(conn, target_id, int(target_kb_id), lineage={}, now=ts)
    return target_id


def _known_remote_source(conn: sqlite3.Connection, kb_id: int, article: dict[str, Any]) -> None:
    known = kb_collab.remote_sources_in_kb(conn, kb_id).get(str(article["id"]))
    if known is not None:
        if known["state"] == "removed":
            raise ContributionError(409, "contribution_tombstoned")
        raise ContributionError(409, "contribution_duplicate", document=known["document_id"], visible=known["state"] == "visible")


def curate_remote(conn: sqlite3.Connection, *, kb_id: int, source_kb_iri: str, article: dict[str, Any], curator_account_id: int | None, now: float | None = None) -> dict[str, Any]:
    """Copy one document of a shared knowledge base of another server into K as a contribution with the origin ``curation`` (federation design Section 11 rule 2). The curator approves it; its merge job waits. The caller commits.

    ``article`` is the ``Article`` with its extraction that the sidecar read with a signed GET; the caller validated it. The credit is the actor of ``attributedTo`` and the root is ``claire:root`` when they are on the origin of ``source_kb_iri`` (``_credit_and_root``); ``origin`` of the copy is the ``id`` of the article. The duplicate and tombstone checks are those of a local curation, with the content hash that this server computes; a document that K has a contribution of gives ``contribution_duplicate``, and one that K removed gives ``contribution_tombstoned``.
    """
    from ..federation.knowledge import remote_kbs, vocabulary

    source_kb = remote_kbs.get_by_iri(conn, source_kb_iri)
    target_wv = worldview.effective_worldview(conn, int(kb_id))
    if source_kb is not None:
        if source_kb.firewall_blocked and target_wv == "real":
            raise ContributionError(403, "worldview_firewall_blocked", source_worldview="fictional", target_worldview="real", operation="curate_remote")
        _check_firewall(conn, source_worldview=source_kb.knowledge_type, target_kb_id=int(kb_id), operation="curate_remote")
    article_kt = article.get(vocabulary.KNOWLEDGE_TYPE)
    if article_kt is not None:
        _check_firewall(conn, source_worldview=str(article_kt), target_kb_id=int(kb_id), operation="curate_remote")
    ts = time.time() if now is None else now
    _known_remote_source(conn, kb_id, article)
    html = remote_html(article)
    check_new_source(conn, kb_id, canonical_url=article.get("url"), content_hash=remote_content_hash(html, article))
    credit, root = _credit_and_root(article, source_kb_iri)
    target_id = copy_remote_document(conn, article=article, sanitized_html=html, canonical_url=article.get("url"), credit=credit, root=root, target_kb_id=kb_id, hidden=True, now=ts)
    public_id = kb_collab.add_contribution(
        conn, kb_id=kb_id, document_id=target_id, origin="curation", state="merging", contributor_account_id=None, curator_account_id=curator_account_id,
        approved_at=ts, approved_by_account_id=curator_account_id,
        remote={"source_kb_iri": source_kb_iri, "source_iri": str(article["id"]), "root_iri": root, "credit_iri": credit}, now=ts,
    )
    kb_collab.update_contribution(conn, public_id, now=ts, remote_updated_at=remote_time(article))
    add_merge_job(conn, kb_id=kb_id, contribution=public_id, now=ts)
    kb_collab.log_moderation(conn, kb_id=kb_id, actor_account_id=curator_account_id, action="curate", target=str(public_id), now=ts)
    row = kb_collab.get_contribution(conn, public_id)
    assert row is not None
    return row


def contribute_remote(conn: sqlite3.Connection, *, kb_id: int, article: dict[str, Any], actor_iri: str, approved: bool, automatic: bool, source_knowledge_type: str | None = None, now: float | None = None) -> dict[str, Any]:
    """Make the contribution of an ``Offer`` of an account of another server in the shared knowledge base K (federation design Section 12.1 rule 3). No commit: a handler of the inbox journal calls this function.

    ``article`` is the ``Article`` of the ``claire:Contribution`` with its extraction; the caller validated it, its limits, and that it is the own document of ``actor_iri``. The credit is the remote actor; the root and the source are the document on the other server. The checks are those of a direct contribution, with the content hash that this server computes: a document that K has gives ``contribution_duplicate``, and one that K removed gives ``contribution_tombstoned``.
    ``approved`` (the offer has a grant in effect, and the reputation of the account on this server is not ``low``; federation design Section 12.2 rule 2): no approval, the state is ``merging`` with a merge job, and the origin is ``direct``. No account approved it, so the approval is no decision for the reputation. Else the copy stays hidden, the state is ``pending`` with the origin ``bulk``, and no graph is built until a reviewer approves.
    ``automatic`` (the ``claire:Contribution`` has ``claire:automatic``; federation design Section 12.3, shared knowledge base design Section 9.9 rule 3): the origin is ``auto`` in the two cases, so that the review page shows it (Section 9.3 rule 2). The caller checked that this server accepts automatic contributions.
    """
    from ..federation.knowledge import vocabulary

    eff_source_wv = source_knowledge_type if source_knowledge_type is not None else article.get(vocabulary.KNOWLEDGE_TYPE)
    if eff_source_wv is not None:
        _check_firewall(conn, source_worldview=str(eff_source_wv), target_kb_id=int(kb_id), operation="offer_contribution")
    ts = time.time() if now is None else now
    _known_remote_source(conn, kb_id, article)
    # The HTML of another server goes through the sanitizer for remote HTML (no element that loads a resource) before it is stored (KS2).
    html = remote_html(article)
    check_new_source(conn, kb_id, canonical_url=article.get("url"), content_hash=remote_content_hash(html, article))
    target_id = copy_remote_document(conn, article=article, sanitized_html=html, canonical_url=article.get("url"), credit=actor_iri, root=str(article[vocabulary.ROOT]), target_kb_id=kb_id, hidden=True, now=ts)
    public_id = kb_collab.add_contribution(
        conn, kb_id=kb_id, document_id=target_id, origin="auto" if automatic else ("direct" if approved else "bulk"), state="merging" if approved else "pending", contributor_account_id=None,
        approved_at=ts if approved else None, approved_by_account_id=None,
        remote={"source_kb_iri": None, "source_iri": str(article["id"]), "root_iri": str(article[vocabulary.ROOT]), "credit_iri": actor_iri}, now=ts,
    )
    kb_collab.update_contribution(conn, public_id, now=ts, remote_updated_at=remote_time(article))
    if approved:
        add_merge_job(conn, kb_id=kb_id, contribution=public_id, now=ts)
    row = kb_collab.get_contribution(conn, public_id)
    assert row is not None
    return row


def remote_actor_deleted(conn: sqlite3.Connection, actor_iri: str) -> dict[str, int]:
    """The account of another server is gone (``Delete`` of its actor): its contributions stay with the credit "deleted account", and its pending contributions go with their hidden copies (federation design Section 12.1 rule 4, CT7, CT19). No commit. Return ``{"credit_removed", "pending_deleted"}``."""
    result = kb_collab.remote_actor_deleted(conn, actor_iri)
    for kb_id, document_id in result["pending_copies"]:
        # A pending copy has a document row and an extraction, and no graph and no files.
        conn.execute("DELETE FROM extractions WHERE document_id=? AND kb_id=?", (document_id, kb_id))
        conn.execute("DELETE FROM documents WHERE id=? AND kb_id=? AND hidden=1", (document_id, kb_id))
    return {"credit_removed": int(result["credit_removed"]), "pending_deleted": len(result["pending_copies"])}


def _open_remote_copies(conn: sqlite3.Connection, *, source_kb_iri: str, source_iri: str) -> list[dict[str, Any]]:
    """The copies of one document of the actor ``source_kb_iri`` that a revision can change: updates on, not closed, with a document."""
    return [row for row in kb_collab.contributions_of_remote_source(conn, source_iri) if row["remote_source_kb_iri"] == source_kb_iri and not row["updates_frozen"] and row["state"] in ("visible", "hidden", "merging") and row["document_id"]]


def remote_revision_refusal(conn: sqlite3.Connection, *, source_kb_iri: str, article: dict[str, Any], quota: str, now: float) -> str | None:
    """The limits of the revisions from other servers (federation design KS2), or None. The caller checked ``remote_article_refusal``.

    Codes: ``invalid_time`` (the time of the version is more than ``REMOTE_FUTURE_SECONDS`` after ``now``); ``revision_too_soon`` (a copy of the document got a revision less than ``remote_revision_min_seconds`` ago); ``revision_budget`` (the copies from the knowledge base actors of the registrable domain ``quota`` got ``remote_domain_daily_revisions`` revisions in 24 hours). A document that this server has no copy of is no reason for a refusal: the revision changes nothing.
    """
    from ..federation.knowledge import access
    from ..store import federation as federation_store

    if remote_time(article) > now + REMOTE_FUTURE_SECONDS:
        return "invalid_time"
    copies = _open_remote_copies(conn, source_kb_iri=source_kb_iri, source_iri=str(article["id"]))
    if not copies:
        return None
    limits = read_limits(conn)
    last = kb_collab.last_revision_at(conn, [int(row["public_id"]) for row in copies])
    if last is not None and now - last < limits["remote_revision_min_seconds"]:
        return "revision_too_soon"
    used = sum(count for kb_iri, count in kb_collab.remote_revisions_since(conn, now - 86400.0).items() if (host := federation_store.iri_host(kb_iri)) is not None and access.quota_domain(host) == quota)
    if used >= limits["remote_domain_daily_revisions"]:
        return "revision_budget"
    return None


def _revision_conflict(conn: sqlite3.Connection, kb_id: int, *, canonical_url: str | None, content_hash: str, own: set[str]) -> str | None:
    """The duplicate and tombstone checks of a first copy, for the new version of a copy (``own``: the documents of that contribution, which are no conflict). ``contribution_duplicate``, ``contribution_tombstoned``, or None."""
    conditions, params = ["content_hash=?"], [content_hash]
    if canonical_url:
        conditions.append("canonical_url=?")
        params.append(canonical_url)
    for row in conn.execute(f"SELECT id FROM documents WHERE kb_id=? AND ({' OR '.join(conditions)})", (int(kb_id), *params)).fetchall():
        if str(row[0]) not in own:
            return "contribution_duplicate"
    if canonical_url is None and dbm.is_tombstoned(conn, canonical_url=None, content_hash=content_hash, kb_id=int(kb_id)):
        return "contribution_tombstoned"
    return None


def start_remote_revisions(conn: sqlite3.Connection, *, source_kb_iri: str, article: dict[str, Any], source_knowledge_type: str | None = None, now: float | None = None) -> tuple[list[int], str | None]:
    """The origin sent a revision of a document (``Update``, federation design Section 10.2): start the revision of each copy of that document on this server. No approval. No commit: a handler of the inbox journal calls this function. Return the IDs of the new merge jobs, and ``stale_revision`` when the document has copies and each one has a newer version of the origin (else None).

    The rules are those of ``start_revisions``: a contribution with stopped updates and a closed one keep their version; the state stays (a hidden copy stays hidden); the same content makes no revision; the newest version wins. Differences:

    - Only a copy from the knowledge base actor ``source_kb_iri`` changes.
    - The order is the time of the origin (``remote_time``): a copy whose ``remote_updated_at`` is later than this time keeps its version, so an old ``Update`` that comes late changes nothing. The wire time has whole seconds, so a version of the same second as the copy can be newer (the content hash decides if it is new).
    - The copy keeps its first ``canonical_url`` and its credit and root; the content hash is the one that this server computes (``remote_content_hash``). The new version gets the duplicate and tombstone checks of a first copy: a document of K with that address or hash (not a document of the same contribution) closes the revision of that copy.
    - A revision that is closed here keeps its copy until its merge job removes it (``_run_revision``); a contribution in ``failed`` keeps its version until a retry completes its merge.
    """
    from ..federation.knowledge import remote_kbs, vocabulary

    ts = time.time() if now is None else now
    version = remote_time(article)
    html = remote_html(article)
    content_hash = remote_content_hash(html, article)
    remote_kb = remote_kbs.get_by_iri(conn, source_kb_iri)
    source_wv = source_knowledge_type or (remote_kb.knowledge_type if remote_kb is not None else None) or article.get(vocabulary.KNOWLEDGE_TYPE)
    firewall_blocked = bool(remote_kb is not None and remote_kb.firewall_blocked)
    jobs: list[int] = []
    copies = _open_remote_copies(conn, source_kb_iri=source_kb_iri, source_iri=str(article["id"]))
    # The time of the wire form has whole seconds: a version of the same second as the copy can be newer, so only an older time is refused.
    current_copies = [row for row in copies if row["remote_updated_at"] is None or version >= float(row["remote_updated_at"])]
    for row in current_copies:
        kb_id, public_id = int(row["kb_id"]), int(row["public_id"])
        target_wv = worldview.effective_worldview(conn, kb_id)
        incompatible = firewall_blocked and target_wv == "real"
        if not incompatible and source_wv is not None:
            try:
                worldview.check_worldview_firewall(str(source_wv), target_wv, operation="remote_revision")
            except worldview.WorldviewFirewallError:
                incompatible = True
        if incompatible:
            kb_collab.update_contribution(conn, public_id, now=ts, updates_frozen=1)
            _waiting_revision_copies(conn, public_id)
            kb_collab.log_moderation(conn, kb_id=kb_id, actor_account_id=None, action="contribution_stop_updates", target=str(public_id), reason="wrong_knowledge_type", now=ts)
            continue
        kb_collab.update_contribution(conn, public_id, now=ts, remote_updated_at=version)
        current = conn.execute("SELECT content_hash, canonical_url FROM documents WHERE id=? AND kb_id=?", (row["document_id"], kb_id)).fetchone()
        same_as_copy = current is not None and str(current["content_hash"] or "") == content_hash
        queued = None if same_as_copy else next((int(r["id"]) for r in kb_collab.list_revisions(conn, public_id) if r["state"] == "merging" and str(r["content_hash"] or "") == content_hash), None)
        _waiting_revision_copies(conn, public_id, keep=queued)
        if same_as_copy or queued is not None:
            continue
        canonical_url = None if current is None else (current["canonical_url"] or None)
        own = {str(row["document_id"]), *(str(r["document_id"]) for r in kb_collab.list_revisions(conn, public_id))}
        conflict = _revision_conflict(conn, kb_id, canonical_url=canonical_url, content_hash=content_hash, own=own)
        if conflict is not None:
            log.info("revision of contribution %s from another server closed: %s", public_id, conflict)
            continue
        credit, root = row["remote_credit_iri"], str(row["remote_root_iri"] or article["id"])
        new_copy = copy_remote_document(conn, article=article, sanitized_html=html, canonical_url=canonical_url, credit=credit, root=root, target_kb_id=kb_id, hidden=True, now=ts)
        revision = kb_collab.add_revision(conn, contribution_public_id=public_id, previous_document_id=str(row["document_id"]), document_id=new_copy, content_hash=content_hash, now=ts)
        jobs.append(add_merge_job(conn, kb_id=kb_id, contribution=public_id, revision=revision, now=ts))
    return jobs, ("stale_revision" if copies and not current_copies else None)


def origin_removed(conn: sqlite3.Connection, *, source_kb_iri: str, source_iri: str, reason: str, now: float | None = None) -> int:
    """The origin removed a document (``Delete``, federation design Section 10.3, KD1): hide each copy of it on this server at once and put it in the review queue of its knowledge base, with the reason code of the origin. No copy is removed. No commit. Return the number of copies.

    The review queue has a contribution with ``origin_removed_at`` and no ``origin_decided_at``. The reviewers decide: ``set_hidden(hidden=False)`` shows the copy again, ``remove`` removes it. A contribution in ``merging`` gets the mark; its merge job then leaves it hidden.
    """
    if reason not in REASON_CODES:
        raise ContributionError(400, "reason_invalid")
    ts = time.time() if now is None else now
    count = 0
    for row in kb_collab.contributions_of_remote_source(conn, source_iri):
        if row["remote_source_kb_iri"] != source_kb_iri or row["state"] in ("removed", "rejected") or row["origin_removed_at"] is not None:
            continue
        changes: dict[str, Any] = {"origin_removed_at": ts, "origin_removed_reason": reason, "origin_decided_at": None}
        if row["state"] == "visible":
            conn.execute("UPDATE documents SET hidden=1 WHERE id=? AND kb_id=?", (row["document_id"], int(row["kb_id"])))
            changes["state"] = "hidden"
        kb_collab.update_contribution(conn, int(row["public_id"]), now=ts, **changes)
        kb_collab.log_moderation(conn, kb_id=int(row["kb_id"]), actor_account_id=None, action="origin_removed", target=str(row["public_id"]), reason=reason, now=ts)
        count += 1
    return count


def in_origin_review(row: dict[str, Any]) -> bool:
    """True when the contribution waits in the review queue because its origin removed the document (federation design Section 10.3)."""
    return row["origin_removed_at"] is not None and row["origin_decided_at"] is None and row["state"] not in ("removed", "rejected")


# --- fork (Section 9.8) ----------------------------------------------------------------------------------------------


def _columns(conn: sqlite3.Connection, table: str) -> list[str]:
    return [str(r[1]) for r in conn.execute(f"PRAGMA table_info({table})")]


def _mapped_sources(raw: Any, doc_map: dict[str, str]) -> list[str]:
    try:
        sources = json.loads(raw or "[]")
    except (TypeError, ValueError):
        sources = []
    return [doc_map[str(d)] for d in sources if str(d) in doc_map] if isinstance(sources, list) else []


def fork_copy(conn: sqlite3.Connection, data_dir: Path, *, source_kb_id: int, target_kb_id: int, account_id: int, now: float | None = None) -> dict[str, int]:
    """Copy the visible documents of the shared knowledge base ``source_kb_id`` into the new shared knowledge base ``target_kb_id`` with their extractions, entities, relations, embeddings, and FTS rows (design Section 9.8 rules 3 to 6). No LLM call and no new embedding. Commits.

    A document is copied when it is not hidden and its contribution is ``visible``. An entity or a relation is copied when one of its source documents is copied; its sources become the copies. An entity of the fork keeps only the observations and the aliases that the copied documents gave (``extract.decision.Provenance``: the resolution log and the extraction of each copied document), so that a value that only a hidden document gave is not copied; its FTS row then gets the body of these values. Its name, its type, and its embedding are those of the entity of the source. Each copied document gets a contribution with the origin ``fork``, the credit and the root of the source contribution, and the approval at the fork time. The fork gets the embedding model and the themes of its source.

    The order: (1) all rows, in one transaction, then the commit; (2) the files of each copy, with one short transaction for each document (the image paths in its ``meta`` and its body). The write lock of the database is thus not held while files are copied. A failure in step 1 rolls back and leaves nothing. A failure in step 2 deletes the files that this call copied and raises: the rows of the fork are committed then, and the caller deletes the new knowledge base with its rows (a fork that did not complete does not stay). When the process stops in step 2, the documents without their own files still show the image files of their source documents.
    """
    from ..store import themes as themes_store

    ts = time.time() if now is None else now
    source_kb_id, target_kb_id = int(source_kb_id), int(target_kb_id)
    source_wv = worldview.effective_worldview(conn, source_kb_id)
    target_wv = worldview.effective_worldview(conn, target_kb_id)
    _check_firewall(conn, source_worldview=source_wv, target_kb_id=target_kb_id, operation="fork")
    data_dir = Path(data_dir)
    doc_map: dict[str, str] = {}
    for origin in kb_collab.list_contributions(conn, source_kb_id, state="visible"):
        document_id = origin["document_id"]
        if not document_id or conn.execute("SELECT 1 FROM documents WHERE id=? AND kb_id=? AND hidden=0", (document_id, source_kb_id)).fetchone() is None:
            continue
        try:
            copy_id = copy_document(conn, source_document_id=str(document_id), source_kb_id=source_kb_id, target_kb_id=target_kb_id, hidden=False)
        except ContributionError:
            continue  # a document with no extraction has no graph to copy
        doc_map[str(document_id)] = copy_id
        kb_collab.add_contribution(
            conn, kb_id=target_kb_id, document_id=copy_id, origin="fork", state="visible", contributor_account_id=origin["contributor_account_id"], curator_account_id=account_id,
            source_kb_id=source_kb_id, source_document_id=str(document_id), root_kb_id=origin["root_kb_id"], root_document_id=origin["root_document_id"],
            approved_at=ts, approved_by_account_id=account_id, now=ts,
            # A copy of a document of another server keeps its origin, its root, and its credit in the fork, so that it gets the revisions and the removal of the origin (federation design Section 10.1).
            remote=None if not origin["remote_source_iri"] else {"source_kb_iri": origin["remote_source_kb_iri"], "source_iri": origin["remote_source_iri"], "root_iri": origin["remote_root_iri"], "credit_iri": origin["remote_credit_iri"]},
        )

    entity_columns = _columns(conn, "entities")
    entity_map: dict[str, str] = {}
    kept_obs_by_entity: dict[str, set[str]] = {}
    # What each copied document gave to each entity of S (its resolution log and its extraction). An entity of the fork keeps only these observations and aliases: a value that only a hidden document gave is not copied (Section 9.8 rule 5).
    provenance = Provenance(conn, source_kb_id)
    for row in conn.execute(f"SELECT {', '.join(entity_columns)} FROM entities WHERE kb_id=?", (source_kb_id,)).fetchall():
        values = dict(zip(entity_columns, tuple(row)))
        sources = _mapped_sources(values["sources"], doc_map)
        if not sources:
            continue
        copy_id = new_id("ent")
        entity_map[str(values["id"])] = copy_id
        observations, aliases = _json_strings(values["observations"]), _json_strings(values["aliases"])
        given_observations, given_aliases = _given_by_copies(provenance, str(values["id"]), values["sources"], doc_map)
        kept_observations = [o for o in observations if o in given_observations]
        kept_obs_by_entity[copy_id] = set(kept_observations)
        kept_aliases = [a for a in aliases if a in given_aliases]
        if target_wv == "fictional":
            try:
                ent_props = json.loads(values.get("props") or "{}")
            except (TypeError, ValueError):
                ent_props = {}
            if not isinstance(ent_props, dict):
                ent_props = {}
            if _ENTITY_SAME_AS in ent_props or _ENTITY_BASED_ON in ent_props:
                raw_based_on = ent_props.get(_ENTITY_BASED_ON)
                raw_same_as = ent_props.get(_ENTITY_SAME_AS)
                migrated = authority_ids([*(raw_based_on if isinstance(raw_based_on, list) else []), *(raw_same_as if isinstance(raw_same_as, list) else [])])
                ent_props.pop(_ENTITY_SAME_AS, None)
                if migrated:
                    ent_props[_ENTITY_BASED_ON] = migrated
                else:
                    ent_props.pop(_ENTITY_BASED_ON, None)
                values["props"] = json.dumps(ent_props, ensure_ascii=False)
        values.update({"id": copy_id, "kb_id": target_kb_id, "sources": json.dumps(sources), "observations": json.dumps(kept_observations, ensure_ascii=False), "aliases": json.dumps(kept_aliases, ensure_ascii=False)})
        conn.execute(f"INSERT INTO entities ({', '.join(entity_columns)}) VALUES ({', '.join('?' for _ in entity_columns)})", tuple(values[c] for c in entity_columns))
        if (kept_observations, kept_aliases) == (observations, aliases):
            conn.execute("INSERT INTO entities_fts (entity_id, name, body) SELECT ?, name, body FROM entities_fts WHERE entity_id=?", (copy_id, str(row["id"])))
        else:
            conn.execute("INSERT INTO entities_fts (entity_id, name, body) VALUES (?, ?, ?)", (copy_id, values["name"], _fts_body(str(values["name"]), kept_aliases, kept_observations)))
        if "space_id" in _columns(conn, "embeddings"):
            conn.execute(
                "INSERT OR REPLACE INTO embeddings (owner_id, kb_id, space_id, dim, vector, model, updated_at) SELECT ?, ?, space_id, dim, vector, model, updated_at FROM embeddings WHERE owner_id=? AND kb_id=?",
                (copy_id, target_kb_id, str(row["id"]), source_kb_id),
            )
        else:
            conn.execute(
                "INSERT INTO embeddings (owner_id, kb_id, dim, vector, model, updated_at) SELECT ?, ?, dim, vector, model, updated_at FROM embeddings WHERE owner_id=? AND kb_id=?",
                (copy_id, target_kb_id, str(row["id"]), source_kb_id),
            )

    relation_columns = _columns(conn, "relations")
    relations = 0
    copied_rel_triples: set[tuple[str, str, str]] = set()
    for row in conn.execute(f"SELECT {', '.join(relation_columns)} FROM relations WHERE kb_id=?", (source_kb_id,)).fetchall():
        values = dict(zip(relation_columns, tuple(row)))
        if values.get("superseded_at") is not None:
            continue
        source_id, target_id = entity_map.get(str(values["source_id"])), entity_map.get(str(values["target_id"]))
        sources = _mapped_sources(values["sources"], doc_map)
        if source_id is None or target_id is None or not sources:
            continue
        values.update({"id": new_id("rel"), "kb_id": target_kb_id, "source_id": source_id, "target_id": target_id, "sources": json.dumps(sources)})
        conn.execute(f"INSERT INTO relations ({', '.join(relation_columns)}) VALUES ({', '.join('?' for _ in relation_columns)})", tuple(values[c] for c in relation_columns))
        copied_rel_triples.add((source_id, str(values["type"]), target_id))
        relations += 1

    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='propositions' LIMIT 1").fetchone() is not None:
        copied_ext_by_doc: dict[str, int] = {}
        for new_doc_id in doc_map.values():
            ext_row = conn.execute("SELECT id FROM extractions WHERE document_id=? AND kb_id=? ORDER BY id DESC LIMIT 1", (new_doc_id, target_kb_id)).fetchone()
            if ext_row is not None:
                copied_ext_by_doc[new_doc_id] = int(ext_row["id"])
        source_rel_triples_with_props: set[tuple[str, str, str]] = set()
        copied_rel_triples_with_props: set[tuple[str, str, str]] = set()
        for prop_row in conn.execute("SELECT * FROM propositions WHERE kb_id=? AND superseded_at IS NULL ORDER BY recorded_at ASC, id ASC", (source_kb_id,)).fetchall():
            new_subj = entity_map.get(str(prop_row["subject_entity_id"]))
            if new_subj is None:
                continue
            old_obj = prop_row["object_entity_id"]
            new_obj = entity_map.get(str(old_obj)) if old_obj is not None else None
            if old_obj is not None and new_obj is None:
                continue
            is_rel_prop = new_obj is not None and str(prop_row["predicate"]) != "observation"
            if is_rel_prop:
                assert new_obj is not None
                source_rel_triples_with_props.add((new_subj, str(prop_row["predicate"]), new_obj))
            ev_rows = conn.execute("SELECT * FROM proposition_evidence WHERE proposition_id=? AND kb_id=? ORDER BY id ASC", (prop_row["id"], source_kb_id)).fetchall()
            kept_ev: list[sqlite3.Row] = []
            if ev_rows:
                for evr in ev_rows:
                    ev_doc = evr["document_id"]
                    if ev_doc is not None and str(ev_doc) in doc_map:
                        kept_ev.append(evr)
                if not kept_ev:
                    continue
            elif old_obj is None and prop_row["predicate"] == "observation":
                if str(prop_row["literal_text"] or "") not in kept_obs_by_entity.get(new_subj, set()):
                    continue
            elif new_obj is not None and (new_subj, str(prop_row["predicate"]), new_obj) not in copied_rel_triples:
                continue
            new_prop = dbm.upsert_proposition(
                conn,
                kb_id=target_kb_id,
                subject_entity_id=new_subj,
                predicate=str(prop_row["predicate"]),
                object_entity_id=new_obj,
                literal_text=prop_row["literal_text"],
                origin=str(prop_row["origin"]),
                rule_id=prop_row["rule_id"],
                provisional=bool(prop_row["provisional"]),
                confidence=float(prop_row["confidence"]),
                valid_from=prop_row["valid_from"],
                valid_to=prop_row["valid_to"],
                recorded_at=float(prop_row["recorded_at"]),
                commit=False,
            )
            if is_rel_prop:
                assert new_obj is not None
                copied_rel_triples_with_props.add((new_subj, str(prop_row["predicate"]), new_obj))
            for evr in kept_ev:
                mapped_doc = doc_map[str(evr["document_id"])]
                dbm.add_proposition_evidence(
                    conn,
                    proposition_id=str(new_prop["id"]),
                    kb_id=target_kb_id,
                    document_id=mapped_doc,
                    extraction_id=copied_ext_by_doc.get(mapped_doc),
                    quote=evr["quote"],
                    span_start=evr["span_start"],
                    span_end=evr["span_end"],
                    recorded_at=float(evr["recorded_at"]),
                    commit=False,
                )
        _, pruned_rels = dbm._prune_invalidated_rule_inferred(conn, kb_id=target_kb_id)
        relations = max(0, relations - int(pruned_rels or 0))
        copied_rel_triples_with_props = {
            (str(r[0]), str(r[1]), str(r[2]))
            for r in conn.execute("SELECT DISTINCT subject_entity_id, predicate, object_entity_id FROM propositions WHERE kb_id=? AND superseded_at IS NULL AND object_entity_id IS NOT NULL AND predicate != 'observation'", (target_kb_id,)).fetchall()
        }
        tbox_inference.detect_and_tag_contradictions(conn, kb_id=target_kb_id, dry_run=False, commit=False)
        for src_id, rel_type, tgt_id in copied_rel_triples:
            if (src_id, rel_type, tgt_id) in copied_rel_triples_with_props:
                dbm._sync_relation_from_active_propositions(conn, target_kb_id, src_id, rel_type, tgt_id)
                rel_synced = conn.execute("SELECT id, props, valid_from, valid_to FROM relations WHERE kb_id=? AND type=? AND source_id=? AND target_id=?", (target_kb_id, rel_type, src_id, tgt_id)).fetchone()
                if rel_synced is not None:
                    try:
                        rel_props = json.loads(rel_synced["props"] or "{}")
                    except (TypeError, ValueError):
                        rel_props = {}
                    if isinstance(rel_props, dict) and any(k in rel_props for k in ("valid_from", "valid_to", "valid_at", "invalid_at")):
                        synced_vf = rel_synced["valid_from"]
                        synced_vt = rel_synced["valid_to"]
                        updated_props = dict(rel_props)
                        if synced_vf is None:
                            updated_props.pop("valid_from", None)
                            updated_props.pop("valid_at", None)
                        else:
                            if "valid_from" in updated_props or "valid_at" in updated_props:
                                updated_props["valid_from"] = synced_vf
                            if "valid_at" in updated_props and try_normalize_utc_instant(updated_props["valid_at"]) != synced_vf:
                                updated_props.pop("valid_at", None)
                        if synced_vt is None:
                            updated_props.pop("valid_to", None)
                            updated_props.pop("invalid_at", None)
                        else:
                            if "valid_to" in updated_props or "invalid_at" in updated_props:
                                updated_props["valid_to"] = synced_vt
                            if "invalid_at" in updated_props and try_normalize_utc_instant(updated_props["invalid_at"]) != synced_vt:
                                updated_props.pop("invalid_at", None)
                        if updated_props != rel_props:
                            conn.execute("UPDATE relations SET props=? WHERE id=? AND kb_id=?", (json.dumps(updated_props, ensure_ascii=False), str(rel_synced["id"]), target_kb_id))
            elif (src_id, rel_type, tgt_id) in source_rel_triples_with_props:
                deleted = conn.execute("DELETE FROM relations WHERE kb_id=? AND type=? AND source_id=? AND target_id=?", (target_kb_id, rel_type, src_id, tgt_id)).rowcount
                relations = max(0, relations - int(deleted or 0))

    # The log of the entity decisions of each copy points to the entities of the fork, so that a later purge of the copy can undo them. One walk of each log with the ID map: each string that is the ID of a copied entity (a value or a key, in each field of ``ResolutionDecision``) becomes the ID of its copy.
    for document_id, copy_id in doc_map.items():
        row = conn.execute("SELECT meta FROM documents WHERE id=? AND kb_id=?", (document_id, source_kb_id)).fetchone()
        try:
            source_meta = json.loads(row["meta"] or "{}")
        except (TypeError, ValueError):
            continue
        log_rows = source_meta.get("resolution_log") if isinstance(source_meta, dict) else None
        if not isinstance(log_rows, list) or not log_rows:
            continue
        copy = conn.execute("SELECT meta FROM documents WHERE id=? AND kb_id=?", (copy_id, target_kb_id)).fetchone()
        meta = json.loads(copy["meta"] or "{}")
        meta["resolution_log"] = _remap_ids(log_rows, entity_map)
        conn.execute("UPDATE documents SET meta=? WHERE id=? AND kb_id=?", (json.dumps(meta, ensure_ascii=False), copy_id, target_kb_id))

    conn.execute(
        "UPDATE knowledge_bases SET embed_provider=(SELECT embed_provider FROM knowledge_bases WHERE id=?), embed_model=(SELECT embed_model FROM knowledge_bases WHERE id=?), forked_from_kb_id=?, forked_at=? WHERE id=?",
        (source_kb_id, source_kb_id, source_kb_id, ts, target_kb_id),
    )
    for theme_id in themes_store.themes_of_kb(conn, source_kb_id):
        theme = themes_store.get_theme(conn, int(theme_id))
        if theme is not None and theme["knowledge_type"] == target_wv:
            themes_store.add_theme_member(conn, theme_id=theme_id, kb_id=target_kb_id, source="fork", now=ts)
    conn.commit()

    # Step 2: the files, after the commit of the rows.
    try:
        for document_id, copy_id in doc_map.items():
            copy_document_files(conn, data_dir, source_document_id=document_id, target_document_id=copy_id, kb_id=target_kb_id)
            conn.commit()
    except Exception:
        conn.rollback()
        for copy_id in doc_map.values():
            _delete_copy_files(data_dir, copy_id)
        raise
    return {"documents": len(doc_map), "entities": len(entity_map), "relations": relations}


def _json_strings(raw: Any) -> list[str]:
    try:
        value = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return []
    return [v for v in value if isinstance(v, str)] if isinstance(value, list) else []


def _given_by_copies(provenance: Provenance, entity_id: str, raw_sources: Any, doc_map: dict[str, str]) -> tuple[set[str], set[str]]:
    """The observations and the aliases that the copied documents among the sources of one entity of S gave to it. A copied document whose log or extraction does not tell it gives nothing."""
    observations: set[str] = set()
    aliases: set[str] = set()
    for document_id in _json_strings(raw_sources):
        if document_id not in doc_map:
            continue
        found = (provenance.given(document_id) or {}).get(entity_id)
        if found is not None:
            observations |= found[0]
            aliases |= found[1]
    return observations, aliases


def _fts_body(name: str, aliases: list[str], observations: list[str]) -> str:
    """The body of the FTS row of an entity: the same text as ``store.db.upsert_entity`` writes."""
    from ..retrieval.tokenizer import get_search_tokenizer

    tokenizer = get_search_tokenizer()
    tokenizer.add_user_words([name, *aliases])
    raw_body = " \n".join(observations) + " " + " ".join(aliases)
    tokens = tokenizer.extract_search_tokens(f"{name} {raw_body}")
    return f"{raw_body}\n{' '.join(tokens)}" if tokens else raw_body


def _remap_ids(value: Any, id_map: dict[str, str]) -> Any:
    """A copy of a JSON value where each string that is a key of ``id_map`` (as a value or as a key of an object) is replaced."""
    if isinstance(value, str):
        return id_map.get(value, value)
    if isinstance(value, list):
        return [_remap_ids(item, id_map) for item in value]
    if isinstance(value, dict):
        return {id_map.get(key, key): _remap_ids(item, id_map) for key, item in value.items()}
    return value


def _delete_copy_files(data_dir: Path, document_id: str) -> None:
    """Delete the files of one copy (the names that ``copy_document_files`` writes). A file that is not there is no error."""
    data_dir = Path(data_dir)
    images = data_dir / "images"
    paths = list(images.glob(f"{document_id}_*")) if images.is_dir() else []
    paths += [data_dir / "raw" / "artifacts" / f"{document_id}{suffix}" for suffix in (".txt.zst", ".txt.gz")]
    for path in paths:
        if path.is_file():
            path.unlink()
    attachments = data_dir / "raw" / "attachments" / document_id
    if attachments.is_dir():
        shutil.rmtree(attachments)


def direct_mode(conn: sqlite3.Connection, *, kb_id: int, account_id: int, is_reviewer: bool, is_admin: bool, now: float | None = None) -> tuple[bool, bool]:
    """How a direct contribution of the account enters K: ``(approved, pending)`` (design Sections 6.2 rule 2 and 8.6).

    With the reputation ``low`` each contribution waits for approval, also the one of a collaborator or a moderator; the pending limit of the level applies (409 ``pending_limit``). Else a member contributes directly, and a reviewer needs no approval. The admin has no reputation rule.
    """
    from . import reputation

    if is_admin:
        return True, False
    level = reputation.level(conn, account_id, now=now)
    if not reputation.needs_approval(level):
        return is_reviewer, False
    limit = reputation.pending_limit(reputation.read_settings(conn), level)
    if kb_collab.pending_count(conn, kb_id=kb_id, account_id=account_id) >= limit:
        raise ContributionError(409, "pending_limit", limit=limit)
    return False, True
