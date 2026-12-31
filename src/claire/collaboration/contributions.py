"""Contributions to a shared knowledge base (SHARED_KNOWLEDGE_BASES_AND_THEMES_DESIGN.md Sections 9.1, 9.4 to 9.6; unit CT-4).

A contribution is a copy of a document of a personal knowledge base in a shared knowledge base K. The copy has its own document ID, its own files, and its own graph in K.

- ``contribute_direct`` copies the document row and its latest extraction and adds the contribution and its merge job, in one transaction.
- ``run_merge_job`` builds the graph of K from the copied extraction. It makes no LLM call (CT24): there is no new extraction, no judge of same entities, and no judge of relations. Embeddings use the fixed embedding model of K and the provider of the server.
- The review actions (Section 9.6), the withdrawal (Section 9.4), and the revisions (Section 9.5) are the other functions of this module.
- Each copy applies the firewall of KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 9 to the stored extraction (``transfer_content``): the copy stores the extraction that passed, thus a later transfer from K reads only that.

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
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from . import worldview
from .worldview import Worldview
from ..core import ids
from ..extract.decision import EXTRACTED_NAME_KEY, Provenance
from ..extract.provider import ExtractionResult
from ..extract.resolver import _call_provider_embed, resolve_or_create
from ..ontology.base import Entity, Relation, new_id
from ..ontology.registry import classify_entity_type, classify_relation_type
from ..ontology.tbox import get_tbox
from ..store import db as dbm
from ..store import document_merge
from ..store import inference as tbox_inference
from ..store import kb_cases
from ..store import kb_collab
from ..store.temporal import TemporalValidationError, try_normalize_utc_instant, validate_temporal_interval
from ..store.vectors import EmbeddingModelMismatch, is_kb_active_space_eos, kb_embed_pin, make_vector_store, read_embed_pin, resolve_embed_identity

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


def _firewall_refusal(exc: worldview.WorldviewFirewallError) -> ContributionError:
    """The ``ContributionError`` of a refusal of the firewall, with the status of the firewall error. A detail without a value (a personal knowledge base has no knowledge type) is not in ``extra``."""
    return ContributionError(exc.status_code, exc.code, **{key: value for key, value in exc.to_details().items() if value})


def _knowledge_type(conn: sqlite3.Connection, kb_id: int, *, operation: str) -> Worldview | None:
    """``worldview.kb_knowledge_type`` for a transfer. A shared knowledge base without a valid knowledge type fails closed: ``ContributionError(403, "worldview_firewall_blocked")``."""
    try:
        return worldview.kb_knowledge_type(conn, int(kb_id))
    except ValueError as exc:
        raise ContributionError(403, "worldview_firewall_blocked", operation=operation) from exc


def _check_shared_transfer(source_type: str | None, target_type: str | None, *, operation: str) -> None:
    """The rule between two shared knowledge bases (design Section 9, rows 3 and 4) as a ``ContributionError``. A value that is not a knowledge type fails closed (``worldview.check_shared_transfer``)."""
    try:
        worldview.check_shared_transfer(source_type, target_type, operation=operation)
    except worldview.WorldviewFirewallError as exc:
        raise _firewall_refusal(exc) from exc


# --- the firewall as a projection (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 9) --------------------------------------

# The codes of a refusal of a transfer: the projection (design Section 9, row 1) and the rule between two shared knowledge bases (rows 3 and 4).
TRANSFER_REFUSALS = (worldview.REFUSAL_UNJUDGED, worldview.REFUSAL_NO_REAL_STATEMENT, "worldview_firewall_blocked")
REFUSAL_NO_FICTIONAL_STATEMENT = "worldview_no_fictional_statement"


def check_onestop_target_worldview(conn: sqlite3.Connection, *, source_kb_id: int, source_document_id: str, target_kb_id: int) -> None:
    """Block automatic one-stop contribution from a personal KB to a fictional shared KB when the document has unjudged units or zero fictional statements."""
    source_type = _knowledge_type(conn, int(source_kb_id), operation="onestop_contribute")
    target_type = _knowledge_type(conn, int(target_kb_id), operation="onestop_contribute")
    if not (source_type is None and target_type == "fictional"):
        return
    content = _parsed_content(_latest_extraction(conn, source_document_id, int(source_kb_id))["raw_response"])
    entities = _list_items(content.get("entities"))
    relations = _list_items(content.get("relations"))
    if any(worldview._unit_worldview(u) is None for u in (*entities, *relations)):
        raise ContributionError(403, worldview.REFUSAL_UNJUDGED, target_worldview="fictional", operation="onestop_contribute")
    fictional_units = (
        sum(1 for e in entities if worldview._unit_worldview(e) == "fictional")
        + sum(len(_list_items(e.get("fictional_observations"))) for e in entities if isinstance(e, Mapping))
        + sum(1 for r in relations if worldview._unit_worldview(r) == "fictional")
    )
    if fictional_units == 0:
        raise ContributionError(403, REFUSAL_NO_FICTIONAL_STATEMENT, target_worldview="fictional", operation="onestop_contribute")


@dataclass(frozen=True, slots=True)
class TransferredContent:
    """The stored extraction that a copy in the target knowledge base gets, and the counts of the statements (observations and relations) that the transfer kept and dropped. ``dropped_statements`` is 0 when no projection ran."""

    content: dict[str, Any]
    kept_statements: int
    dropped_statements: int


@dataclass(frozen=True, slots=True)
class CopiedDocument:
    """The result of ``copy_document``: the ID of the copy and the counts of ``TransferredContent``."""

    document_id: str
    kept_statements: int
    dropped_statements: int


def _list_items(value: Any) -> list[Any]:
    return list(value) if isinstance(value, list) else []


def statement_count(content: Mapping[str, Any]) -> int:
    """The count of the statements of a stored extraction: the observations of the two lists of each entity, and the relations."""
    entities = [e for e in _list_items(content.get("entities")) if isinstance(e, Mapping)]
    return sum(len(_list_items(e.get("observations"))) + len(_list_items(e.get("fictional_observations"))) for e in entities) + len(_list_items(content.get("relations")))


def transfer_content(content: Mapping[str, Any], *, source_type: Worldview | None, target_type: Worldview | None, operation: str) -> TransferredContent:
    """Apply the firewall of design Section 9 to the stored extraction of one document that goes from a knowledge base of the knowledge type ``source_type`` to one of ``target_type``. ``None`` is a personal knowledge base (it has no knowledge type). The input does not change.

    - personal -> shared ``real``: the projection (``worldview.project_extraction_for_real``). A refusal raises ``WorldviewFirewallError`` with the code ``worldview_unjudged`` or ``worldview_no_real_statement``.
    - personal -> shared ``fictional``: each unit passes, also a unit that is not judged.
    - shared -> shared: ``worldview.check_shared_transfer`` (``fictional -> real`` raises ``worldview_firewall_blocked``); no projection.
    - shared -> personal: each unit that is not judged takes ``source_type`` (``worldview.stamp_unjudged_units``).
    - personal -> personal: each unit passes with its own judgement; neither side has a knowledge type.

    A target or a source that is not ``None`` and not a knowledge type raises ``worldview_firewall_blocked`` (fail closed).
    """
    for kind in (source_type, target_type):
        if kind is not None and kind not in worldview.WORLDVIEWS:
            raise worldview.WorldviewFirewallError("worldview_firewall_blocked", source_worldview=str(source_type or ""), target_worldview=str(target_type or ""), operation=operation, message=f"invalid knowledge type in a transfer: {source_type!r} -> {target_type!r}")
    if source_type is None and target_type == "real":
        projected = worldview.project_extraction_for_real(content)
        if projected.refusal is not None:
            raise worldview.WorldviewFirewallError(projected.refusal, target_worldview="real", operation=operation, message=f"the projection for a real knowledge base refused the document: {projected.refusal}")
        assert projected.content is not None  # ``ProjectionResult``: no content exactly when there is a refusal
        return TransferredContent(content=projected.content, kept_statements=projected.kept_statements, dropped_statements=projected.dropped_statements)
    if source_type is not None and target_type is not None:
        worldview.check_shared_transfer(source_type, target_type, operation=operation)
        out = dict(content)
    elif source_type is not None:
        out = worldview.stamp_unjudged_units(content, source_type)
    else:
        out = dict(content)
    return TransferredContent(content=out, kept_statements=statement_count(out), dropped_statements=0)


def _parsed_content(raw_response: Any) -> dict[str, Any]:
    """The stored extraction as plain dicts, without personal cross-layer bridges. ``ContributionError(409, "extraction_unreadable")`` when it is not a JSON object: the firewall cannot read its units."""
    try:
        data = json.loads(str(raw_response))
    except ValueError as exc:
        raise ContributionError(409, "extraction_unreadable") from exc
    if not isinstance(data, dict):
        raise ContributionError(409, "extraction_unreadable")
    return strip_cross_layer_bridges(data)


def _latest_extraction(conn: sqlite3.Connection, document_id: str, kb_id: int) -> sqlite3.Row:
    """The latest ``extractions`` row of a document. ``ContributionError(409, "document_not_extracted")`` when there is none or it is empty."""
    row = conn.execute("SELECT provider, model, prompt_version, raw_response FROM extractions WHERE document_id=? AND kb_id=? ORDER BY id DESC LIMIT 1", (document_id, int(kb_id))).fetchone()
    if row is None or not str(row["raw_response"] or "").strip():
        raise ContributionError(409, "document_not_extracted")
    return row


def _transferred(content: Mapping[str, Any], *, source_type: Worldview | None, target_type: Worldview | None, operation: str) -> TransferredContent:
    try:
        return transfer_content(content, source_type=source_type, target_type=target_type, operation=operation)
    except worldview.WorldviewFirewallError as exc:
        raise _firewall_refusal(exc) from exc


def transfer_preview(conn: sqlite3.Connection, *, source_kb_id: int, source_document_id: str, target_type: Worldview | None) -> dict[str, Any]:
    """What a transfer of one document to a knowledge base of the knowledge type ``target_type`` gives, without a write (design Section 9: a view shows it before the user confirms): ``{"refusal", "kept_statements", "dropped_statements", "projected_from_mixed", "requires_text_review"}``. ``refusal`` is None or one of ``TRANSFER_REFUSALS``; with a refusal the counts are 0 and the boolean flags are False.

    ``ContributionError`` (``document_not_extracted``, ``extraction_unreadable``) when the document has no readable extraction.
    """
    content = _parsed_content(_latest_extraction(conn, source_document_id, int(source_kb_id))["raw_response"])
    try:
        result = transfer_content(content, source_type=_knowledge_type(conn, int(source_kb_id), operation="preview"), target_type=target_type, operation="preview")
    except worldview.WorldviewFirewallError as exc:
        return {"refusal": exc.code, "kept_statements": 0, "dropped_statements": 0, "projected_from_mixed": False, "requires_text_review": False}
    except ContributionError as exc:  # a source without a valid knowledge type (``_knowledge_type``)
        return {"refusal": exc.code, "kept_statements": 0, "dropped_statements": 0, "projected_from_mixed": False, "requires_text_review": False}
    projected_from_mixed = bool(result.dropped_statements > 0)
    return {
        "refusal": None,
        "kept_statements": result.kept_statements,
        "dropped_statements": result.dropped_statements,
        "projected_from_mixed": projected_from_mixed,
        "requires_text_review": projected_from_mixed,
    }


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


def _document_columns(conn: sqlite3.Connection) -> list[str]:
    return [str(r[1]) for r in conn.execute("PRAGMA table_info(documents)")]


def copy_document(conn: sqlite3.Connection, *, source_document_id: str, source_kb_id: int, target_kb_id: int, hidden: bool, operation: str = "copy") -> CopiedDocument:
    """Copy one ``documents`` row and its latest ``extractions`` row into ``target_kb_id`` with a new document ID. No graph, no files, no commit.

    The copied extraction is the result of ``transfer_content`` for the knowledge types of the two knowledge bases, without personal cross-layer bridges: the copy in a ``real`` shared knowledge base stores the projected extraction (design Section 9). ``operation`` names the transfer in the details of a refusal.
    ``ContributionError(409, "document_not_extracted")`` when the source has no extraction; ``ContributionError(409, "extraction_unreadable")`` when its extraction is not a JSON object; ``ContributionError(403, code)`` with a code of ``TRANSFER_REFUSALS`` when the firewall refuses the document.
    """
    columns = _document_columns(conn)
    row = conn.execute(f"SELECT {', '.join(columns)} FROM documents WHERE id=? AND kb_id=?", (source_document_id, int(source_kb_id))).fetchone()
    if row is None:
        raise ContributionError(404, "document_not_found")
    values = dict(zip(columns, tuple(row)))
    if str(values.get("extraction_status") or "extracted") != "extracted":
        raise ContributionError(409, "document_not_extracted")
    extraction = _latest_extraction(conn, source_document_id, int(source_kb_id))
    transferred = _transferred(
        _parsed_content(extraction["raw_response"]),
        source_type=_knowledge_type(conn, int(source_kb_id), operation=operation),
        target_type=_knowledge_type(conn, int(target_kb_id), operation=operation),
        operation=operation,
    )
    target_id = new_id("doc")
    try:
        meta = json.loads(values.get("meta") or "{}")
    except (TypeError, ValueError):
        meta = {}
    if not isinstance(meta, dict):
        meta = {}
    for key in _SOURCE_ONLY_META:
        meta.pop(key, None)
    if transferred.dropped_statements > 0:
        meta["worldview_projection"] = {
            "projected": True,
            "kept_statements": transferred.kept_statements,
            "dropped_statements": transferred.dropped_statements,
            "requires_text_review": True,
        }
    else:
        meta.pop("worldview_projection", None)
    values.update(_COPY_OVERRIDES)
    values.update({"id": target_id, "kb_id": int(target_kb_id), "hidden": 1 if hidden else 0, "meta": json.dumps(meta, ensure_ascii=False)})
    conn.execute(f"INSERT INTO documents ({', '.join(columns)}) VALUES ({', '.join('?' for _ in columns)})", tuple(values[c] for c in columns))
    from ..store import permalinks

    permalinks.ensure_document(conn, target_id, int(target_kb_id))
    conn.execute(
        "INSERT INTO extractions (kb_id, document_id, provider, model, prompt_version, raw_response, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (int(target_kb_id), target_id, extraction["provider"], extraction["model"], extraction["prompt_version"], json.dumps(transferred.content, ensure_ascii=False), time.time()),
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
    return CopiedDocument(document_id=target_id, kept_statements=transferred.kept_statements, dropped_statements=transferred.dropped_statements)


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
    case_id: str | int | None = None,
) -> dict[str, Any]:
    """Copy a document of the personal knowledge base ``source_kb_id`` into the shared knowledge base ``kb_id`` as a direct contribution, with its merge job (design Section 9.1 steps 1 and 2). One transaction; the caller commits.

    ``approved``: the contributor is a reviewer of K, so the contribution needs no approval (Section 6.2 rule 2). Else ``approved_at`` stays NULL and the contributor can withdraw (CT7).
    The checks of the capability, the scope, and the state of K are of the caller (``kb_access.decide``).
    ``pending`` (a contribution to a theme by an account that is not a reviewer of K, Section 9.2 rule 5): the copy stays hidden, the state is ``pending``, and no merge job starts until a reviewer approves.
    The result is the contribution row with two more keys, ``kept_statements`` and ``dropped_statements``: the counts of the firewall of the copy (``copy_document``; KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 9).
    """
    if pending and approved:
        raise ValueError("a pending contribution is not approved")
    case_public_id: int | None = None
    if case_id is not None:
        try:
            case_public_id = ids.parse_public_id(case_id)
        except ValueError as exc:
            raise ContributionError(404, "case_not_found") from exc
        case_row = kb_cases.get_case_by_public_id(conn, case_public_id, kb_id=int(kb_id))
        if case_row is None:
            raise ContributionError(404, "case_not_found")
        if case_row["status"] == "archived":
            raise ContributionError(409, "case_archived")
    ts = time.time() if now is None else now
    return _add_copy(
        conn, kb_id=kb_id, source_kb_id=source_kb_id, source_document_id=source_document_id, origin=origin, contributor_account_id=contributor_account_id, curator_account_id=None,
        root_kb_id=source_kb_id, root_document_id=source_document_id, approved_by_account_id=contributor_account_id if approved else None, pending=pending, submission_item_id=submission_item_id, case_public_id=case_public_id, ts=ts,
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
    case_public_id: int | None = None,
) -> dict[str, Any]:
    """The common part of a direct contribution, a contribution to a theme, and a curation: the rule between two shared knowledge bases, the duplicate and tombstone checks, the hidden copy (with the projection of design Section 9), the contribution, and its merge job (not for a pending one).

    Return the contribution row with the counts ``kept_statements`` and ``dropped_statements`` of the copy.
    """
    source = conn.execute("SELECT canonical_url, content_hash FROM documents WHERE id=? AND kb_id=?", (source_document_id, int(source_kb_id))).fetchone()
    if source is None:
        raise ContributionError(404, "document_not_found")
    operation = "curate" if origin == "curation" else "contribute"
    source_type = _knowledge_type(conn, int(source_kb_id), operation=operation)
    if source_type is not None:
        # A shared source: the rule between two shared knowledge bases comes first, as before. A personal source has no knowledge type; the projection of its document runs in the copy.
        _check_shared_transfer(source_type, _knowledge_type(conn, int(kb_id), operation=operation), operation=operation)
    check_new_source(conn, kb_id, canonical_url=source["canonical_url"], content_hash=source["content_hash"])
    # The copy is hidden until the merge job completes: a document without a graph is not a visible contribution.
    copied = copy_document(conn, source_document_id=source_document_id, source_kb_id=source_kb_id, target_kb_id=kb_id, hidden=True, operation=operation)
    target_type = _knowledge_type(conn, int(kb_id), operation=operation)
    if not pending and approved_by_account_id is None and origin != "curation" and target_type == "real" and copied.dropped_statements > 0:
        # A non-reviewer submitting a projected document to a real shared KB must wait for moderation review so moderators verify summary/detail do not leak fictional narrative.
        if contributor_account_id is not None:
            from . import reputation

            level = reputation.level(conn, int(contributor_account_id), now=ts)
            limit = reputation.pending_limit(reputation.read_settings(conn), level)
            if kb_collab.pending_count(conn, kb_id=kb_id, account_id=int(contributor_account_id)) >= limit:
                raise ContributionError(409, "pending_limit", limit=limit)
        pending = True
    target_id = copied.document_id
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
    if case_public_id is not None:
        conn.execute("UPDATE kb_contributions SET case_public_id=? WHERE public_id=?", (int(case_public_id), public_id))
    if not pending:
        add_merge_job(conn, kb_id=kb_id, contribution=public_id, now=ts)
    contribution = kb_collab.get_contribution(conn, public_id)
    assert contribution is not None
    return {**contribution, "case_public_id": case_public_id, "kept_statements": copied.kept_statements, "dropped_statements": copied.dropped_statements}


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


def _units_with_checked_worldview(units: Any) -> Any:
    """A copy of a list of units (entities or relations) of a stored extraction in which a ``worldview`` that is not one of the two worldviews is None (not judged), as ``worldview.project_extraction_for_real`` reads it. A value that is not a list, and an entry that is not a mapping, do not change."""
    if not isinstance(units, list):
        return units
    return [{**unit, "worldview": None} if isinstance(unit, dict) and "worldview" in unit and unit["worldview"] not in worldview.WORLDVIEWS else unit for unit in units]


def _parse_extraction_with_raw(raw_response: str) -> tuple[ExtractionResult, list[dict[str, Any]], list[dict[str, Any]]]:
    """Read a stored extraction (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 5). A new extraction has ``worldview`` on each entity and relation and ``fictional_observations`` on each entity; an extraction from before `extract-v15` has none of them, and each of its units is not judged (None)."""
    try:
        data = json.loads(raw_response)
    except ValueError as exc:
        raise ContributionError(409, "extraction_unreadable") from exc
    if not isinstance(data, dict):
        raise ContributionError(409, "extraction_unreadable")
    data = strip_cross_layer_bridges(data)
    data = {**data, **{key: _units_with_checked_worldview(data[key]) for key in ("entities", "relations") if key in data}}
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
    active_eos = is_kb_active_space_eos(conn, kb_id)
    # The model comes from the active space of the knowledge base, not from the provider (EMD1 rule 3). Only a provider that cannot make vectors of the pin is refused.
    eff_provider, eff_model = kb_embed_pin(conn, kb_id, pin)
    if has_embed and fixed is not None and fixed.model and fixed.model != eff_model and not active_eos:
        raise ContributionError(409, "embedding_model_unavailable", model=fixed.model)
    vstore = make_vector_store(conn, "brute", kb_id=kb_id)

    name_to_id: dict[str, str] = {}
    name_to_entities: dict[str, list[Entity]] = {}
    decisions = [] if decisions is None else decisions
    # Authority identifiers of the entities of a copy from another server (federation design Section 10.4 rule 2, KD7). Only an entity whose effective worldview is ``real`` gets ``same_as``, and no entity of a ``fictional`` shared knowledge base gets it (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md I2): for each other entity the identifiers are non-identical ``based_on`` references and never make a merge.
    raw_extraction = str(extraction["raw_response"] or "")
    same_as = _stored_authority_ids(raw_extraction)
    based_on_map = _stored_based_on_ids(raw_extraction)
    kb_type = worldview.kb_knowledge_type(conn, int(kb_id))
    tbox = get_tbox()
    has_propositions = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='propositions' LIMIT 1").fetchone() is not None
    try:
        for idx, extracted in enumerate(result.entities):
            raw_ent = raw_entities[idx] if idx < len(raw_entities) else {}
            raw_obs_meta = raw_ent.get("observation_metadata")
            obs_meta: list[Any] = raw_obs_meta if isinstance(raw_obs_meta, list) else []
            raw_ent_ev = raw_ent.get("evidence")
            ent_evidence: list[dict[str, Any]] = [sp for sp in raw_ent_ev if isinstance(sp, dict)] if isinstance(raw_ent_ev, list) else []
            # The judgement of this document (U6), as the ingest store gives it (``extraction_store``): a statement of ``observations`` is ``real`` when the entity is judged (else not judged), a statement of ``fictional_observations`` is ``fictional``, and a statement that is in the two lists stays only in ``observations``.
            real_evidence: Worldview | None = "real" if extracted.worldview is not None else None
            statement_worldview: dict[str, Worldview | None] = {}
            clean_obs: list[str] = []
            fictional_evidence: Worldview = "fictional"
            for text, text_worldview in [*((o, real_evidence) for o in extracted.observations), *((o, fictional_evidence) for o in extracted.fictional_observations)]:
                if isinstance(text, str) and text.strip() and text.strip() not in statement_worldview:
                    statement_worldview[text.strip()] = text_worldview
                    clean_obs.append(text.strip())
            if extracted.worldview is None:
                # An old agent extraction (before PP1) can name more observations in ``observation_metadata``; they are not judged, as each statement of a content that is not judged. A judged extraction has no such field, and a text that is in no list of a judged entity has no judgement: it is not stored.
                for om in obs_meta:
                    if isinstance(om, dict) and isinstance(om.get("text"), str) and om["text"].strip() and om["text"].strip() not in statement_worldview:
                        statement_worldview[om["text"].strip()] = None
                        clean_obs.append(om["text"].strip())

            etype, provisional = classify_entity_type(extracted.type)
            if _same_as_allowed(kb_type, extracted.worldview):
                authority = same_as.get(extracted.name, [])
                based_on = based_on_map.get(extracted.name, [])
                # An entity of K with the same authority identifier, the same type, a name or an alias that agrees, and no other worldview (I1) is matched first: its name goes to the resolver, which then merges by the name; the name of the extraction becomes an alias. Without such an entity the keys decide, as for each other entity (federation design Section 10.4, KS4: an identifier of another server alone makes no merge).
                matched_name = _entity_with_authority_id(conn, kb_id, authority, etype=etype, names=[extracted.name, *extracted.aliases], entity_worldview=extracted.worldview) if authority else None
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
                    # The judgement of the entity in this document; the resolver never merges it with an entity of the other worldview (I1) and keeps the first judgement (U8).
                    worldview=extracted.worldview,
                )
            except EmbeddingModelMismatch as exc:
                raise ContributionError(409, "embedding_model_unavailable") from exc
            name_to_id[extracted.name] = resolved.entity.id
            ent_bucket = name_to_entities.setdefault(extracted.name, [])
            if all(existing_e.id != resolved.entity.id for existing_e in ent_bucket):
                ent_bucket.append(resolved.entity)
            # The identifiers go to the entity only when it matched by them or is new: a match by the name alone does not prove that the entity of K is the thing of the identifier.
            if authority and (matched_name is not None or bool(getattr(resolved, "created", False))):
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
                    if not om_text or om_text not in statement_worldview or om_text in meta_obs_texts:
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
                    obs_worldview = statement_worldview[obs_text]
                    obs_prop = dbm.upsert_proposition(conn, kb_id=int(kb_id), subject_entity_id=resolved.entity.id, predicate="observation", object_entity_id=None, literal_text=obs_text, origin="asserted", provisional=obs_prov, confidence=1.0, valid_from=om_vf, valid_to=om_vt, commit=False)
                    if obs_spans:
                        for sp in obs_spans:
                            dbm.add_proposition_evidence(conn, proposition_id=str(obs_prop["id"]), kb_id=int(kb_id), document_id=document_id, extraction_id=ext_id, quote=sp.get("quote"), span_start=sp.get("span_start", sp.get("start")), span_end=sp.get("span_end", sp.get("end")), worldview=obs_worldview, commit=False)
                    else:
                        dbm.add_proposition_evidence(conn, proposition_id=str(obs_prop["id"]), kb_id=int(kb_id), document_id=document_id, extraction_id=ext_id, worldview=obs_worldview, commit=False)
                # The observations of one entity are one commit, also without ``heartbeat``: the next entity calls the embedding provider, and no write transaction stays open across that call.
                conn.commit()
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
        # The server sets the confidence of an asserted relation (the `Relation` default), as both extraction paths do. A `confidence` in the stored extraction JSON (an old agent extraction stored 0.9) is not used (EXTRACTION_PATH_PARITY_DESIGN.md interpretation 10).
        conf = Relation.model_fields["confidence"].default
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
        # A relation that is there gets this document as one more source and does not count. Its evidence rows of this document get the judgement of the relation in the extraction (U4, U6; None when the extraction is not judged).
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
            worldview=extracted.worldview,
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
            # The graph build calls the embedding provider: no write transaction stays open across that call, because each other writer of the database waits for it.
            conn.commit()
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
    _announce_visible_contribution(conn, settings, contribution=contribution)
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


def set_hidden(conn: sqlite3.Connection, *, kb_id: int, contribution: int, account_id: int, hidden: bool, settings: Any = None) -> dict[str, Any]:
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
    if not hidden:
        resolved_settings = settings
        if resolved_settings is None:
            from ..core.config import get_settings

            resolved_settings = get_settings()
        _announce_visible_contribution(conn, resolved_settings, contribution=contribution)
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


def _extraction_digest(conn: sqlite3.Connection, document_id: str, kb_id: int) -> str | None:
    """Return the sha256 digest of the latest extraction (prompt_version and raw_response) for one document, or None."""
    row = conn.execute(
        "SELECT prompt_version, raw_response FROM extractions WHERE document_id=? AND kb_id=? ORDER BY id DESC LIMIT 1",
        (document_id, int(kb_id)),
    ).fetchone()
    if row is None or not str(row["raw_response"] or "").strip():
        return None
    payload = f"{row['prompt_version'] or ''}\x1f{row['raw_response']}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def start_revisions(
    conn: sqlite3.Connection,
    data_dir: Path,
    *,
    root_kb_id: int,
    root_document_id: str,
    force_if_extraction_changed: bool = False,
) -> list[int]:
    """The content of a root document changed: start the revision of each contribution that follows it (Section 9.5 rules 2 to 4). Commits. Return the IDs of the new merge jobs.

    - A contribution with stopped updates, and a closed one (``removed``, ``rejected``), keeps its version.
    - A visible or hidden contribution: the new version and its extraction are copied into K without graph; the merge job applies it. No approval; the state stays.
    - A contribution in ``merging``: its merge job can run now, so its copy is not replaced. The new version waits as a revision; its job runs after the merge (``_run_revision`` puts the job back while the state is ``merging``). When the merge fails, the new version replaces the failed copy and a retry merges it.
    - A pending contribution: the new version replaces the pending copy.
    - A contribution in ``failed``: its copy has no complete graph and no job, so the new version replaces the copy and a new merge job starts.
    - The newest version wins: a revision of the contribution that still waits is closed and its copy is purged, but a revision that waits with this same version stays and no second one starts.
    - When ``force_if_extraction_changed`` is True, a copy with the same ``content_hash`` still starts a revision if the latest extraction digest of ``(prompt_version, raw_response)`` differs from the copy. The default False preserves Section 9.5 rule 1 (the same content makes no revision).
    - The firewall of KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 9 applies to the latest extraction of the root, as for a first copy (``copy_document``). A version that is not of the knowledge type of K (``worldview_no_real_statement``, or ``worldview_firewall_blocked`` between two shared knowledge bases) stops the updates of the contribution with the reason ``wrong_knowledge_type``. A version that is not judged (``worldview_unjudged``) starts no revision and the updates stay on: the remedy is a judgement or a regeneration of the root, and the next version can pass.
    """
    root = conn.execute("SELECT content_hash FROM documents WHERE id=? AND kb_id=?", (root_document_id, int(root_kb_id))).fetchone()
    if root is None:
        return []
    content_hash = str(root["content_hash"] or "")
    root_extraction_digest = _extraction_digest(conn, root_document_id, root_kb_id) if force_if_extraction_changed else None
    refusals: dict[Worldview | None, str | None] = {}

    def _refusal(target_type: Worldview | None) -> str | None:
        # One reading of the root for each knowledge type of the targets. A root without a readable extraction is no refusal here: ``copy_document`` refuses it below, and the revision does not start.
        if target_type not in refusals:
            try:
                refusals[target_type] = transfer_preview(conn, source_kb_id=int(root_kb_id), source_document_id=root_document_id, target_type=target_type)["refusal"]
            except ContributionError:
                refusals[target_type] = None
        return refusals[target_type]

    jobs: list[int] = []
    for row in kb_collab.contributions_of_root(conn, root_document_id):
        if row["updates_frozen"] or row["state"] in ("removed", "rejected") or not row["document_id"]:
            continue
        kb_id = int(row["kb_id"])
        old_copy = str(row["document_id"])
        public_id = int(row["public_id"])
        try:
            refusal = _refusal(worldview.kb_knowledge_type(conn, kb_id))
        except ValueError:
            refusal = "worldview_firewall_blocked"  # K has no valid knowledge type: fail closed
        if refusal in (worldview.REFUSAL_NO_REAL_STATEMENT, "worldview_firewall_blocked"):
            kb_collab.update_contribution(conn, public_id, updates_frozen=1)
            stale = _waiting_revision_copies(conn, public_id)
            kb_collab.log_moderation(conn, kb_id=kb_id, actor_account_id=None, action="contribution_stop_updates", target=str(public_id), reason="wrong_knowledge_type")
            conn.commit()
            for copy_id in stale:
                _purge_copy(conn, data_dir, kb_id=kb_id, document_id=copy_id, tombstone=False, reason="contribution_revision_dropped")
            continue
        current = conn.execute("SELECT content_hash FROM documents WHERE id=? AND kb_id=?", (row["document_id"], kb_id)).fetchone()
        same_as_copy = current is not None and str(current["content_hash"] or "") == content_hash
        extraction_changed = False
        if same_as_copy and force_if_extraction_changed and root_extraction_digest is not None:
            if _extraction_digest(conn, old_copy, kb_id) != root_extraction_digest:
                same_as_copy = False
                extraction_changed = True
        # The revision that waits with this version, when the copy does not have it: it stays.
        if same_as_copy:
            queued = None
        elif extraction_changed:
            queued = next(
                (
                    int(r["id"])
                    for r in kb_collab.list_revisions(conn, public_id)
                    if r["state"] == "merging"
                    and str(r["content_hash"] or "") == content_hash
                    and _extraction_digest(conn, str(r["document_id"]), kb_id) == root_extraction_digest
                ),
                None,
            )
        else:
            queued = next((int(r["id"]) for r in kb_collab.list_revisions(conn, public_id) if r["state"] == "merging" and str(r["content_hash"] or "") == content_hash), None)
        stale = _waiting_revision_copies(conn, public_id, keep=queued)
        if same_as_copy or queued is not None:
            # The copy has this version (Section 9.5 rule 1: the same content makes no revision), or its revision waits.
            conn.commit()
            for copy_id in stale:
                _purge_copy(conn, data_dir, kb_id=kb_id, document_id=copy_id, tombstone=False, reason="contribution_revision_dropped")
            continue
        try:
            new_copy = copy_document(conn, source_document_id=root_document_id, source_kb_id=root_kb_id, target_kb_id=kb_id, hidden=True, operation="revision").document_id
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
            # As in ``run_merge_job``: no write transaction stays open across the calls of the embedding provider.
            conn.commit()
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

    For each document: the theme is ``theme_id`` (the account selected it) or the theme match of the document (the server routes it). Without a theme the item has no target (the response gives ``no_theme``). The targets are the active shared knowledge bases of the theme where the account is not banned. In each target: the firewall of KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 9 (the projection for a ``real`` target: ``worldview_unjudged`` or ``worldview_no_real_statement``; ``wrong_knowledge_type`` for a target without a valid knowledge type), a duplicate, a tombstone, and the pending limit skip the target with the reason; a reviewer of the target contributes without approval; each other account makes a pending contribution with a hidden copy and no graph.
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
    refusals: dict[tuple[str, Worldview | None], str | None] = {}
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
            # The firewall of KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 9 comes before the pending limit, as before: the reason is the refusal of the projection, or ``wrong_knowledge_type`` for a target whose knowledge type is not valid.
            refusal = _submission_refusal(conn, personal_kb_id=personal_kb_id, document_id=document_id, target_kb_id=kb_id, cache=refusals)
            if refusal is not None:
                skipped.append({"kb_id": kb_id, "reason": refusal})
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
                if exc.code not in ("contribution_duplicate", "contribution_tombstoned", "document_not_extracted", "extraction_unreadable", worldview.REFUSAL_UNJUDGED, worldview.REFUSAL_NO_REAL_STATEMENT):
                    raise
                skipped.append({"kb_id": kb_id, "reason": exc.code})
        kb_collab.set_submission_item_targets(conn, item_id, target_kb_ids=targets, skipped=skipped)
        if remote_on:
            assert origin is not None
            # ``offers.send`` applies the firewall to each remote target itself (the projection for a ``real`` target).
            for member in themes_store.remote_members(conn, theme_id=int(item_theme)):
                remote = remote_kbs.get(conn, int(member["remote_kb_id"]))
                if remote is not None:
                    offers.send(conn, account_id=account_id, source_kb_id=personal_kb_id, source_document_id=document_id, remote_kb=remote, submission_item_id=item_id, pending_limit=pending_limit, automatic=False, origin=origin, now=ts)
    return submission


def _submission_refusal(conn: sqlite3.Connection, *, personal_kb_id: int, document_id: str, target_kb_id: int, cache: dict[tuple[str, Worldview | None], str | None]) -> str | None:
    """The skip reason of the firewall for one target of a submission, or None. ``cache`` keeps the result for each document and knowledge type of the target. A document without a readable extraction gives None here: ``contribute_direct`` then gives its code."""
    try:
        target_type = worldview.kb_knowledge_type(conn, int(target_kb_id))
    except ValueError:
        return "wrong_knowledge_type"
    key = (document_id, target_type)
    if key not in cache:
        try:
            refusal = transfer_preview(conn, source_kb_id=int(personal_kb_id), source_document_id=document_id, target_type=target_type)["refusal"]
        except ContributionError:
            refusal = None
        cache[key] = "wrong_knowledge_type" if refusal == "worldview_firewall_blocked" else refusal
    return cache[key]


def _origin_and_host(settings: Any) -> tuple[str | None, str | None]:
    if settings is None:
        return None, None
    from ..api.security import WebRuntimeConfig

    try:
        cfg = WebRuntimeConfig.from_settings(settings)
        return cfg.public_origin, cfg.handle_host
    except Exception:
        return None, None


def _announce_visible_contribution(conn: sqlite3.Connection, settings: Any, *, contribution: int) -> None:
    from . import cases as cases_mod

    origin_val, handle_host_val = _origin_and_host(settings)
    cases_mod.announce_contribution(conn, contribution_public_id=contribution, origin=origin_val, handle_host=handle_host_val)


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

    A private personal knowledge base gets 404 ``source_not_found`` (the same answer as for no knowledge base). A knowledge base that shares no theme with K gets 409 ``source_not_in_theme``. A shared S whose knowledge type K does not take gets 403 ``worldview_firewall_blocked``.
    """
    from ..store import themes as themes_store

    row = conn.execute("SELECT id, is_personal, is_public, account_id FROM knowledge_bases WHERE id=?", (int(source_kb_id),)).fetchone()
    if row is None or (row["is_personal"] and not row["is_public"]):
        raise ContributionError(404, "source_not_found")
    if int(row["id"]) == int(kb_id):
        raise ContributionError(400, "source_invalid")
    source_type = _knowledge_type(conn, int(row["id"]), operation="curate")
    if source_type is not None:
        # A shared S: the rule between two shared knowledge bases (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 9). A personal S has no knowledge type: ``curate`` projects each document in its copy.
        _check_shared_transfer(source_type, _knowledge_type(conn, int(kb_id), operation="curate"), operation="curate")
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


def _same_as_allowed(kb_type: Worldview | None, entity_worldview: str | None) -> bool:
    """True when an entity can have ``same_as`` (a pointer to a real-world authority; KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md I2): its effective worldview (U9) is ``real``, and its knowledge base is not a ``fictional`` shared knowledge base. ``kb_type`` is the knowledge type of the knowledge base (None for a personal one); ``entity_worldview`` is the worldview of the entity (None when it is not judged)."""
    return kb_type != "fictional" and worldview.effective_unit_worldview(kb_type, entity_worldview) == "real"


def _entities_with_authority_ids(conn: sqlite3.Connection, kb_id: int) -> list[tuple[str, str, str, str, list[str], list[str], str | None]]:
    """The entities of K that have authority identifiers: ``(id, name, type, norm_name, aliases, identifiers, worldview)``. ``worldview`` is the stored worldview of the entity (None when it is not judged)."""
    out = []
    for row in conn.execute("SELECT id, name, type, norm_name, aliases, props, worldview FROM entities WHERE kb_id=? AND props LIKE ?", (int(kb_id), f'%"{_ENTITY_SAME_AS}"%')).fetchall():
        try:
            props = json.loads(row["props"] or "{}")
            aliases = json.loads(row["aliases"] or "[]")
        except ValueError:
            continue
        found = props.get(_ENTITY_SAME_AS) if isinstance(props, dict) else None
        if isinstance(found, list) and found:
            out.append((str(row["id"]), str(row["name"]), str(row["type"]), str(row["norm_name"]), [str(a) for a in aliases] if isinstance(aliases, list) else [], [str(v) for v in found], row["worldview"]))
    return out


def _entity_with_authority_id(conn: sqlite3.Connection, kb_id: int, identifiers: list[str], *, etype: str, names: list[str], entity_worldview: str | None) -> str | None:
    """The name of an entity of K that has one of the authority identifiers, the same type, and a name or an alias that agrees with one of ``names`` (the name and the aliases of the received entity), or None (the entity with the lowest ID when there is more than one).

    ``entity_worldview`` is the worldview of the received entity (None when it is not judged). None when the received entity cannot have ``same_as`` (``_same_as_allowed``, I2). An entity of K whose effective worldview (U9) is judged and is not the effective worldview of the received entity is no candidate (I1): two entities with different worldviews are never the same entity.
    """
    kb_type = worldview.kb_knowledge_type(conn, int(kb_id))
    if not _same_as_allowed(kb_type, entity_worldview):
        return None
    from ..ontology.base import normalize_name

    wanted_worldview = worldview.effective_unit_worldview(kb_type, entity_worldview)
    wanted, keys = set(identifiers), {normalize_name(name) for name in names if name}
    for _id, name, entity_type, norm, aliases, found, stored_worldview in sorted(_entities_with_authority_ids(conn, kb_id), key=lambda entry: entry[0]):
        candidate_worldview = worldview.effective_unit_worldview(kb_type, stored_worldview)
        if candidate_worldview is not None and candidate_worldview != wanted_worldview:
            continue
        if entity_type == etype and wanted & set(found) and keys & {norm, *(normalize_name(a) for a in aliases)}:
            return name
    return None


def _add_authority_ids(conn: sqlite3.Connection, kb_id: int, entity_id: str, identifiers: list[str], *, prop_key: str = _ENTITY_SAME_AS) -> None:
    """Add authority identifiers to an entity of K, at most ``AUTHORITY_IDS_MAX``. Commits, as each other step of the graph build.

    ``same_as`` goes only to an entity that can have it (``_same_as_allowed`` of its stored worldview, I2); for each other entity the call changes nothing. ``based_on`` goes to each entity.
    """
    if prop_key not in (_ENTITY_SAME_AS, _ENTITY_BASED_ON):
        raise ValueError(f"invalid authority property key: {prop_key!r}")
    clean = authority_ids(identifiers)
    if not clean:
        return
    row = conn.execute("SELECT props, worldview FROM entities WHERE id=? AND kb_id=?", (entity_id, int(kb_id))).fetchone()
    if row is None:
        return
    if prop_key == _ENTITY_SAME_AS and not _same_as_allowed(worldview.kb_knowledge_type(conn, int(kb_id)), row["worldview"]):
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

    The caller validated the ``Article`` (``vocabulary.validate_object`` gives ``document``, with the extraction) and its limits (``remote_article_refusal``). ``sanitized_html`` is ``remote_html(article)``; the content hash is ``remote_content_hash`` of it and of the extraction. ``canonical_url`` is the address of the copy: the ``url`` of the first copy, also for a revision. ``credit`` and ``root`` are those of ``_credit_and_root``. The stored extraction has the form of ``ExtractionResult``, so the merge job builds the graph without an LLM call.
    A received unit has no worldview (the wire has no key for it; KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 13): in K its effective worldview is the knowledge type of K (U9), and the stored extraction gives it none. Thus in a ``real`` knowledge base the authority identifiers go under ``same_as`` and ``based_on``, and in each other knowledge base all of them go under ``based_on`` and ``same_as`` stays empty (I2).
    """
    from ..federation.knowledge import vocabulary

    ts = time.time() if now is None else now
    extraction = article[vocabulary.EXTRACTION_OF]
    target_wv = worldview.kb_knowledge_type(conn, int(target_kb_id))
    same_as_out: dict[str, list[str]] = {}
    based_on_out: dict[str, list[str]] = {}
    for entity in extraction[vocabulary.ENTITIES]:
        name = str(entity["name"])
        found_same = authority_ids(entity.get("sameAs"))
        found_based = authority_ids(entity.get("basedOn"))
        if not _same_as_allowed(target_wv, None):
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
        _SAME_AS_KEY: same_as_out,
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
    from ..store import permalinks

    permalinks.ensure_document(conn, target_id, int(target_kb_id))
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
    The source is a shared knowledge base of another server: the rule between two shared knowledge bases applies to its knowledge type and to the ``claire:knowledgeType`` of the article (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Sections 9 and 13); no projection, because a received unit has no worldview.
    The result is the contribution row with ``kept_statements`` (the statements of the copied extraction) and ``dropped_statements`` (0).
    """
    from ..federation.knowledge import remote_kbs, vocabulary

    source_kb = remote_kbs.get_by_iri(conn, source_kb_iri)
    target_wv = worldview.kb_knowledge_type(conn, int(kb_id))
    if source_kb is not None:
        if source_kb.firewall_blocked and target_wv == "real":
            raise ContributionError(403, "worldview_firewall_blocked", source_worldview="fictional", target_worldview="real", operation="curate_remote")
        _check_shared_transfer(source_kb.knowledge_type, target_wv, operation="curate_remote")
    article_kt = article.get(vocabulary.KNOWLEDGE_TYPE)
    if article_kt is not None:
        _check_shared_transfer(str(article_kt), target_wv, operation="curate_remote")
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
    return {**row, "kept_statements": _remote_statement_count(article), "dropped_statements": 0}


def _remote_statement_count(article: dict[str, Any]) -> int:
    """The count of the statements of the extraction of a validated ``Article`` (the observations of its entities and its relations), as ``statement_count`` counts them in the copy."""
    from ..federation.knowledge import vocabulary

    extraction = article[vocabulary.EXTRACTION_OF]
    return sum(len(entity["observations"]) for entity in extraction[vocabulary.ENTITIES]) + len(extraction[vocabulary.RELATIONS])


def contribute_remote(conn: sqlite3.Connection, *, kb_id: int, article: dict[str, Any], actor_iri: str, approved: bool, automatic: bool, source_knowledge_type: str | None = None, now: float | None = None) -> dict[str, Any]:
    """Make the contribution of an ``Offer`` of an account of another server in the shared knowledge base K (federation design Section 12.1 rule 3). No commit: a handler of the inbox journal calls this function.

    ``article`` is the ``Article`` of the ``claire:Contribution`` with its extraction; the caller validated it, its limits, and that it is the own document of ``actor_iri``. The credit is the remote actor; the root and the source are the document on the other server. The checks are those of a direct contribution, with the content hash that this server computes: a document that K has gives ``contribution_duplicate``, and one that K removed gives ``contribution_tombstoned``.
    ``approved`` (the offer has a grant in effect, and the reputation of the account on this server is not ``low``; federation design Section 12.2 rule 2): no approval, the state is ``merging`` with a merge job, and the origin is ``direct``. No account approved it, so the approval is no decision for the reputation. Else the copy stays hidden, the state is ``pending`` with the origin ``bulk``, and no graph is built until a reviewer approves.
    ``automatic`` (the ``claire:Contribution`` has ``claire:automatic``; federation design Section 12.3, shared knowledge base design Section 9.9 rule 3): the origin is ``auto`` in the two cases, so that the review page shows it (Section 9.3 rule 2). The caller checked that this server accepts automatic contributions.
    The sender applied the projection for a ``real`` knowledge base and declares the knowledge type of the units that it sends (``source_knowledge_type``, else ``claire:knowledgeType`` of the article; KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 13). The received units have no worldview, thus the rule between two shared knowledge bases applies to the declared type; the handler of the offer (``federation.knowledge.handlers.offer_contribution``) rejects an offer without a declared type, thus this function always gets one from a remote offer.
    The result is the contribution row with ``kept_statements`` (the statements of the copied extraction) and ``dropped_statements`` (0).
    """
    from ..federation.knowledge import vocabulary

    eff_source_wv = source_knowledge_type if source_knowledge_type is not None else article.get(vocabulary.KNOWLEDGE_TYPE)
    if eff_source_wv is not None:
        _check_shared_transfer(str(eff_source_wv), worldview.kb_knowledge_type(conn, int(kb_id)), operation="offer_contribution")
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
    return {**row, "kept_statements": _remote_statement_count(article), "dropped_statements": 0}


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
        target_wv = worldview.kb_knowledge_type(conn, kb_id)
        incompatible = firewall_blocked and target_wv == "real"
        if not incompatible and source_wv is not None:
            # The rule between two shared knowledge bases on the declared type (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 13): a received unit has no worldview, thus no projection.
            try:
                worldview.check_shared_transfer(str(source_wv), target_wv, operation="remote_revision")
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


def direct_mode(
    conn: sqlite3.Connection,
    *,
    kb_id: int,
    account_id: int,
    is_reviewer: bool,
    is_admin: bool,
    source_kb_id: int | None = None,
    source_document_id: str | None = None,
    now: float | None = None,
) -> tuple[bool, bool]:
    """How a direct contribution of the account enters K: ``(approved, pending)`` (design Sections 6.2 rule 2 and 8.6).

    With the reputation ``low`` each contribution waits for approval, also the one of a collaborator or a moderator; the pending limit of the level applies (409 ``pending_limit``). Else a member contributes directly, except when a non-reviewer submits a projected document to a ``real`` shared KB (which also waits for moderation review so summary/detail do not leak fictional narrative), and a reviewer needs no approval. The admin has no reputation rule.
    """
    from . import reputation

    if is_admin:
        return True, False
    level = reputation.level(conn, account_id, now=now)
    needs_projection_review = False
    if not is_reviewer and source_kb_id is not None and source_document_id is not None:
        if _knowledge_type(conn, int(kb_id), operation="contribute") == "real":
            try:
                preview = transfer_preview(conn, source_kb_id=int(source_kb_id), source_document_id=source_document_id, target_type="real")
                needs_projection_review = preview["refusal"] is None and int(preview["dropped_statements"]) > 0
            except ContributionError:
                needs_projection_review = False
    if not reputation.needs_approval(level) and not needs_projection_review:
        return is_reviewer, False
    limit = reputation.pending_limit(reputation.read_settings(conn), level)
    if kb_collab.pending_count(conn, kb_id=kb_id, account_id=account_id) >= limit:
        raise ContributionError(409, "pending_limit", limit=limit)
    return False, True
