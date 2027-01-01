"""Agent-driven extraction engine implementing AED9 4-layer defenses and AED7 Option B embedding."""

from __future__ import annotations

import base64
import binascii
import hashlib
import inspect
import json
import logging
import math
import re
import sqlite3
import threading
import time
from array import array
from collections import OrderedDict
from collections.abc import Callable, Generator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ..accounts.provider_policy import ProviderBudgetExceeded, ProviderKeyRejected, ProviderNotAllowed, ProviderNotConfigured
from ..collaboration import layer_lexicon
from ..collaboration import worldview as worldview_mod
from ..collaboration.worldview import Worldview
from ..extract import prompts as prompts_mod
from ..extract.prompts import PROMPT_VERSION, build_extraction_prompt_bundle, clean_plain_summary, remove_leading_original_link, sanitize_rendered_detail
from ..extract.provider import BridgeTargetSpec, ExtractedEntity, ExtractedRelation, ExtractionContent, RelationJudgement, UnavailableProvider, WatchClassification, get_provider
from ..extract.rendition_templates import ADDITIONAL_RENDITION_TEMPLATES, PRIMARY_RENDITION_TEMPLATE, rendition_template
# The framing of untrusted source text is one function for the agent path (``extract_read``) and the API path (``prompts.doc_to_prompt``).
from ..extract.untrusted import UNTRUSTED_SOURCE_WARNING, frame_untrusted_source
from ..extract.resolver import _call_provider_embed, collision_other, is_type_compatible, passes_hard_invariants, worldview_conflict
from ..ingest.fetchers.base import FetchError, bound_fetch_settings
from ..ingest.fetchers.textfile import MAX_STAGE_FILE_BYTES, fetch_file_bytes
from ..ingest.normalize import content_hash as compute_content_hash
from ..ingest.pipeline import _download_doc_images, _fetch_settings_for_staging, _store_required_doc_attachments, preserve_presentation_history, stage_raw
from ..ingest.router import fetch as default_fetch
from ..ontology import tbox
from ..ontology.base import Entity, canonical_punct_norm, norm_lookup_variants, normalize_name
from ..ontology.bridges import MAX_BRIDGE_TARGETS_PER_ENTITY
from ..core.ports import get_document_renderer
from ..ontology.registry import PROVISIONAL_TYPE_PATTERN, classify_entity_type, classify_relation_type, export_ontology_spec, validate_relation
from ..store import alias_correction as alias_store
from ..store import db as dbm
from ..store import document_renditions as renditions_store
from ..store import inference as tbox_inference
from ..store.vectors import EmbedPin, is_kb_active_space_eos, kb_embed_pin, make_vector_store, read_embedding_space, read_kb_embedding_spaces, resolve_embed_identity
from . import extraction_store as es

logger = logging.getLogger(__name__)

CLIENT_EXTRACTION_SCHEMA_VERSION = "agent-extract-v4"
DEFAULT_STAGED_CHUNK_LIMIT = 32000
EMBED_BATCH_CHUNK_SIZE = 64
MAX_STAGE_BASE64_FILE_BYTES = 20 * 1024 * 1024
MAX_ENTITY_NAME_LEN = 200
MAX_OBSERVATION_LEN = 4000
MAX_CLAIM_LEN = 4000
MAX_MODEL_NAME_LEN = 128


def _abstract_max_chars() -> int:
    """Return the maximum character length of a document abstract from `prompts.ABSTRACT_MAX_CHARS`, or 500 if absent."""
    return int(getattr(prompts_mod, "ABSTRACT_MAX_CHARS", 500))


_PROVISIONAL_TYPE_RE = re.compile(PROVISIONAL_TYPE_PATTERN)

_MARKDOWN_HEADING_RE = re.compile(r"^\s*#{1,6}\s+\S")
_MARKDOWN_BOLD_RE = re.compile(r"\*\*[^*\n]+?\*\*")
_MARKDOWN_HR_RE = re.compile(r"^\s*---\s*$")
_MARKDOWN_BLOCKQUOTE_RE = re.compile(r"^\s*>\s+\S")
_MARKDOWN_LINK_RE = re.compile(r"!?\[[^\]\n]+\]\(https?://[^\s)]+\)")
_ASCIIDOC_FENCE_RE = re.compile(r"^\s*```")
_HTML_SCRIPT_RE = re.compile(r"<\s*script\b|javascript:", re.IGNORECASE)


class ClientExtractionError(Exception):
    """Domain error with HTTP status code, stable code, message, and structured field errors."""

    def __init__(self, status_code: int, code: str, message: str, *, errors: list[dict[str, str]] | None = None, metadata: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.status_code = int(status_code)
        self.code = str(code)
        self.message = str(message)
        self.errors = list(errors or [])
        self.metadata = dict(metadata or {})

    def to_response_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"ok": False, "error": self.code, "message": self.message}
        if self.errors:
            out["errors"] = self.errors
        if self.metadata:
            out.update(self.metadata)
        return out


class ClientSourceSpan(BaseModel):
    """Strict grounding reference pointing to a source quote or UTF-8 character span."""

    model_config = ConfigDict(extra="forbid", strict=True)

    quote: str | None = None
    start: int | None = None
    end: int | None = None


class ClientBridgeTargetSpec(BridgeTargetSpec):
    """Strict Layer 2 cross-layer bridge target submitted by the external extraction client (theme-anchored or direct-KB)."""

    model_config = ConfigDict(extra="forbid", strict=True)


class ClientExtractedEntity(ExtractedEntity):
    """Strict Layer 2 entity model submitted by the external extraction client."""

    model_config = ConfigDict(extra="forbid", strict=True)

    # Content fields: inherited from `ExtractedEntity`. The container declaration below changes only the item model to the strict agent model; `PT1` checks that all other parts of the field are equal to the reference. The type checker refuses a narrower item type for a `list` (a list is invariant); the code only reads these lists, thus the override is safe.
    # If a later change makes the config of the reference model `BridgeTargetSpec` less strict, this override and `ClientBridgeTargetSpec` keep the agent schema strict.
    bridge_targets: list[ClientBridgeTargetSpec] = Field(default_factory=list, max_length=MAX_BRIDGE_TARGETS_PER_ENTITY)  # ty: ignore[incompatible-attribute-override]
    # `worldview` has no default and no null: a new submission must judge each entity (`agent-extract-v4`), as the JSON schema of the API path requires (`ExtractionResult.extraction_json_schema`). The reference accepts None only for a stored extraction from before `extract-v15`. `PT1` checks that the other parts of the field are equal to the reference. The type checker refuses a narrower type for a mutable attribute; the code only reads the field, thus the override is safe.
    worldview: Literal["real", "fictional"] = Field(description=ExtractedEntity.model_fields["worldview"].description)  # ty: ignore[incompatible-mutable-override]
    # Envelope field (`ENVELOPE_FIELDS["entity"]`).
    entity_id: str | None = Field(default=None, description="A stored entity of the personal KB; the resolver uses it as its first candidate and the reference is a SAME answer; the gates can still merge it into another entity or create a new one (`entity_reference_not_used`).")


class ClientExtractedRelation(ExtractedRelation):
    """Strict Layer 2 relation model submitted by the external extraction client."""

    model_config = ConfigDict(extra="forbid", strict=True)

    # Content fields: inherited from `ExtractedRelation`. `worldview` has no default and no null: a new submission must judge each relation (`agent-extract-v4`), as the JSON schema of the API path requires. `PT1` checks that the other parts of the field are equal to the reference. The type checker refuses a narrower type for a mutable attribute; the code only reads the field, thus the override is safe.
    worldview: Literal["real", "fictional"] = Field(description=ExtractedRelation.model_fields["worldview"].description)  # ty: ignore[incompatible-mutable-override]
    # Envelope fields (`ENVELOPE_FIELDS["relation"]`):
    source_id: str | None = None
    target_id: str | None = None


class ClientSameEntityAnswer(BaseModel):
    """The answer of the agent to one same-entity request (``m_`` id, EXTRACTION_PATH_PARITY_DESIGN.md interpretation 12): the answer of ``judge_same_entity`` on the API path."""

    model_config = ConfigDict(extra="forbid", strict=True)

    same_entity: bool


class ClientRelationshipAnswer(BaseModel):
    """The answer of the agent to one cross-link request (``r_`` id, interpretation 12): the fields of ``RelationJudgement`` that the store uses. ``relation_type`` is a seed relation type, or null for no relation; the validation refuses another value (``invalid_judgement_relation_type``)."""

    model_config = ConfigDict(extra="forbid", strict=True)

    relation_type: str | None
    direction: Literal["forward", "backward", "bidirectional"] = "forward"
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    reason: str = Field(default="", max_length=es.RELATION_LOG_REASON_MAX)


class ClientWatchAnswer(BaseModel):
    """The answer of the agent to the watch request (``w_`` id, interpretation 12): the fields of ``WatchClassification``. ``watch_interval_days`` is the interval of a new check in days."""

    model_config = ConfigDict(extra="forbid", strict=True)

    watch_enabled: bool
    watch_interval_days: int | None = Field(default=None, ge=1, le=365)
    watch_reason: str | None = Field(default=None, max_length=es.WATCH_REASON_MAX)


ClientJudgementAnswer = ClientSameEntityAnswer | ClientRelationshipAnswer | ClientWatchAnswer


class ClientExtractionPayload(ExtractionContent):
    """Strict Layer 2 extraction submission payload (`extra='forbid'`, `strict=True`)."""

    model_config = ConfigDict(extra="forbid", strict=True)

    # Content fields: inherited from `ExtractionContent`. The three declarations below change only what the transport needs. `summary` has no default: the agent must send it, as the JSON schema of the API path requires it (`ExtractionResult.extraction_json_schema`). The two containers change only the item model to the strict agent model. `PT1` checks that all other parts of these fields are equal to the reference.
    summary: str = Field(description=ExtractionContent.model_fields["summary"].description)
    entities: list[ClientExtractedEntity] = Field(default_factory=list)  # ty: ignore[incompatible-attribute-override]
    relations: list[ClientExtractedRelation] = Field(default_factory=list)  # ty: ignore[incompatible-attribute-override]
    # Envelope fields (`ENVELOPE_FIELDS["payload"]`).
    schema_version: str = Field(description=f"The version of the payload contract: {CLIENT_EXTRACTION_SCHEMA_VERSION!r}. Required.")
    judgements: dict[str, ClientJudgementAnswer] = Field(default_factory=dict, description="The answers to the `judgement_requests` of the dry run, keyed by `request_id`: `{same_entity}` for an `m_` id, `{relation_type, direction, confidence, reason}` for an `r_` id, `{watch_enabled, watch_interval_days, watch_reason}` for a `w_` id. A request with no answer gets the safe default (no merge, no cross-link, no change of the watch fields). Keep every earlier answer: a removed answer makes its request `open` again.")
    detail: str
    evidence: list[ClientSourceSpan] | None = None
    focus: str | None = None
    lang: str | None = None
    model: str | None = Field(default=None, description="Exact processing LLM model identifier (for example 'gemini-3.8-flash' or 'claude-sonnet-4-6'). Never pass an OAuth client_id or 'agent_plugin'.")
    renditions: dict[str, str] = Field(default_factory=dict, description="One AsciiDoc body for each template of `rendition_prompts` of extract_read, written with that prompt (keys: the template identifiers). Exactly the requested templates; empty when extract_read gives no `rendition_prompts`.")


# The envelope fields of the agent payload: level -> field -> reason. An envelope field exists because of the transport, not because of the extraction content (EXTRACTION_PATH_PARITY_DESIGN.md Section 9.1). Each field of an agent model that is not in this list must be a field of the reference model of `src/claire/extract/provider.py` (`PT1`, `tests/test_extraction_path_parity.py`).
ENVELOPE_FIELDS: dict[str, dict[str, str]] = {
    "payload": {
        "schema_version": "The version of the payload contract. The server refuses a payload of a different version.",
        "model": "Provenance: the name of the model that the agent used. On the API path the server knows the model of its provider.",
        "detail": "The body of the primary rendition. On the API path a separate provider call (`render_detail`) writes it; the agent sends it in the same payload.",
        "renditions": "The bodies of the additional renditions that the staged document asks for (`rendition_prompts` of `extract_read`). The agent sends them in the same payload as the primary body.",
        "lang": "Document metadata from the agent: the language of its output. The server keeps the value in `documents.meta`; it is not a part of the extraction content.",
        "focus": "The extraction focus of the request. On the API path it is a parameter of the ingest call, kept in `documents.meta`; the agent sends it in the payload and the server keeps it in the same place.",
        "evidence": "Grounding spans of the payload as a whole. The server only checks them against the source text (AED9); they are not extraction content and are not stored.",
        "judgements": "The answers of the agent to the server judgement requests of the dry run (same entity, cross-link, watch; Section 9.3, `J-A`). On the API path the server asks its provider at the same points; the answers are not extraction content.",
    },
    "entity": {
        "entity_id": "A reference to a stored entity of the personal knowledge base that the agent found with `entity_search`. The resolver uses it as the first borderline candidate and as the SAME answer for that candidate; the gates of the resolver can still merge the entity into another entity or create a new entity (dry-run warning `entity_reference_not_used`). It is not extraction content.",
    },
    "relation": {
        "source_id": "A reference to a stored entity as the source endpoint of the relation. It selects an entity; it is not extraction content.",
        "target_id": "A reference to a stored entity as the target endpoint of the relation. It selects an entity; it is not extraction content.",
    },
    "bridge_target": {},
}


class _AtomicConnection(sqlite3.Connection):
    """SQLite connection subclass that defers nested commits until explicit commit_atomic."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._defer_commits = False

    def commit(self) -> None:
        if self._defer_commits:
            return
        super().commit()

    def rollback(self) -> None:
        if self._defer_commits:
            raise RuntimeError("Unexpected rollback() inside atomic transaction")
        super().rollback()

    def begin_atomic(self) -> None:
        self.execute("BEGIN IMMEDIATE")
        self._defer_commits = True

    def commit_atomic(self) -> None:
        self._defer_commits = False
        super().commit()

    def rollback_atomic(self) -> None:
        self._defer_commits = False
        try:
            super().rollback()
        except sqlite3.Error:
            pass


def _open_atomic_conn(db_path: Path | str) -> _AtomicConnection:
    uri = Path(db_path).resolve().as_uri() + "?mode=rw"
    # The same busy timeout as the other connections of the server (`dbm.DB_BUSY_TIMEOUT_SEC`): the dry run also opens this connection when it plans with the earlier extraction rolled back, and a shorter wait made a busy database fail the dry run (`PP2` audit 2).
    conn = sqlite3.connect(uri, uri=True, timeout=dbm.DB_BUSY_TIMEOUT_SEC, check_same_thread=False, factory=_AtomicConnection)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON;")
    conn.execute(f"PRAGMA busy_timeout={int(dbm.DB_BUSY_TIMEOUT_SEC * 1000)};")
    return conn


def _is_opaque_oauth_client_id(value: str | None) -> bool:
    return bool(value and str(value).strip().startswith("claire_mcp_"))


def resolve_oauth_client_name(conn: sqlite3.Connection, oauth_client_id: str | None) -> str | None:
    """Resolve the human-readable OAuth client name from ``oauth_clients``, ``oauth_tokens``, ``authorized_mcp_clients``, or fall back to ``oauth_client_id``.

    ``oauth_clients`` holds dynamically registered clients only. A client with a client ID metadata document (for example Claude Code) has its name only on its tokens.
    """
    cid = str(oauth_client_id or "").strip()
    if not cid:
        return None
    try:
        client = dbm.get_oauth_client(conn, cid)
    except sqlite3.Error:
        client = None
    if client:
        name = str(client.get("client_name") or "").strip()
        if name:
            return name
    try:
        token_row = conn.execute(
            "SELECT client_name FROM oauth_tokens WHERE client_id = ? AND COALESCE(client_name, '') != '' ORDER BY created_at DESC LIMIT 1",
            (cid,),
        ).fetchone()
    except sqlite3.Error:
        token_row = None
    if token_row is not None:
        name = str(token_row["client_name"] or "").strip()
        if name:
            return name
    try:
        row = conn.execute(
            "SELECT display_name FROM authorized_mcp_clients WHERE client_id = ? AND COALESCE(display_name, '') != '' ORDER BY last_seen_at DESC LIMIT 1",
            (cid,),
        ).fetchone()
    except sqlite3.Error:
        row = None
    if row is not None:
        name = str(row["display_name"] or "").strip()
        if name:
            return name
    return cid


def agent_plugin_name(conn: sqlite3.Connection, oauth_client_id: str | None) -> str | None:
    """The name that an agent plugin gave at its OAuth registration (for example ``Codex`` or ``Claude Code``). None when the server has no name for the client.

    The item view shows this name when an extraction has no model name.
    """
    cid = str(oauth_client_id or "").strip()
    name = resolve_oauth_client_name(conn, cid)
    if not name or name == cid or _is_opaque_oauth_client_id(name):
        return None
    return name


def resolve_oauth_client_id(conn: sqlite3.Connection, *, account_id: int | None, credential_id: str | None, credential_kind: str | None) -> str | None:
    """Resolve the OAuth client_id recorded for an active bearer token matching credential_id."""
    if account_id is None or not credential_id or (credential_kind is not None and credential_kind not in ("oauth", "bearer")):
        return None
    try:
        rows = conn.execute(
            "SELECT token, client_id FROM oauth_tokens WHERE account_id=? AND revoked_at IS NULL AND rotated_at IS NULL",
            (int(account_id),),
        ).fetchall()
    except sqlite3.Error:
        return None
    for row in rows:
        digest = hashlib.sha256(str(row["token"]).encode("utf-8")).hexdigest()[:16]
        if digest == credential_id:
            return str(row["client_id"])
    return None


RENDITION_REQUESTS_META_KEY = "rendition_requests"


def request_client_renditions(conn: sqlite3.Connection, *, kb_id: int, document_id: str, templates: list[str]) -> None:
    """Record the additional rendition templates (``concise``, ``academic``) of a document that waits for an agent plugin (DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md Section 5.3 rule 1). The client gets their prompts in ``extract_read`` and submits one body for each. The caller commits."""
    if any(t not in ADDITIONAL_RENDITION_TEMPLATES for t in templates) or len(set(templates)) != len(templates):
        raise ClientExtractionError(400, "invalid_renditions", f"renditions must be distinct values of {list(ADDITIONAL_RENDITION_TEMPLATES)}.")
    row = dbm.get_document_row(conn, document_id, kb_id=kb_id)
    if row is None or (row["extraction_status"] or "extracted") != "pending":
        raise ClientExtractionError(409, "document_not_staged", "Additional renditions of the agent plugin go with a staged document.")
    dbm.update_document_meta(conn, document_id, {RENDITION_REQUESTS_META_KEY: list(templates)}, kb_id=kb_id)


def requested_client_renditions(meta: Any) -> list[str]:
    """The additional rendition templates that the staged document asks for, in the template order."""
    raw = meta.get(RENDITION_REQUESTS_META_KEY) if isinstance(meta, dict) else None
    wanted = {str(t) for t in raw} if isinstance(raw, list) else set()
    return [t for t in ADDITIONAL_RENDITION_TEMPLATES if t in wanted]


def get_extraction_spec() -> dict[str, Any]:
    """Return the deterministic extraction specification, canonical server prompts, ontology rules, and JSON schema.

    The body prompt is the prompt of the 대표 정리본 (rendition template ``standard``, DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md Section 5.2 rules 5 and 6): ``prompt_template`` is the template identifier and ``template_version`` its version. One extraction prompt serves each personal knowledge base: the agent judges the worldview of each entity and each relation in the payload (`agent-extract-v4`, KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 5).
    """
    from ..api.security import INGEST_REQUEST_MAX_BYTES, STAGE_MULTIPART_MAX_BYTES

    ontology_spec = export_ontology_spec()
    prompt_bundle = build_extraction_prompt_bundle(str(ontology_spec["prompt_block"]), template=PRIMARY_RENDITION_TEMPLATE)
    return {
        "schema_version": CLIENT_EXTRACTION_SCHEMA_VERSION,
        "prompt_version": prompt_bundle["prompt_version"],
        "prompt_template": prompt_bundle["template"],
        "template_version": prompt_bundle["template_version"],
        "prompts": prompt_bundle,
        "json_schema": ClientExtractionPayload.model_json_schema(),
        "ontology": ontology_spec,
        "framing_rules": {
            "tag": "untrusted_source_document",
            "attributes": ["nonce", "document_id", "sha256"],
            "default_full_content": True,
            "paging_params": ["offset", "limit", "line_offset", "line_limit"],
        },
        "summary_rules": {
            "plain_text_only": True,
            "reject_markdown_or_adoc": True,
            "reject_mock_placeholder": True,
            "max_chars": _abstract_max_chars(),
        },
        "asciidoc_rules": {
            "format": "adoc",
            "forbid_markdown": ["headings (#)", "fences (```)", "bold (**)", "hr (---)", "blockquote (>)", "inline links ([label](url))"],
            "require_balanced_blocks": ["----", "....", "====", "____", "|===", "****"],
            "forbid_author_line_after_title": True,
            "forbid_leading_original_url": True,
            "allow_math_passthrough": ["[latexmath]", "[stem]"],
        },
        "model_rules": {
            "set_active_model_when_known": True,
            "plain_model_name_only": True,
            "forbid_values": ["claire_mcp_*", "agent_plugin", "agent_client"],
            "examples": ["gemini-3.8-flash", "claude-sonnet-4-6"],
        },
        "embedding_policy": {
            "mode": "option_b_server_side",
            "dual_embed_aed7": True,
        },
        "workflow": {
            "personal_kb_only": True,
            "one_source_per_document": True,
            "forbid_server_http_ingest": True,
            "sequential_per_kb": True,
            "steps": [
                "extract_spec(kb='personal')",
                "extract_stage(...) or extract_queue(status='pending')",
                "extract_claim(document_id=...)",
                "extract_read(document_id=..., claim_token=..., full_content=True) [page until has_more is false]",
                "kb_list() / entity_search(kb='personal') / graph_neighbors(kb='personal')",
                "extract_submit(..., dry_run=True) [resolve all open judgement_requests keeping prior answers]",
                "extract_submit(..., dry_run=False)",
            ],
            "judgement_protocol": {
                "answer_open_only": True,
                "preserve_earlier_answers": True,
                "no_round_limit": True,
                "repeat_dry_run_until_zero_open": True,
                "answer_shapes": {
                    "same_entity": {"prefix": "m_", "fields": ["same_entity"]},
                    "relationship": {"prefix": "r_", "fields": ["relation_type", "direction", "confidence", "reason"]},
                    "watch": {"prefix": "w_", "fields": ["watch_enabled", "watch_interval_days", "watch_reason"]},
                },
            },
        },
        "staging_limits": {
            "supported_file_extensions": [".pdf", ".docx", ".odt", ".html", ".htm", ".md", ".markdown", ".txt", ".rst", ".adoc", ".asciidoc"],
            "plain_text_supported": True,
            "max_stage_file_bytes": MAX_STAGE_FILE_BYTES,
            "max_stage_base64_file_bytes": MAX_STAGE_BASE64_FILE_BYTES,
            "max_request_body_bytes": INGEST_REQUEST_MAX_BYTES,
            "max_multipart_request_body_bytes": STAGE_MULTIPART_MAX_BYTES,
            "recommended_inline_mcp_file_bytes": 204800,
            "default_chunk_limit": DEFAULT_STAGED_CHUNK_LIMIT,
            "default_full_content": True,
            "duplicate_handling": {
                "extracted": "stop_and_confirm_reingest_or_regenerate_or_keep",
                "pending": "proceed_to_claim_and_extract",
                "explicit_reingest_force": True,
            },
            "tombstone_handling": {
                "error_code": "stage_failed",
                "message_marker": "tombstoned",
                "lift_with_force": True,
                "manual_purge_forbidden": True,
            },
        },
        "lease_policy": {
            "default_ttl_seconds": dbm.DEFAULT_STAGED_CLAIM_TTL_SECONDS,
            "min_lease_seconds_exclusive": 0.0,
            "sliding_extension_on_read_and_dry_run": True,
            "monotonic_extension": True,
            "explicit_renew_tool": "extract_claim(document_id=..., claim_token=..., lease_seconds=...)",
            "explicit_renew_http": "POST /api/v1/extraction/sources/{document_id}/renew",
            "new_claim_invalidates_issued_judgements": True,
        },
        "conflict_recovery": {
            "conflict_status": 409,
            "conflict_code": "claim_conflict",
            "force_false_preserves_conflict": True,
            "owning_account_only": True,
            "same_account_force_takeover": {
                "supported": True,
                "requires_claim_token": False,
                "mcp_call": "extract_claim(document_id=..., force=True)",
                "http_v1_call": 'POST /api/v1/extraction/sources/{document_id}/claim {"force": true}',
                "effects": ["issues_new_claim_token", "resets_lease_expires_at", "supersedes_prior_claim_token", "clears_issued_judgement_requests"],
            },
            "explicit_release": {
                "supported": True,
                "claim_token_optional": True,
                "mcp_tool": "extract_release",
                "http_v1_call": "POST /api/v1/extraction/sources/{document_id}/release",
                "legacy_http_call": "POST /api/client-extraction/sources/{document_id}/release",
                "effects": ["clears_claim_token", "clears_lease_expires_at", "clears_claimed_by_client_id", "clears_issued_judgement_requests"],
            },
            "after_recovery": "Re-read if needed and re-run extract_submit(..., dry_run=True) before dry_run=False.",
        },
    }


def _inspect_document_claim_error(conn: sqlite3.Connection, document_id: str, *, kb_id: int, claim_token: str | None, expected_content_hash: str | None = None, require_claim_token: bool = True, now: float | None = None) -> tuple[sqlite3.Row, None] | tuple[None, ClientExtractionError]:
    row = dbm.get_document_row(conn, document_id, kb_id=kb_id)
    if row is None:
        return None, ClientExtractionError(404, "document_not_found", f"Document {document_id!r} was not found in your personal knowledge base.")
    status = str(row["extraction_status"] or "extracted")
    if status != "pending":
        return None, ClientExtractionError(409, "document_not_pending", f"Document {document_id!r} has extraction_status={status!r} and cannot be modified as pending.")
    stamp = time.time() if now is None else float(now)
    row_token = row["claim_token"]
    row_lease = row["lease_expires_at"]
    has_active_lease = bool(row_token and row_lease is not None and float(row_lease) > stamp)
    if require_claim_token:
        if not claim_token:
            return None, ClientExtractionError(409, "claim_required", "An active claim_token is required.")
        if row_token is None:
            return None, ClientExtractionError(409, "claim_required", "Document is not currently claimed.")
        if row_token != claim_token:
            return None, ClientExtractionError(409, "claim_mismatch", "Provided claim_token does not match the active lease.", metadata={"claimed_by_client_id": row["claimed_by_client_id"], "lease_expires_at": row_lease})
        if not has_active_lease:
            return None, ClientExtractionError(409, "lease_expired", "The claim lease has expired; renew or reclaim the source.")
    elif has_active_lease and claim_token != row_token:
        return None, ClientExtractionError(409, "claim_required", "Document has an active claim lease; provide the matching claim_token.", metadata={"claimed_by_client_id": row["claimed_by_client_id"], "lease_expires_at": row_lease})
    if expected_content_hash is not None:
        actual_hash = str(row["content_hash"] or "")
        if not expected_content_hash or expected_content_hash != actual_hash:
            return None, ClientExtractionError(409, "content_hash_mismatch", "Source content_hash changed since claim; aborting optimistic commit.", metadata={"expected_content_hash": expected_content_hash, "actual_content_hash": actual_hash})
    return row, None


_ACCESS_DENIED_HTTP_RE = re.compile(
    r"\b(?:http(?:\s+error|\s+status)?\s*|status(?:\s+code)?\s*)(?:401|403)\b|\b(?:401|403)\s+(?:unauthorized|forbidden)\b",
    re.IGNORECASE,
)
_NOT_FOUND_HTTP_RE = re.compile(
    r"\b(?:http(?:\s+error|\s+status)?\s*|status(?:\s+code)?\s*)404\b|\b404\s+not\s+found\b",
    re.IGNORECASE,
)
_SSRF_REFUSAL_MARKERS = ("ssrf policy violation", "ssrf", "private network", "refused address", "loopback")
_MEDIA_STT_MARKERS = ("stt", "whisper", "transcrib", "youtube", "playlist", "caption", "audio", "video", "vlm")
_VALID_STEP_OUTCOMES = frozenset({"ok", "http_error", "thin", "blocked", "low_quality", "error", "skipped"})
_SAFE_DIAG_STEP_RE = re.compile(r"^(?:static|scrapling|cdp|vlm|adapter:[A-Za-z0-9_.-]{1,56})$")
_SAFE_DIAG_REASON_RE = re.compile(
    r"^(?:http [1-5]\d\d|blocked: [a-z0-9_]+|low_quality: [a-z0-9_]+|thin_content\(len=\d+\)|[A-Za-z_][A-Za-z0-9_]{0,63})$"
)
_STEPS_SUMMARY_RE = re.compile(r";?\s*steps=[^\n]*?\)(?=\s*:(?:\s|$)|\s*$)")
_NON_RECOVERABLE_FAILURE_CLASSES = frozenset({"ssrf_blocked", "tombstoned", "media_unsupported", "access_denied", "not_found"})
_TIMEOUT_MARKERS = ("timeout", "timed out", "deadline")
_SSL_MARKERS = ("ssl_or_browser_error", "ssl_error", "ssl error", "tls error", "certificate verify failed", "certificate error", "net::err_cert", "net::err_ssl")
_PAYWALL_MARKERS = ("paywall_or_login", "paywall", "subscribe to read", "sign in to continue")
_BOT_CHALLENGE_MARKERS = ("bot_challenge", "cloudflare", "captcha", "verify you are human")
_THIN_MARKERS = ("thin_content", "empty_content", "본문 빈약")


def _sanitize_step_diagnostics(raw: Any) -> list[dict[str, Any]]:
    """Return a strictly prose-free list of diagnostic entries from an exception's diagnostics attribute (AED9)."""
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, Mapping):
            continue
        raw_step = item.get("step")
        if not isinstance(raw_step, str):
            continue
        step = raw_step.strip()
        if not _SAFE_DIAG_STEP_RE.fullmatch(step):
            continue
        raw_outcome = item.get("outcome")
        outcome = raw_outcome if isinstance(raw_outcome, str) and raw_outcome in _VALID_STEP_OUTCOMES else "error"
        raw_status = item.get("http_status")
        http_status = raw_status if isinstance(raw_status, int) and not isinstance(raw_status, bool) and 100 <= raw_status <= 599 else None
        raw_reason = item.get("reason")
        reason = raw_reason if isinstance(raw_reason, str) and _SAFE_DIAG_REASON_RE.fullmatch(raw_reason) else None
        out.append({"step": step, "outcome": outcome, "http_status": http_status, "reason": reason})
    return out


def _classify_failure_class(
    primary_reason: str,
    step_diagnostics: list[dict[str, Any]],
    *,
    is_ssrf: bool,
    is_tombstoned: bool,
    is_media_or_stt: bool,
) -> str:
    """Classify a failed URL staging attempt into a deterministic failure_class enum."""
    diag_reasons = [str(d["reason"]).lower() for d in step_diagnostics if d.get("reason")]
    diag_statuses = [int(d["http_status"]) for d in step_diagnostics if isinstance(d.get("http_status"), int)]
    has_2xx_step = any(200 <= s < 300 for s in diag_statuses)
    if is_ssrf:
        return "ssrf_blocked"
    if is_tombstoned:
        return "tombstoned"
    if is_media_or_stt or any(r == "media_unsupported" for r in diag_reasons) or "미디어/비디오" in primary_reason:
        return "media_unsupported"
    if any(m in primary_reason for m in _BOT_CHALLENGE_MARKERS) or any(m in r for r in diag_reasons for m in _BOT_CHALLENGE_MARKERS):
        return "bot_challenge"
    if (
        "access_denied" in primary_reason
        or _ACCESS_DENIED_HTTP_RE.search(primary_reason)
        or any(r == "blocked: access_denied" for r in diag_reasons)
        or (not has_2xx_step and any(s in (401, 403) for s in diag_statuses))
    ):
        return "access_denied"
    if (
        "not_found" in primary_reason
        or _NOT_FOUND_HTTP_RE.search(primary_reason)
        or any(r == "low_quality: not_found" for r in diag_reasons)
        or (not has_2xx_step and 404 in diag_statuses)
    ):
        return "not_found"
    if any(m in primary_reason for m in _PAYWALL_MARKERS) or any(m in r for r in diag_reasons for m in _PAYWALL_MARKERS):
        return "paywall"
    if any(m in primary_reason for m in _SSL_MARKERS) or any(m in r for r in diag_reasons for m in _SSL_MARKERS):
        return "ssl_error"
    if any(m in primary_reason for m in _TIMEOUT_MARKERS) or any(m in r for r in diag_reasons for m in _TIMEOUT_MARKERS):
        return "timeout"
    if any(m in primary_reason for m in _THIN_MARKERS) or any(d.get("outcome") == "thin" for d in step_diagnostics):
        return "thin_content"
    return "fetch_error"


def _build_adapter_recovery(url: str, err_msg: str, *, exc: BaseException | None = None) -> dict[str, Any]:
    """Build structured adapter recovery metadata for a failed http(s) URL staging attempt (AED9)."""
    from .dom_outline import probe_sanitized_dom_outline
    from .fetchers.http import BlockedAddressError
    from .hosts import url_host

    reason_only = (err_msg or "").lower().replace(url.lower(), "")
    primary_reason = _STEPS_SUMMARY_RE.sub("", reason_only)
    step_diagnostics = _sanitize_step_diagnostics(getattr(exc, "diagnostics", None))
    is_ssrf = isinstance(exc, BlockedAddressError) or any(marker in primary_reason for marker in _SSRF_REFUSAL_MARKERS)
    is_tombstoned = "tombstoned" in primary_reason
    is_media_or_stt = any(marker in primary_reason for marker in _MEDIA_STT_MARKERS) or "미디어/비디오" in primary_reason or any(d.get("reason") == "media_unsupported" for d in step_diagnostics)
    failure_class = _classify_failure_class(primary_reason, step_diagnostics, is_ssrf=is_ssrf, is_tombstoned=is_tombstoned, is_media_or_stt=is_media_or_stt)

    eligible = failure_class not in _NON_RECOVERABLE_FAILURE_CLASSES
    outline: dict[str, Any] | None = None
    if eligible:
        try:
            outline = probe_sanitized_dom_outline(url)
        except BlockedAddressError:
            eligible = False
            failure_class = "ssrf_blocked"
            outline = None
        except Exception:  # noqa: BLE001 - outline probe failure must not hide original stage error
            outline = None

    return {
        "eligible": eligible,
        "failed_url": url,
        "host": url_host(url) or "",
        "failure_reason": err_msg,
        "failure_class": failure_class,
        "step_diagnostics": step_diagnostics,
        "guide_tool": "adapter_guide",
        "submit_tool": "adapter_submit",
        "sanitized_dom_outline": outline,
    }


def _finalize_stage_report(
    conn: sqlite3.Connection,
    *,
    report: Any,
    kb_id: int,
    title: str | None,
    source_type: str | None,
    allow_title_update: bool,
    failed_url: str | None = None,
    stage_exc: BaseException | None = None,
) -> dict[str, Any]:
    """Apply optional metadata overrides after staging and format the standard stage response."""
    if report.error:
        err_msg = str(report.error)
        if "tombstoned" in err_msg and "force=True" not in err_msg:
            err_msg = f"{err_msg}. Ask the user whether to lift the tombstone and re-ingest with force=True."
        metadata: dict[str, Any] | None = None
        if failed_url:
            metadata = {"adapter_recovery": _build_adapter_recovery(failed_url, err_msg, exc=stage_exc)}
        raise ClientExtractionError(400, "stage_failed", err_msg, metadata=metadata)

    row = dbm.get_document_row(conn, report.document_id, kb_id=int(kb_id)) if report.document_id else None
    if row is not None and allow_title_update and (title or source_type):
        updates: list[str] = []
        params: list[Any] = []
        if title and not row["title"]:
            updates.append("title=?")
            params.append(str(title).strip())
        if source_type:
            updates.append("source_type=?")
            params.append(str(source_type).strip())
        if updates:
            params.extend([report.document_id, int(kb_id)])
            conn.execute(f"UPDATE documents SET {', '.join(updates)} WHERE id=? AND kb_id=?", tuple(params))
            conn.commit()
            row = dbm.get_document_row(conn, report.document_id, kb_id=int(kb_id))

    doc_title = (str(row["title"]) if row is not None and row["title"] else None) or report.title
    doc_hash = (str(row["content_hash"]) if row is not None and row["content_hash"] else None) or report.content_hash
    doc_status = (str(row["extraction_status"]) if row is not None and row["extraction_status"] else None) or report.extraction_status
    doc_chars = int(row["raw_chars"]) if row is not None and row["raw_chars"] is not None else int(report.raw_chars or 0)
    stage_message = report.message
    if bool(report.duplicate) and doc_status == "extracted" and not stage_message:
        stage_message = f"Document '{report.document_id}' is already extracted in the personal knowledge base. Ask the user whether to re-ingest (overwrite source with force=True), regenerate from stored raw text (extract_stage(document_id='{report.document_id}', force=True)), or keep the existing document."
    return {
        "ok": True,
        "document_id": report.document_id,
        "kb_id": int(kb_id),
        "title": doc_title,
        "source_type": (str(row["source_type"]) if row is not None else report.source_type),
        "extraction_status": doc_status,
        "staged": bool(report.staged),
        "duplicate": bool(report.duplicate),
        "updated": bool(report.updated),
        "content_hash": doc_hash,
        "raw_chars": doc_chars,
        "full_content": True,
        "message": stage_message,
    }


def _sanitize_stage_filename(filename: str) -> str:
    """Validate and extract a safe basename from an uploaded or tool-supplied filename."""
    raw = str(filename or "").strip()
    if not raw or "\x00" in raw or "/" in raw or "\\" in raw or ".." in Path(raw).parts:
        raise ClientExtractionError(400, "invalid_filename", "filename must be a basename without directory paths or '..' segments.")
    safe_name = Path(raw).name.strip()
    if not safe_name or safe_name in {".", ".."}:
        raise ClientExtractionError(400, "invalid_filename", "filename must be a non-empty file name.")
    return safe_name


def stage_source(
    conn: sqlite3.Connection,
    *,
    kb_id: int,
    account_id: int,
    url_or_text: str,
    title: str | None = None,
    source_type: str | None = None,
    full_content: bool = True,
    force: bool = False,
    settings: Any = None,
    data_dir: Path | None = None,
    fetch_fn: Any = None,
) -> dict[str, Any]:
    """Stage full raw source content in the caller personal knowledge base with zero LLM calls. A request of an agent plugin never runs the server API (AED4-rev)."""
    if not isinstance(force, bool):
        raise ClientExtractionError(400, "invalid_force", "force must be a boolean.")
    text_or_url = str(url_or_text or "").strip()
    if not text_or_url:
        raise ClientExtractionError(400, "source_required", "url_or_text must not be empty.")

    prefetched = None
    is_url = text_or_url.startswith(("http://", "https://"))
    if not is_url and (title is not None or source_type is not None):
        fetcher = fetch_fn or default_fetch
        doc = fetcher(text_or_url, full_content=bool(full_content))
        if title:
            doc.title = str(title).strip()
        if source_type:
            doc.source_type = str(source_type).strip()
        if not doc.content_hash and doc.raw_text:
            doc.content_hash = compute_content_hash(doc.raw_text)
        prefetched = doc

    captured_exc: list[BaseException] = []
    wrapped_fetch_fn = fetch_fn
    if is_url:
        def _tracking_fetch(payload: str, **kwargs: Any) -> Any:
            from . import pipeline as pipeline_mod

            base_fn = fetch_fn if fetch_fn is not None else pipeline_mod.default_fetch
            try:
                if kwargs:
                    try:
                        return base_fn(payload, **kwargs)
                    except TypeError:
                        return base_fn(payload)
                return base_fn(payload)
            except BaseException as exc:
                captured_exc.append(exc)
                raise

        wrapped_fetch_fn = _tracking_fetch

    try:
        report = stage_raw(
            text_or_url,
            conn=conn,
            fetch_fn=wrapped_fetch_fn,
            data_dir=data_dir,
            source="mcp_stage",
            prefetched=prefetched,
            full_content=bool(full_content),
            kb_id=int(kb_id),
            settings=settings,
            account_id=int(account_id),
            force=force,
        )
    except FetchError as exc:
        err_msg = str(exc)
        metadata = {"adapter_recovery": _build_adapter_recovery(text_or_url, err_msg, exc=exc)} if is_url else None
        raise ClientExtractionError(400, "stage_failed", err_msg, metadata=metadata) from exc
    return _finalize_stage_report(
        conn,
        report=report,
        kb_id=kb_id,
        title=title,
        source_type=source_type,
        allow_title_update=is_url,
        failed_url=text_or_url if is_url else None,
        stage_exc=captured_exc[-1] if captured_exc else None,
    )


def stage_file_bytes(
    conn: sqlite3.Connection,
    *,
    kb_id: int,
    account_id: int,
    raw_bytes: bytes,
    filename: str,
    title: str | None = None,
    source_type: str | None = None,
    full_content: bool = True,
    force: bool = False,
    settings: Any = None,
    data_dir: Path | None = None,
) -> dict[str, Any]:
    """Parse raw document bytes (PDF, DOCX, ODT, MD, TXT, RST, ADOC, HTML) and stage without server LLM calls."""
    if not isinstance(force, bool):
        raise ClientExtractionError(400, "invalid_force", "force must be a boolean.")
    safe_name = _sanitize_stage_filename(filename)
    if not isinstance(raw_bytes, (bytes, bytearray)) or not raw_bytes:
        raise ClientExtractionError(400, "empty_file", "Uploaded file content must not be empty.")
    data = bytes(raw_bytes)
    if len(data) > MAX_STAGE_FILE_BYTES:
        raise ClientExtractionError(413, "file_too_large", f"File size {len(data)} bytes exceeds limit of {MAX_STAGE_FILE_BYTES} bytes.")

    try:
        doc = fetch_file_bytes(data, filename=safe_name, full_content=bool(full_content), max_bytes=MAX_STAGE_FILE_BYTES)
    except FetchError as exc:
        raise ClientExtractionError(400, "stage_failed", str(exc)) from exc

    if title and str(title).strip():
        doc.title = str(title).strip()
        if doc.source_type not in ("text",):
            doc.content_hash = compute_content_hash(doc.title, doc.raw_text)
    if source_type and str(source_type).strip():
        doc.source_type = str(source_type).strip()
    if doc.meta is None:
        doc.meta = {}
    doc.meta["original_filename"] = safe_name
    doc.meta["byte_length"] = len(data)

    report = stage_raw(
        f"[file] {safe_name}",
        conn=conn,
        data_dir=data_dir,
        source="mcp_stage_file",
        inbox_kind="file",
        file_name=safe_name,
        prefetched=doc,
        full_content=bool(full_content),
        kb_id=int(kb_id),
        settings=settings,
        account_id=int(account_id),
        force=force,
    )
    return _finalize_stage_report(conn, report=report, kb_id=kb_id, title=None, source_type=None, allow_title_update=False)


def stage_file_base64(
    conn: sqlite3.Connection,
    *,
    kb_id: int,
    account_id: int,
    filename: str,
    content_base64: str,
    title: str | None = None,
    source_type: str | None = None,
    full_content: bool = True,
    force: bool = False,
    settings: Any = None,
    data_dir: Path | None = None,
) -> dict[str, Any]:
    """Validate and decode base64 document content, then stage it into the personal knowledge base."""
    if not isinstance(force, bool):
        raise ClientExtractionError(400, "invalid_force", "force must be a boolean.")
    encoded = "".join(str(content_base64 or "").split())
    if not encoded:
        raise ClientExtractionError(400, "invalid_base64", "content_base64 must not be empty.")
    max_encoded_len = ((MAX_STAGE_BASE64_FILE_BYTES + 2) // 3) * 4
    if len(encoded) > max_encoded_len:
        raise ClientExtractionError(
            413,
            "file_too_large",
            f"Encoded base64 file payload exceeds limit of {MAX_STAGE_BASE64_FILE_BYTES} bytes; use multipart/form-data on /stage for files up to {MAX_STAGE_FILE_BYTES} bytes.",
        )
    try:
        decoded = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ClientExtractionError(400, "invalid_base64", f"content_base64 is not valid base64: {exc}") from exc
    if len(decoded) > MAX_STAGE_BASE64_FILE_BYTES:
        raise ClientExtractionError(
            413,
            "file_too_large",
            f"Decoded base64 file size {len(decoded)} bytes exceeds limit of {MAX_STAGE_BASE64_FILE_BYTES} bytes; use multipart/form-data on /stage for files up to {MAX_STAGE_FILE_BYTES} bytes.",
        )
    return stage_file_bytes(
        conn,
        kb_id=kb_id,
        account_id=account_id,
        raw_bytes=decoded,
        filename=filename,
        title=title,
        source_type=source_type,
        full_content=full_content,
        force=force,
        settings=settings,
        data_dir=data_dir,
    )


def restage_existing_source(
    conn: sqlite3.Connection,
    *,
    kb_id: int,
    account_id: int,
    document_id: str,
    refetch: bool = False,
    title: str | None = None,
    source_type: str | None = None,
    full_content: bool = True,
    settings: Any = None,
    data_dir: Path | None = None,
    fetch_fn: Any = None,
) -> dict[str, Any]:
    """Re-open an existing personal KB document for Agent Plugin extraction, optionally refetching its source URL."""
    doc_id = str(document_id or "").strip()
    if not doc_id:
        raise ClientExtractionError(400, "document_id_required", "document_id is required.")
    if not isinstance(refetch, bool):
        raise ClientExtractionError(400, "invalid_refetch", "refetch must be a boolean.")
    row = dbm.get_document_row(conn, doc_id, kb_id=int(kb_id))
    if row is None:
        raise ClientExtractionError(404, "document_not_found", f"Document {doc_id!r} was not found in your personal knowledge base.")

    if refetch:
        target_url = str(row["url"] or row["canonical_url"] or "").strip()
        if not target_url.startswith(("http://", "https://")):
            raise ClientExtractionError(400, "refetch_url_missing", f"Document {doc_id!r} has no http(s) URL to refetch; omit refetch or set refetch=False to regenerate from stored raw_text.")
        dbm.remove_tombstones(
            conn,
            doc_id=doc_id,
            url=target_url,
            canonical_url=str(row["canonical_url"] or "") or None,
            content_hash=str(row["content_hash"] or "") or None,
            kb_id=int(kb_id),
        )
        fetcher = fetch_fn or default_fetch
        fetch_settings_scope = _fetch_settings_for_staging(settings)
        try:
            with bound_fetch_settings(fetch_settings_scope):
                try:
                    doc = fetcher(target_url, full_content=bool(full_content))
                except TypeError:
                    doc = fetcher(target_url)
        except Exception as exc:  # noqa: BLE001
            err_msg = str(exc)
            raise ClientExtractionError(400, "stage_failed", err_msg, metadata={"adapter_recovery": _build_adapter_recovery(target_url, err_msg, exc=exc)}) from exc

        try:
            old_meta = json.loads(row["meta"] or "{}") if row["meta"] else {}
        except Exception:
            old_meta = {}
        preserve_presentation_history(old_meta, doc)
        if not doc.content_hash:
            doc.content_hash = compute_content_hash(doc.raw_text or doc.title or "")
        if title is not None and str(title).strip():
            doc.title = str(title).strip()
        if source_type is not None and str(source_type).strip():
            doc.source_type = str(source_type).strip()
        if doc.meta is None:
            doc.meta = {}
        if full_content:
            doc.meta["full_content"] = True
        doc.meta["renditions_stale"] = True
        doc.id = doc_id
        try:
            _store_required_doc_attachments(doc, data_dir)
        except Exception as exc:  # noqa: BLE001
            raise ClientExtractionError(400, "stage_failed", f"attachment_store_failed: {type(exc).__name__}: {exc}") from exc
        raw_chars_val = len(doc.raw_text or "")
        from ..translation.detect import resolve_content_language

        doc.lang = resolve_content_language(doc.lang, f"{doc.title or ''}\n{doc.raw_text or ''}", format="plain")
        dbm.update_document_content(
            conn,
            doc_id,
            title=doc.title,
            raw_text=doc.raw_text,
            content_hash=doc.content_hash,
            fetched_at=doc.fetched_at,
            source_type=doc.source_type,
            partial=doc.partial,
            meta=doc.meta,
            kb_id=int(kb_id),
            extraction_status="pending",
            raw_chars=raw_chars_val,
            clear_claim=True,
            lang=doc.lang,
        )
        if data_dir is not None:
            try:
                from ..store.raw import save_artifact

                save_artifact(data_dir, doc_id, doc.raw_text)
            except Exception:  # noqa: BLE001
                pass
        _download_doc_images(conn, doc, data_dir, kb_id=int(kb_id))
        updated_row = dbm.get_document_row(conn, doc_id, kb_id=int(kb_id)) or row
        return {
            "ok": True,
            "document_id": doc_id,
            "kb_id": int(kb_id),
            "title": str(updated_row["title"]) if updated_row["title"] else doc.title,
            "source_type": str(updated_row["source_type"]) if updated_row["source_type"] else doc.source_type,
            "extraction_status": "pending",
            "staged": True,
            "duplicate": False,
            "updated": True,
            "content_hash": str(updated_row["content_hash"] or doc.content_hash),
            "raw_chars": int(updated_row["raw_chars"]) if updated_row["raw_chars"] is not None else raw_chars_val,
            "full_content": True,
            "message": "Raw content refreshed; queued for Agent Plugin re-extraction",
        }

    raw_text = str(row["raw_text"] or "")
    if not raw_text.strip():
        raise ClientExtractionError(400, "raw_text_missing", f"Document {doc_id!r} has no stored raw_text available for re-extraction.")

    doc_hash = str(row["content_hash"] or "").strip() or compute_content_hash(raw_text)
    doc_chars = int(row["raw_chars"]) if row["raw_chars"] is not None else len(raw_text)
    assignments = ["extraction_status='pending'", "content_hash=?", "raw_chars=?", "claim_token=NULL", "lease_expires_at=NULL", "claimed_by_client_id=NULL"]
    params: list[Any] = [doc_hash, doc_chars]
    if title is not None and str(title).strip():
        assignments.append("title=?")
        params.append(str(title).strip())
    if source_type is not None and str(source_type).strip():
        assignments.append("source_type=?")
        params.append(str(source_type).strip())
    params.extend([doc_id, int(kb_id)])
    conn.execute(f"UPDATE documents SET {', '.join(assignments)} WHERE id=? AND kb_id=?", tuple(params))
    # The UPDATE ends the claim; the judgement request ids that the server issued for it go in the same commit (`PO9` option C).
    dbm.delete_client_judgement_requests(conn, doc_id)
    conn.commit()
    updated_row = dbm.get_document_row(conn, doc_id, kb_id=int(kb_id)) or row
    return {
        "ok": True,
        "document_id": doc_id,
        "kb_id": int(kb_id),
        "title": str(updated_row["title"]) if updated_row["title"] else None,
        "source_type": str(updated_row["source_type"]) if updated_row["source_type"] else None,
        "extraction_status": "pending",
        "staged": True,
        "duplicate": False,
        "updated": True,
        "content_hash": doc_hash,
        "raw_chars": doc_chars,
        "full_content": True,
        "message": "Existing source queued for Agent Plugin re-extraction",
    }


def list_staged_sources(conn: sqlite3.Connection, *, kb_id: int, account_id: int, status: str | None = "pending", limit: int = 50, now: float | None = None) -> dict[str, Any]:
    """List staged documents for the caller personal knowledge base."""
    if status is not None and status not in dbm.DOCUMENT_EXTRACTION_STATUSES:
        raise ClientExtractionError(400, "invalid_status", f"Unsupported extraction_status filter {status!r}.")
    try:
        capped = int(limit)
    except (TypeError, ValueError) as exc:
        raise ClientExtractionError(400, "invalid_limit", "limit must be an integer.") from exc
    if capped < 1 or capped > 500:
        raise ClientExtractionError(400, "invalid_limit", "limit must be between 1 and 500.")
    sources = dbm.list_staged_documents(conn, kb_id=int(kb_id), account_id=int(account_id), status=status, limit=capped, now=now)
    return {"kb_id": int(kb_id), "status": status, "count": len(sources), "sources": sources}


def _sqlite_main_db_path(conn: sqlite3.Connection) -> str | None:
    """Return the filesystem path of the primary SQLite database attached to ``conn``, or None for in-memory DBs."""
    try:
        rows = conn.execute("PRAGMA database_list").fetchall()
    except sqlite3.Error:
        return None
    for row in rows:
        try:
            name = row["name"] if isinstance(row, sqlite3.Row) else row[1]
            file_path = row["file"] if isinstance(row, sqlite3.Row) else row[2]
        except (IndexError, KeyError, TypeError):
            continue
        if name == "main" and file_path:
            return str(file_path)
    return None


def _slide_staged_claim_lease(
    conn: sqlite3.Connection | None,
    *,
    db_path: Path | str | None = None,
    kb_id: int,
    account_id: int | None = None,
    document_id: str,
    claim_token: str | None,
    current_lease: float | None = None,
    lease_seconds: float | int = dbm.DEFAULT_STAGED_CLAIM_TTL_SECONDS,
    now: float | None = None,
    fail_if_lost: bool = False,
) -> float | None:
    """Extend an active claim lease monotonically without shrinking an existing longer lease."""
    if not claim_token:
        return float(current_lease) if current_lease is not None else None
    stamp = time.time() if now is None else float(now)
    ttl = float(lease_seconds)
    target_expires = stamp + ttl
    if current_lease is not None and float(current_lease) >= target_expires:
        return float(current_lease)

    def _run_renew(rw_conn: sqlite3.Connection) -> dict[str, Any] | None:
        return dbm.renew_staged_document_claim(rw_conn, document_id, claim_token, kb_id=int(kb_id), account_id=int(account_id) if account_id is not None else None, lease_seconds=ttl, now=stamp)

    renewed: dict[str, Any] | None = None
    if db_path is not None:
        rw_conn = dbm.connect_existing(db_path)
        try:
            renewed = _run_renew(rw_conn)
            if renewed is None and fail_if_lost:
                _, race_err = _inspect_document_claim_error(rw_conn, document_id, kb_id=int(kb_id), claim_token=claim_token, require_claim_token=True, now=stamp)
                raise race_err or ClientExtractionError(409, "claim_conflict", "Document claim state changed before commit.")
        finally:
            rw_conn.close()
    elif conn is not None:
        try:
            renewed = _run_renew(conn)
        except sqlite3.OperationalError:
            db_file = _sqlite_main_db_path(conn)
            if db_file:
                rw_conn = dbm.connect_existing(db_file)
                try:
                    renewed = _run_renew(rw_conn)
                finally:
                    rw_conn.close()
    if renewed is not None and renewed.get("lease_expires_at") is not None:
        return float(renewed["lease_expires_at"])
    return float(current_lease) if current_lease is not None else None


def claim_staged_source(
    conn: sqlite3.Connection,
    *,
    kb_id: int,
    account_id: int,
    document_id: str,
    client_id: str | None = None,
    lease_seconds: float | int = dbm.DEFAULT_STAGED_CLAIM_TTL_SECONDS,
    now: float | None = None,
    force: bool = False,
    theme_svc: Any = None,
    kb_settings: Any = None,
    root_settings: Any = None,
    root_provider: Any = None,
) -> dict[str, Any]:
    """Acquire an exclusive short-TTL claim lease on a pending staged document, re-open an extracted/failed document when force=True, or take over an active lease owned by the same account when force=True."""
    doc_id = str(document_id or "").strip()
    if not doc_id:
        raise ClientExtractionError(400, "document_id_required", "document_id is required.")
    if not isinstance(force, bool):
        raise ClientExtractionError(400, "invalid_force", "force must be a boolean.")
    if isinstance(lease_seconds, bool) or not math.isfinite(float(lease_seconds)) or float(lease_seconds) <= 0:
        raise ClientExtractionError(400, "invalid_lease_seconds", "lease_seconds must be positive.")
    _, impossible = dbm._staging_kb_scope(conn, kb_id=int(kb_id), account_id=int(account_id))
    if impossible:
        raise ClientExtractionError(404, "document_not_found", f"Document {doc_id!r} was not found in your personal knowledge base.")
    if any(x is not None for x in (theme_svc, kb_settings, root_settings, root_provider)):
        check_embed_provider_ready(theme_svc=theme_svc, kb_settings=kb_settings, root_settings=root_settings, root_provider=root_provider)
    if force:
        row = dbm.get_document_row(conn, doc_id, kb_id=int(kb_id))
        if row is None:
            raise ClientExtractionError(404, "document_not_found", f"Document {doc_id!r} was not found in your personal knowledge base.")
        raw_text = str(row["raw_text"] or "")
        if not raw_text.strip():
            raise ClientExtractionError(400, "raw_text_missing", f"Document {doc_id!r} has no stored raw_text available for re-extraction.")
        if not str(row["content_hash"] or "").strip() or row["raw_chars"] is None:
            doc_hash = str(row["content_hash"] or "").strip() or compute_content_hash(raw_text)
            doc_chars = int(row["raw_chars"]) if row["raw_chars"] is not None else len(raw_text)
            conn.execute("UPDATE documents SET content_hash=?, raw_chars=? WHERE id=? AND kb_id=?", (doc_hash, doc_chars, doc_id, int(kb_id)))
            conn.commit()
    claimed = dbm.claim_staged_document(conn, doc_id, kb_id=int(kb_id), account_id=int(account_id), client_id=client_id, lease_seconds=float(lease_seconds), now=now, allow_reextract=force)
    if claimed is None:
        row = dbm.get_document_row(conn, doc_id, kb_id=int(kb_id))
        if row is None:
            raise ClientExtractionError(404, "document_not_found", f"Document {doc_id!r} was not found in your personal knowledge base.")
        status = str(row["extraction_status"] or "extracted")
        if status != "pending":
            raise ClientExtractionError(409, "document_not_pending", f"Document {doc_id!r} has extraction_status={status!r}.")
        raise ClientExtractionError(
            409,
            "claim_conflict",
            f"Document {doc_id!r} is already claimed by another active lease.",
            metadata={"claimed_by_client_id": row["claimed_by_client_id"], "lease_expires_at": row["lease_expires_at"]},
        )
    claimed["expected_content_hash"] = claimed.get("content_hash")
    return claimed


def release_staged_claim(
    conn: sqlite3.Connection,
    *,
    kb_id: int,
    account_id: int,
    document_id: str,
    claim_token: str | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Explicitly release an active same-account claim lease on a pending staged document."""
    doc_id = str(document_id or "").strip()
    if not doc_id:
        raise ClientExtractionError(400, "document_id_required", "document_id is required.")
    token_arg: str | None = None
    if claim_token is not None:
        if not isinstance(claim_token, str) or not claim_token.strip():
            raise ClientExtractionError(400, "invalid_claim_token", "claim_token must be a non-empty string when provided.")
        token_arg = claim_token.strip()
    _, impossible = dbm._staging_kb_scope(conn, kb_id=int(kb_id), account_id=int(account_id))
    if impossible:
        raise ClientExtractionError(404, "document_not_found", f"Document {doc_id!r} was not found in your personal knowledge base.")
    released = dbm.release_staged_document_claim(conn, doc_id, kb_id=int(kb_id), account_id=int(account_id), claim_token=token_arg, now=now)
    if released is None:
        row = dbm.get_document_row(conn, doc_id, kb_id=int(kb_id))
        if row is None:
            raise ClientExtractionError(404, "document_not_found", f"Document {doc_id!r} was not found in your personal knowledge base.")
        status = str(row["extraction_status"] or "extracted")
        if status != "pending":
            raise ClientExtractionError(409, "document_not_pending", f"Document {doc_id!r} has extraction_status={status!r}.")
        if token_arg is not None and row["claim_token"] is not None and row["claim_token"] != token_arg:
            raise ClientExtractionError(
                409,
                "claim_mismatch",
                "Provided claim_token does not match the active lease.",
                metadata={"claimed_by_client_id": row["claimed_by_client_id"], "lease_expires_at": row["lease_expires_at"]},
            )
        raise ClientExtractionError(409, "claim_conflict", "Unable to release staged claim.")
    return released


def renew_staged_claim(conn: sqlite3.Connection, *, kb_id: int, account_id: int, document_id: str, claim_token: str, lease_seconds: float | int = dbm.DEFAULT_STAGED_CLAIM_TTL_SECONDS, now: float | None = None) -> dict[str, Any]:
    """Extend an active claim lease while the token matches and has not expired."""
    doc_id = str(document_id or "").strip()
    if not doc_id:
        raise ClientExtractionError(400, "document_id_required", "document_id is required.")
    if isinstance(lease_seconds, bool) or not math.isfinite(float(lease_seconds)) or float(lease_seconds) <= 0:
        raise ClientExtractionError(400, "invalid_lease_seconds", "lease_seconds must be positive.")
    renewed = dbm.renew_staged_document_claim(conn, doc_id, claim_token, kb_id=int(kb_id), account_id=int(account_id), lease_seconds=float(lease_seconds), now=now)
    if renewed is None:
        _, err = _inspect_document_claim_error(conn, doc_id, kb_id=int(kb_id), claim_token=claim_token, require_claim_token=True, now=now)
        if err is not None:
            raise err
        raise ClientExtractionError(409, "claim_conflict", "Unable to renew staged claim.")
    return renewed


def get_staged_source(
    conn: sqlite3.Connection,
    *,
    kb_id: int,
    account_id: int,
    document_id: str,
    claim_token: str | None = None,
    offset: int = 0,
    limit: int | None = None,
    full_content: bool = True,
    line_offset: int | None = None,
    line_limit: int | None = None,
    now: float | None = None,
    db_path: Path | str | None = None,
    lease_seconds: float | int = dbm.DEFAULT_STAGED_CLAIM_TTL_SECONDS,
) -> dict[str, Any]:
    """Read staged source text wrapped in nonce-bound AED9 tags with char or line paging, sliding an active claim lease."""
    doc_id = str(document_id or "").strip()
    if not doc_id:
        raise ClientExtractionError(400, "document_id_required", "document_id is required.")
    if int(offset) < 0:
        raise ClientExtractionError(400, "invalid_offset", "offset must be non-negative.")
    if limit is not None and int(limit) <= 0:
        raise ClientExtractionError(400, "invalid_limit", "limit must be positive.")
    if line_offset is not None and int(line_offset) < 0:
        raise ClientExtractionError(400, "invalid_line_offset", "line_offset must be non-negative.")
    if line_limit is not None and int(line_limit) <= 0:
        raise ClientExtractionError(400, "invalid_line_limit", "line_limit must be positive.")

    doc_row, err = _inspect_document_claim_error(
        conn,
        doc_id,
        kb_id=int(kb_id),
        claim_token=claim_token,
        require_claim_token=claim_token is not None,
        now=now,
    )
    if err is not None:
        raise err

    max_chars: int | None = int(limit) if limit is not None else (None if full_content else DEFAULT_STAGED_CHUNK_LIMIT)
    staged = dbm.get_staged_document(
        conn,
        doc_id,
        kb_id=int(kb_id),
        account_id=int(account_id),
        claim_token=claim_token,
        offset=0 if (line_offset is not None or line_limit is not None) else int(offset),
        max_chars=None if (line_offset is not None or line_limit is not None) else max_chars,
        now=now,
    )
    if staged is None:
        raise ClientExtractionError(404, "document_not_found", f"Document {doc_id!r} was not found.")

    updated_lease: float | None = staged.get("lease_expires_at")
    if claim_token is not None:
        current_lease = doc_row["lease_expires_at"] if doc_row is not None else updated_lease
        updated_lease = _slide_staged_claim_lease(
            conn,
            db_path=db_path,
            kb_id=int(kb_id),
            account_id=int(account_id),
            document_id=doc_id,
            claim_token=claim_token,
            current_lease=current_lease,
            lease_seconds=lease_seconds,
            now=now,
        )

    raw_chunk = str(staged.get("raw_text") or "")
    total_chars = int(staged.get("total_chars") or len(raw_chunk))
    eff_offset = int(staged.get("offset") or 0)
    returned_chars = int(staged.get("returned_chars") or len(raw_chunk))
    next_offset = staged.get("next_offset")
    has_more = bool(staged.get("has_more"))
    line_meta: dict[str, Any] = {}

    if line_offset is not None or line_limit is not None:
        lines = raw_chunk.splitlines(keepends=True)
        l_start = max(0, int(line_offset or 0))
        l_slice = lines[l_start:] if line_limit is None else lines[l_start:l_start + int(line_limit)]
        raw_chunk = "".join(l_slice)
        eff_offset = sum(len(x) for x in lines[:l_start])
        returned_chars = len(raw_chunk)
        has_more = (l_start + len(l_slice)) < len(lines)
        next_line = (l_start + len(l_slice)) if has_more else None
        next_offset = (eff_offset + returned_chars) if has_more else None
        line_meta = {
            "line_offset": l_start,
            "line_limit": line_limit,
            "total_lines": len(lines),
            "returned_lines": len(l_slice),
            "next_line_offset": next_line,
        }

    sha256_val = str(staged.get("content_hash") or compute_content_hash(str(staged.get("raw_text") or "")))
    nonce, warning, framed = frame_untrusted_source(raw_text=raw_chunk, document_id=doc_id, sha256=sha256_val)
    result: dict[str, Any] = {
        "document_id": doc_id,
        "kb_id": int(staged["kb_id"]),
        "url": staged.get("url"),
        "canonical_url": staged.get("canonical_url"),
        "title": staged.get("title"),
        "author": staged.get("author"),
        "published_at": staged.get("published_at"),
        "fetched_at": staged.get("fetched_at"),
        "source_type": staged.get("source_type"),
        "lang": staged.get("lang"),
        "partial": bool(staged.get("partial")),
        "extraction_status": staged.get("extraction_status"),
        "content_hash": sha256_val,
        "expected_content_hash": sha256_val,
        "raw_chars": int(staged.get("raw_chars") or total_chars),
        "total_chars": total_chars,
        "offset": eff_offset,
        "limit": limit,
        "returned_chars": returned_chars,
        "next_offset": next_offset,
        "has_more": has_more,
        "full_content": bool(full_content),
        "nonce": nonce,
        "framing_tag": "untrusted_source_document",
        "security_warning": warning,
        "content": framed,
    }
    if updated_lease is not None:
        result["lease_expires_at"] = float(updated_lease)
    if line_meta:
        result.update(line_meta)
    staged_meta = staged.get("meta") if isinstance(staged.get("meta"), dict) else {}
    if eff_offset == 0 and (line_offset or 0) == 0:
        result["reference_lexicon"] = layer_lexicon.build_reference_lexicon(
            conn,
            int(kb_id),
            title=staged.get("title"),
            raw_text=str(staged.get("raw_text") or ""),
        )
        meta_images = staged_meta.get("images") or []
        meta_focus = str(staged_meta.get("focus") or "").strip() or None
        is_merged = bool(staged_meta.get("extra_sources"))
        wanted = requested_client_renditions(staged_meta)
        if wanted:
            # One prompt for each additional rendition; the submit has one body for each (Section 5.2 rule 5).
            result["rendition_prompts"] = {t: rendition_template(t).build_instructions(images=meta_images if isinstance(meta_images, list) else None, merged=is_merged, scale=1) for t in wanted}
        if (isinstance(meta_images, list) and meta_images) or meta_focus or is_merged:
            result["render_detail_prompt"] = rendition_template(PRIMARY_RENDITION_TEMPLATE).build_instructions(
                images=meta_images if isinstance(meta_images, list) else None,
                merged=is_merged,
                scale=1,
                focus=meta_focus,
            )
    return result


def _validate_model(model: str | None, errors: list[dict[str, str]]) -> str | None:
    if model is None:
        return None
    stripped = str(model).strip()
    if not stripped:
        return None
    if len(stripped) > MAX_MODEL_NAME_LEN or any(ord(ch) < 32 for ch in stripped) or _is_opaque_oauth_client_id(stripped) or stripped.lower() in ("agent_plugin", "agent_client"):
        errors.append({"field": "model", "code": "model_invalid", "message": f"model must be a single-line model name (max {MAX_MODEL_NAME_LEN} chars), not an OAuth client_id or 'agent_plugin'."})
        return None
    return stripped


# The answer model of each judgement kind (`dbm.CLIENT_JUDGEMENT_REQUEST_KINDS`; the kind of an id is the kind that the server recorded when it issued the id).
_JUDGEMENT_ANSWER_MODELS: dict[str, type[BaseModel]] = {
    "same_entity": ClientSameEntityAnswer,
    "relationship": ClientRelationshipAnswer,
    "watch": ClientWatchAnswer,
}


def judgement_answers(judgements: Mapping[str, ClientJudgementAnswer], issued: Mapping[str, str]) -> tuple[dict[str, es.JudgementAnswer], list[dict[str, str]]]:
    """Check the answers of the payload against the judgement request ids that the server issued for the claim (``issued``: ``{request_id: kind}``, owner decision `PO9` option C), and change them into the answers of `extraction_store.AgentJudgements`.

    Errors (dry-run errors; HTTP 422 at the commit): ``unknown_judgement_request`` for an id that the server did not issue for this claim; ``judgement_kind_mismatch`` for an answer that does not have the model of the kind of its id (``same_entity`` for ``m_``, ``relationship`` for ``r_``, ``watch`` for ``w_``); ``invalid_judgement_relation_type`` for a relation type that is not a seed relation type (Section 9.3 item 1). An issued id that the run does not ask is not an error: its answer has no effect, and the run records it as ``agent_unused``.

    A relationship answer with a relation type has ``has_relation`` True; with null it has no relation. A watch answer without a reason has the reason ``""``.
    """
    answers: dict[str, es.JudgementAnswer] = {}
    errors: list[dict[str, str]] = []
    for request_id, answer in judgements.items():
        item = f"judgements.{request_id}"
        kind = issued.get(request_id)
        if kind is None:
            errors.append({"field": item, "code": "unknown_judgement_request", "message": f"The server did not issue the judgement request {request_id!r} for this claim. Answer only the request_id values of judgement_requests from a dry run of this claim."})
            continue
        expected = _JUDGEMENT_ANSWER_MODELS.get(kind)
        if expected is None or not isinstance(answer, expected):
            errors.append({"field": item, "code": "judgement_kind_mismatch", "message": f"The request {request_id!r} is a {kind} request; its answer must have the fields of {expected.__name__ if expected is not None else kind}."})
            continue
        if isinstance(answer, ClientSameEntityAnswer):
            answers[request_id] = answer.same_entity
        elif isinstance(answer, ClientRelationshipAnswer):
            relation_type: str | None = None
            if answer.relation_type is not None:
                canonical, not_seed = classify_relation_type(answer.relation_type)
                if not_seed:
                    errors.append({"field": f"{item}.relation_type", "code": "invalid_judgement_relation_type", "message": f"relation_type {answer.relation_type!r} is not a seed RelationType; use a seed RelationType or null for no relation."})
                    continue
                relation_type = canonical
            answers[request_id] = RelationJudgement(has_relation=relation_type is not None, relation_type=relation_type, direction=answer.direction, reason=answer.reason, confidence=answer.confidence)
        elif isinstance(answer, ClientWatchAnswer):
            answers[request_id] = WatchClassification(watch=answer.watch_enabled, interval_days=answer.watch_interval_days, reason=answer.watch_reason or "")
    return answers, errors


def agent_watch_gate(*, staged_inbox: bool, inbox_source: str | None, partial: bool, renditions_stale: bool) -> bool:
    """The watch gate of the agent path, the gate of the API path (`D7`, interpretation 16): the commit asks the watch question only for a new ingest (``staged_inbox``: the document has a staged inbox row; a re-extraction from the stored text has none, as a regeneration on the API path), not for a partial document, not for an inbox source with a prefix of `extraction_store.WATCH_EXCLUDED_SOURCE_PREFIXES`, and not for a refresh of an existing document with new content (``renditions_stale``: the staging wrote new content into an existing document)."""
    if not staged_inbox or partial or renditions_stale:
        return False
    return not str(inbox_source or "").startswith(es.WATCH_EXCLUDED_SOURCE_PREFIXES)


def _validate_summary(summary: str, errors: list[dict[str, str]], warnings: list[dict[str, str]]) -> str:
    """Check the format and maximum length of the summary and return the stored text.

    The four checks below are envelope checks of the payload format (EXTRACTION_PATH_PARITY_DESIGN.md interpretation 6). The agent path has no quality verdict gate (owner decision `PO4` (b)): it stores `clean_plain_summary` of the summary, as `GeminiProvider` does on the API path. A summary that is empty after the clean-up is stored empty, as on the API path, and the dry run gives the warning `summary_empty_after_clean`.
    """
    raw = str(summary or "")
    stripped = raw.strip()
    if not stripped:
        errors.append({"field": "summary", "code": "summary_empty", "message": "summary must not be empty."})
        return ""
    if stripped.upper().startswith("[MOCK]"):
        errors.append({"field": "summary", "code": "summary_mock_placeholder", "message": "summary must not contain placeholder [MOCK] markers."})
        return ""
    if _ASCIIDOC_FENCE_RE.search(stripped) or _MARKDOWN_HEADING_RE.match(stripped) or _MARKDOWN_BOLD_RE.search(stripped) or _MARKDOWN_LINK_RE.search(stripped) or re.match(r"^\s*=+\s+\S", stripped):
        errors.append({"field": "summary", "code": "summary_markup_leak", "message": "summary must be plain prose without Markdown or AsciiDoc markup."})
        return ""
    cleaned = clean_plain_summary(stripped)
    if not cleaned:
        warnings.append({"field": "summary", "code": "summary_empty_after_clean", "message": "summary is empty after plain-text normalization (metadata lines such as 'Author:' or 'Source:' are removed); the document is stored without a summary. Write the summary as plain prose."})
        return cleaned
    max_chars = _abstract_max_chars()
    if len(cleaned) > max_chars:
        errors.append({"field": "summary", "code": "summary_too_long", "message": f"summary must be at most {max_chars} characters (got {len(cleaned)})."})
        return ""
    return cleaned


def _validate_asciidoc_detail(detail: str, errors: list[dict[str, str]]) -> tuple[str, str]:
    raw = str(detail or "").strip()
    if not raw:
        errors.append({"field": "detail", "code": "detail_empty", "message": "detail must not be empty."})
        return "", ""
    if _HTML_SCRIPT_RE.search(raw):
        errors.append({"field": "detail", "code": "detail_unsafe_script", "message": "detail must not contain script tags or javascript: URLs."})
        return "", ""

    lines = raw.splitlines()
    title_idx = next((idx for idx, line in enumerate(lines) if line.strip()), None)
    if title_idx is not None and re.match(r"^=\s+\S", lines[title_idx].strip()):
        next_idx = title_idx + 1
        if next_idx < len(lines) and lines[next_idx].strip() and not lines[next_idx].lstrip().startswith((":", "==", "//", "[")):
            errors.append({"field": "detail", "code": "detail_author_line_leak", "message": "Do not place an author or body line directly beneath '= Title' without a blank line."})

    block_stack: list[str] = []
    delimiter_tokens = {"----", "....", "====", "____", "****", "++++"}
    prev_nonempty = ""
    for idx, line in enumerate(lines):
        s = line.strip()
        if _ASCIIDOC_FENCE_RE.match(line):
            errors.append({"field": "detail", "code": "markdown_fence_leak", "message": f"Markdown triple-backtick fence found at line {idx + 1}; use AsciiDoc [source,lang] with '----'."})
            if s:
                prev_nonempty = s
            continue
        if s == "++++":
            if block_stack and block_stack[-1] == "++++":
                block_stack.pop()
            else:
                if not re.match(r"^\[(?:latexmath|stem)(?:,[^\]]*)?\]$", prev_nonempty, re.IGNORECASE):
                    errors.append({"field": "detail", "code": "detail_passthrough_forbidden", "message": f"Raw AsciiDoc passthrough '++++' is forbidden at line {idx + 1}."})
                block_stack.append("++++")
            prev_nonempty = s
            continue
        if s in delimiter_tokens:
            if block_stack and block_stack[-1] == s:
                block_stack.pop()
            else:
                block_stack.append(s)
            prev_nonempty = s
            continue
        if s == "|===":
            if block_stack and block_stack[-1] == "|===":
                block_stack.pop()
            else:
                block_stack.append("|===")
            prev_nonempty = s
            continue
        in_verbatim = bool(block_stack and block_stack[-1] in ("----", "....", "++++"))
        if in_verbatim:
            if s:
                prev_nonempty = s
            continue
        if _MARKDOWN_HEADING_RE.match(line):
            errors.append({"field": "detail", "code": "markdown_heading_leak", "message": f"Markdown '#' heading found at line {idx + 1}; use AsciiDoc '= '/'== '."})
        if _MARKDOWN_BOLD_RE.search(line):
            errors.append({"field": "detail", "code": "markdown_bold_leak", "message": f"Markdown '**bold**' syntax found at line {idx + 1}; use AsciiDoc '*bold*'."})
        if _MARKDOWN_HR_RE.match(line):
            errors.append({"field": "detail", "code": "markdown_hr_leak", "message": f"Markdown '---' rule found at line {idx + 1}; use AsciiDoc \"'''\"."})
        if _MARKDOWN_BLOCKQUOTE_RE.match(line):
            errors.append({"field": "detail", "code": "markdown_blockquote_leak", "message": f"Markdown '>' blockquote found at line {idx + 1}; use AsciiDoc '[quote]' + '____'."})
        if _MARKDOWN_LINK_RE.search(line):
            errors.append({"field": "detail", "code": "markdown_link_leak", "message": f"Markdown link '[label](url)' found at line {idx + 1}; use AsciiDoc 'https://...[label]'."})
        if s:
            prev_nonempty = s

    if block_stack:
        errors.append({"field": "detail", "code": "unclosed_adoc_block", "message": f"Unclosed AsciiDoc delimited block(s): {', '.join(block_stack)}."})

    cleaned = sanitize_rendered_detail(remove_leading_original_link(raw), format="adoc").strip()
    if not cleaned:
        errors.append({"field": "detail", "code": "detail_empty_after_sanitize", "message": "detail became empty after AsciiDoc sanitization."})
        return "", ""
    if errors:
        return cleaned, ""
    renderer = get_document_renderer()
    try:
        rendered_html = renderer.render_to_html(cleaned, format="adoc")
    except Exception as exc:  # noqa: BLE001
        errors.append({"field": "detail", "code": "detail_adoc_render_failed", "message": f"AsciiDoc compilation failed: {exc}"})
        return cleaned, ""
    if not str(rendered_html or "").strip():
        errors.append({"field": "detail", "code": "detail_empty_html", "message": "AsciiDoc compilation produced empty HTML."})
        return cleaned, ""
    return cleaned, rendered_html


def _validate_evidence_spans(spans: list[ClientSourceSpan] | None, *, field_prefix: str, raw_text: str, normalized_raw_lower: str, errors: list[dict[str, str]]) -> None:
    if not spans:
        return
    raw_len = len(raw_text)
    for idx, span in enumerate(spans):
        loc = f"{field_prefix}[{idx}]"
        has_coords = span.start is not None or span.end is not None
        quote_clean = (span.quote or "").strip() if span.quote is not None else ""
        if not has_coords and not quote_clean:
            errors.append({"field": loc, "code": "evidence_empty", "message": "Evidence span must specify quote text or start/end offsets."})
            continue
        if has_coords:
            if span.start is None or span.end is None or isinstance(span.start, bool) or isinstance(span.end, bool):
                errors.append({"field": loc, "code": "source_span_incomplete", "message": "Both start and end integer offsets are required."})
                continue
            if span.start < 0 or span.end > raw_len or span.start >= span.end:
                errors.append({"field": loc, "code": "source_span_out_of_bounds", "message": f"Span [{span.start}:{span.end}] is out of bounds for raw_text length {raw_len}."})
                continue
            sliced = " ".join(raw_text[span.start:span.end].split()).lower()
            if quote_clean and " ".join(quote_clean.split()).lower() != sliced:
                errors.append({"field": f"{loc}.quote", "code": "source_span_mismatch", "message": "Evidence quote does not match source text at [start:end]."})
        elif quote_clean:
            norm_quote = " ".join(quote_clean.split()).lower()
            if norm_quote not in normalized_raw_lower:
                errors.append({"field": f"{loc}.quote", "code": "source_quote_not_grounded", "message": "Evidence quote does not appear in source text."})


def _validate_and_normalize_payload(
    conn: sqlite3.Connection,
    *,
    kb_id: int,
    document_id: str,
    raw_text: str,
    raw_payload: dict[str, Any] | ClientExtractionPayload,
    db_path: Path | str,
) -> tuple[ClientExtractionPayload | None, str, str, list[str], es.StorePlan | None, list[dict[str, str]], list[dict[str, str]]]:
    """Validate the payload. Return ``(payload, summary, detail_html, key_claims, plan, errors, warnings)``. ``plan`` is the store plan of the payload (`extraction_store.plan_extraction`, None after a schema error), made inside `_validation_commit_view` with the earlier extraction rolled back (`D22`, `db_path`); the dry run reports its relation verdicts. An error stops the commit; a warning goes to the dry-run result only."""
    errors: list[dict[str, str]] = []
    warnings: list[dict[str, str]] = []
    if isinstance(raw_payload, ClientExtractionPayload):
        validated = raw_payload
    else:
        try:
            validated = ClientExtractionPayload.model_validate(raw_payload)
        except ValidationError as exc:
            # A payload of an earlier version usually fails the schema too: the version error names the cause first.
            sent_version = raw_payload.get("schema_version") if isinstance(raw_payload, dict) else None
            if isinstance(sent_version, str) and sent_version != CLIENT_EXTRACTION_SCHEMA_VERSION:
                errors.append({"field": "schema_version", "code": "unsupported_schema_version", "message": f"Expected schema_version={CLIENT_EXTRACTION_SCHEMA_VERSION!r}, got {sent_version!r}."})
            for item in exc.errors():
                loc = ".".join(str(part) for part in item.get("loc", ())) or "payload"
                errors.append({"field": loc, "code": "schema_validation_error", "message": str(item.get("msg") or "invalid schema")})
            return None, "", "", [], None, errors, warnings

    if validated.schema_version != CLIENT_EXTRACTION_SCHEMA_VERSION:
        errors.append({"field": "schema_version", "code": "unsupported_schema_version", "message": f"Expected schema_version={CLIENT_EXTRACTION_SCHEMA_VERSION!r}, got {validated.schema_version!r}."})

    _validate_model(validated.model, errors)
    cleaned_summary = _validate_summary(validated.summary, errors, warnings)
    cleaned_detail, detail_html = _validate_asciidoc_detail(validated.detail, errors)

    clean_claims: list[str] = []
    for idx, claim in enumerate(validated.key_claims):
        c_str = str(claim or "").strip()
        if not c_str:
            errors.append({"field": f"key_claims[{idx}]", "code": "claim_empty", "message": "key_claims entries must not be empty."})
            continue
        if len(c_str) > MAX_CLAIM_LEN:
            errors.append({"field": f"key_claims[{idx}]", "code": "claim_too_long", "message": f"key_claims entry exceeds {MAX_CLAIM_LEN} characters."})
            continue
        if c_str.upper().startswith("[MOCK]") or _ASCIIDOC_FENCE_RE.search(c_str) or _MARKDOWN_HEADING_RE.match(c_str):
            errors.append({"field": f"key_claims[{idx}]", "code": "claim_invalid_markup", "message": "key_claims must contain clean plain claims."})
            continue
        clean_claims.append(c_str)

    normalized_raw_lower = " ".join(raw_text.split()).lower()
    _validate_evidence_spans(validated.evidence, field_prefix="evidence", raw_text=raw_text, normalized_raw_lower=normalized_raw_lower, errors=errors)

    keep_entity_ids: set[str] = {str(ee.entity_id).strip() for ee in validated.entities if ee.entity_id is not None and str(ee.entity_id).strip()}
    for rel in validated.relations:
        for id_val in (rel.source_id, rel.target_id):
            if id_val is not None and str(id_val).strip():
                keep_entity_ids.add(str(id_val).strip())

    doc_ref = document_ref(conn, document_id, kb_id=int(kb_id))
    with _validation_commit_view(conn, db_path, kb_id=int(kb_id), document=doc_ref, keep_entity_ids=keep_entity_ids) as val_conn:
        existing_rows = val_conn.execute("SELECT id, type, name, norm_name, aliases, props, observations, sources, provisional, worldview FROM entities WHERE kb_id=?", (int(kb_id),)).fetchall()
        # The resolver never merges a `real` entity and a `fictional` entity (I1): the checks below skip a stored entity with the other worldview.
        kb_type = worldview_mod.kb_knowledge_type(val_conn, int(kb_id))
        kb_entities_by_id: dict[str, Entity] = {}
        kb_entities_by_norm: dict[str, list[Entity]] = {}
        seen_norm_ent: set[tuple[str, str]] = set()
        for er in existing_rows:
            raw_props = er["props"] if "props" in er.keys() else "{}"
            try:
                parsed_props = json.loads(raw_props or "{}") if isinstance(raw_props, str) else dict(raw_props or {})
            except ValueError:
                parsed_props = {}
            if not isinstance(parsed_props, dict):
                parsed_props = {}
            ent = Entity(
                id=str(er["id"]),
                type=str(er["type"]),
                name=str(er["name"]),
                aliases=list(json.loads(er["aliases"] or "[]")),
                props=parsed_props,
                observations=list(json.loads(er["observations"] or "[]")),
                sources=list(json.loads(er["sources"] or "[]")),
                provisional=bool(er["provisional"]),
                worldview=er["worldview"],
            )
            kb_entities_by_id[ent.id] = ent
            for raw_val in [ent.name, *ent.aliases]:
                for norm_val in norm_lookup_variants(raw_val):
                    if norm_val and (norm_val, ent.id) not in seen_norm_ent:
                        seen_norm_ent.add((norm_val, ent.id))
                        kb_entities_by_norm.setdefault(norm_val, []).append(ent)

        payload_by_norm: dict[str, list[tuple[int, str, str, bool, str | None]]] = {}
        # The envelope references (interpretation 1): entity index -> the `entity_id` of a stored entity of this knowledge base.
        entity_refs: dict[int, str] = {}
        # The entities that the dry run refuses before the other checks. A relation endpoint that names one of them is dangling, as before the plan.
        refused_entities: set[int] = set()
        # Entity index -> the stored entity that the KB-wide name lookup of the relation gates predicts for a payload entity without `entity_id`. Validation only, not a store endpoint.
        gate_payload_kb_ids: dict[int, str] = {}
        for idx, ee in enumerate(validated.entities):
            e_name = str(ee.name or "").strip()
            if not e_name or len(e_name) > MAX_ENTITY_NAME_LEN:
                errors.append({"field": f"entities[{idx}].name", "code": "entity_name_invalid", "message": f"Entity name must be 1..{MAX_ENTITY_NAME_LEN} non-whitespace characters."})
                refused_entities.add(idx)
                continue
            e_norm = normalize_name(e_name)
            if not e_norm:
                errors.append({"field": f"entities[{idx}].name", "code": "entity_name_invalid", "message": "Entity name normalizes to empty string."})
                refused_entities.add(idx)
                continue
            eff_type, is_prov_type = classify_entity_type(ee.type)
            has_proposed = bool(ee.proposed_type and str(ee.proposed_type).strip())
            if is_prov_type and tbox.is_abstract_class(ee.type):
                # A TBox rule, as `tbox_domain_violation` (allowed path difference `D11`).
                errors.append({"field": f"entities[{idx}].type", "code": "tbox_abstract_class", "message": f"Entity type {ee.type!r} is an abstract TBox class; choose a concrete subclass."})
                refused_entities.add(idx)
                continue
            if is_prov_type:
                # As on the API path (`classify_entity_type`), the commit stores the entity with the stripped type as provisional (`D11`).
                warnings.append({"field": f"entities[{idx}].type", "code": "unknown_entity_type", "message": f"Entity type {ee.type!r} is not a known seed EntityType; the entity is stored as provisional with this type. Choose a valid EntityType and set proposed_type if a seed type fits."})
            # The flag that the resolver gets at the commit: from the type only, as on the API path (`D14`).
            ent_provisional = is_prov_type
            if has_proposed and not _PROVISIONAL_TYPE_RE.match(str(ee.proposed_type).strip()):
                errors.append({"field": f"entities[{idx}].proposed_type", "code": "invalid_proposed_type", "message": "proposed_type must match lowercase snake_case ^[a-z][a-z0-9_]{1,47}$."})
            for obs_field, obs_list in (("observations", ee.observations), ("fictional_observations", ee.fictional_observations)):
                for o_idx, obs in enumerate(obs_list):
                    obs_clean = str(obs or "").strip()
                    if not obs_clean or len(obs_clean) > MAX_OBSERVATION_LEN:
                        errors.append({"field": f"entities[{idx}].{obs_field}[{o_idx}]", "code": "invalid_observation", "message": f"Observation must be 1..{MAX_OBSERVATION_LEN} characters."})

            ee_eid: str | None = None
            if ee.entity_id is not None:
                eid = str(ee.entity_id).strip()
                if not eid:
                    errors.append({"field": f"entities[{idx}].entity_id", "code": "invalid_entity_id", "message": "entity_id must not be blank when provided."})
                elif eid in kb_entities_by_id:
                    ee_eid = eid
                    cand = kb_entities_by_id[eid]
                    entity_refs[idx] = eid
                    if not is_type_compatible(eff_type, cand.type, provisional=ent_provisional):
                        errors.append({"field": f"entities[{idx}]", "code": "incompatible_entity_type", "message": f"Entity {e_name!r} ({eff_type}) is type-incompatible with {cand.name!r} ({cand.type})."})
                    if not passes_hard_invariants(e_name, eff_type, cand.name, cand.type, provisional=ent_provisional, cand_aliases=cand.aliases):
                        errors.append({"field": f"entities[{idx}]", "code": "hard_invariant_violation", "message": f"Entity {e_name!r} violates hard invariants against existing entity {cand.name!r}."})
                else:
                    other = val_conn.execute("SELECT kb_id FROM entities WHERE id=?", (eid,)).fetchone()
                    if other is not None:
                        errors.append({"field": f"entities[{idx}].entity_id", "code": "cross_kb_entity_reference", "message": f"Referenced entity_id {eid!r} belongs to another knowledge base."})
                    else:
                        errors.append({"field": f"entities[{idx}].entity_id", "code": "unknown_entity_reference", "message": f"Referenced entity_id {eid!r} does not exist in your personal knowledge base."})
            else:
                # Only for the relation gates of the dry run (`PP2` verification 1): the stored entity that the commit can merge this entity into. The store does not use it (`D15`).
                gate_kb_id = _gate_predicted_kb_entity(val_conn, kb_id=int(kb_id), e_name=e_name, e_norm=e_norm, eff_type=eff_type, aliases=ee.aliases, provisional=has_proposed or is_prov_type, kb_entities_by_norm=kb_entities_by_norm, kb_type=kb_type, worldview=ee.worldview)
                if gate_kb_id is not None:
                    gate_payload_kb_ids[idx] = gate_kb_id

            for prev_idx, prev_name, prev_type, prev_prov, prev_eid in payload_by_norm.get(e_norm, []):
                if ee_eid is None and prev_eid is None and tbox.is_disjoint_class(eff_type, prev_type):
                    continue
                if not is_type_compatible(eff_type, prev_type, provisional=ent_provisional or prev_prov):
                    errors.append({"field": f"entities[{idx}]", "code": "duplicate_entity_type_conflict", "message": f"Entity {e_name!r} ({eff_type}) conflicts with entities[{prev_idx}] {prev_name!r} ({prev_type})."})
                if not passes_hard_invariants(e_name, eff_type, prev_name, prev_type, provisional=ent_provisional or prev_prov):
                    errors.append({"field": f"entities[{idx}]", "code": "hard_invariant_violation", "message": f"Entity {e_name!r} violates hard invariants with entities[{prev_idx}] {prev_name!r}."})
            payload_by_norm.setdefault(e_norm, []).append((idx, e_name, eff_type, ent_provisional, ee_eid))

            # Check aliases against KB entities and other payload entities for hard-invariant collisions.
            for a_idx, alias in enumerate(ee.aliases):
                a_str = str(alias or "").strip()
                a_norm = normalize_name(a_str)
                if not a_norm:
                    errors.append({"field": f"entities[{idx}].aliases[{a_idx}]", "code": "invalid_alias", "message": "Entity alias must not be empty."})
                    continue
                for cand in kb_entities_by_norm.get(a_norm, []):
                    if cand.sources == [document_id] or worldview_conflict(kb_type, ee.worldview, cand):
                        continue
                    if ee_eid is None and a_norm == e_norm and tbox.is_disjoint_class(eff_type, cand.type):
                        continue
                    if not passes_hard_invariants(e_name, eff_type, cand.name, cand.type, provisional=ent_provisional, cand_aliases=cand.aliases):
                        errors.append({"field": f"entities[{idx}].aliases[{a_idx}]", "code": "hard_invariant_violation", "message": f"Alias {a_str!r} on {e_name!r} collides with existing entity {cand.name!r} violating hard invariants."})
                        break
            for cand in kb_entities_by_norm.get(e_norm, []):
                if cand.sources == [document_id] or worldview_conflict(kb_type, ee.worldview, cand):
                    continue
                if ee_eid is None and tbox.is_disjoint_class(eff_type, cand.type):
                    continue
                if not passes_hard_invariants(e_name, eff_type, cand.name, cand.type, provisional=ent_provisional, cand_aliases=cand.aliases):
                    errors.append({"field": f"entities[{idx}]", "code": "hard_invariant_violation", "message": f"Entity {e_name!r} violates hard invariants against existing KB entity {cand.name!r}."})
                    break

        # The envelope references of the relations (interpretation 1). A relation with a refused reference gets only the reference error.
        relation_refs: dict[int, tuple[str | None, str | None]] = {}
        refused_relation_refs: set[int] = set()
        for idx, rel in enumerate(validated.relations):
            side_refs: dict[str, str | None] = {}
            for side, id_val in (("source", rel.source_id), ("target", rel.target_id)):
                side_refs[side] = None
                if id_val is None:
                    continue
                rid = str(id_val).strip()
                if not rid:
                    errors.append({"field": f"relations[{idx}].{side}_id", "code": "invalid_entity_id", "message": f"{side}_id must not be blank."})
                    refused_relation_refs.add(idx)
                elif rid in kb_entities_by_id:
                    side_refs[side] = rid
                else:
                    other = val_conn.execute("SELECT kb_id FROM entities WHERE id=?", (rid,)).fetchone()
                    refused_relation_refs.add(idx)
                    if other is not None:
                        errors.append({"field": f"relations[{idx}].{side}_id", "code": "cross_kb_entity_reference", "message": f"Relation {side}_id {rid!r} belongs to another knowledge base."})
                    else:
                        errors.append({"field": f"relations[{idx}].{side}_id", "code": "unknown_entity_reference", "message": f"Relation {side}_id {rid!r} was not found in your personal knowledge base."})
            if side_refs["source"] is not None or side_refs["target"] is not None:
                relation_refs[idx] = (side_refs["source"], side_refs["target"])
            if rel.proposed_type is not None and str(rel.proposed_type).strip():
                if not _PROVISIONAL_TYPE_RE.match(str(rel.proposed_type).strip()):
                    errors.append({"field": f"relations[{idx}].proposed_type", "code": "invalid_proposed_type", "message": "proposed_type must match lowercase snake_case ^[a-z][a-z0-9_]{1,47}$."})

        # The store plan gives the bridge target errors (`D26`) and the relation verdicts (`W7`): the dry run reports the verdicts that the store would drop as the item gates of `D3` and `D12`.
        plan = es.plan_extraction(val_conn, validated, kb_id=int(kb_id), document=doc_ref, references=es.EnvelopeReferences(entity_ids=entity_refs, relation_ids=relation_refs))
        for store_err in plan.errors:
            errors.append({"field": store_err.field or "entities", "code": store_err.code, "message": store_err.message})
        gate_prediction = _GateEndpointPrediction(kb_entities_by_id=kb_entities_by_id, kb_entities_by_norm=kb_entities_by_norm, payload_by_norm=payload_by_norm, payload_kb_ids=gate_payload_kb_ids)
        gate_edges: list[tuple[str, str, str]] = []
        for planned in plan.relations:
            _relation_verdict_items(val_conn, plan, planned, validated.relations[planned.index], kb_id=int(kb_id), refused_entities=refused_entities, refused_refs=planned.index in refused_relation_refs, gate_prediction=gate_prediction, gate_edges=gate_edges, errors=errors, warnings=warnings)

    return validated, cleaned_summary, detail_html, clean_claims, plan, errors, warnings


def _document_has_prior_graph_contributions(conn: sqlite3.Connection, document_id: str, *, kb_id: int) -> bool:
    """Return True when the document already has stored extraction records or graph contributions in ``kb_id`` that a commit will roll back before planning (`D22`)."""
    if conn.execute("SELECT 1 FROM extractions WHERE document_id=? AND kb_id=? LIMIT 1", (document_id, int(kb_id))).fetchone() is not None:
        return True
    src_like_sql, src_like_p = dbm._sources_like_clause([document_id])
    if src_like_sql:
        for table in ("entities", "relations"):
            if conn.execute(f"SELECT 1 FROM {table} WHERE kb_id=? AND {src_like_sql} LIMIT 1", (int(kb_id), *src_like_p)).fetchone() is not None:
                return True
    doc_row = conn.execute("SELECT meta FROM documents WHERE id=? AND kb_id=?", (document_id, int(kb_id))).fetchone()
    if doc_row is not None and doc_row["meta"]:
        try:
            meta = json.loads(doc_row["meta"])
        except ValueError:
            meta = None
        if isinstance(meta, dict) and meta.get("resolution_log"):
            return True
    return False


@contextmanager
def _validation_commit_view(conn: sqlite3.Connection, db_path: Path | str, *, kb_id: int, document: es.DocumentRef, keep_entity_ids: set[str]) -> Generator[sqlite3.Connection]:
    """Yield a connection whose state matches what `_run_store_transaction` sees right before `plan_extraction` (earlier graph contributions rolled back) without keeping any writes.

    For a brand-new staged document with no prior contributions, yield ``conn`` directly with zero extra connection or lock overhead.
    """
    if not _document_has_prior_graph_contributions(conn, document.id, kb_id=kb_id):
        yield conn
        return
    val_conn = _open_atomic_conn(db_path)
    try:
        # `begin_atomic` makes each nested `commit()` a no-op, thus no write of this transaction can stay.
        val_conn.begin_atomic()
        try:
            dbm.rollback_document_graph_contributions(val_conn, [document.id], prune_orphans=True, kb_id=kb_id, keep_entity_ids=keep_entity_ids)
            yield val_conn
        finally:
            val_conn.rollback_atomic()
    finally:
        val_conn.close()


def document_ref(conn: sqlite3.Connection, document_id: str, *, kb_id: int) -> es.DocumentRef:
    """The stored document of an agent extraction for the store plan, with the same fields as the API path gives (``pipeline._extract_resolve_store_impl``)."""
    row = conn.execute("SELECT title, content_hash FROM documents WHERE id=? AND kb_id=?", (document_id, int(kb_id))).fetchone()
    if row is None:
        raise ClientExtractionError(404, "document_not_found", f"Document {document_id!r} is not in the knowledge base.")
    return es.DocumentRef(id=document_id, title=row["title"], content_hash=str(row["content_hash"] or ""))


def _planned_endpoint_type(conn: sqlite3.Connection, plan: es.StorePlan, index: int | None, ref_id: str | None) -> str | None:
    if index is not None:
        return plan.entities[index].etype
    if ref_id is not None:
        stored = dbm.get_entity(conn, ref_id, kb_id=plan.kb_id)
        return stored.type if stored is not None else None
    return None


def _gate_predicted_kb_entity(conn: sqlite3.Connection, *, kb_id: int, e_name: str, e_norm: str, eff_type: str, aliases: Sequence[str], provisional: bool, kb_entities_by_norm: Mapping[str, list[Entity]], kb_type: Worldview | None, worldview: Worldview | None) -> str | None:
    """The stored entity that the commit can merge a payload entity (without `entity_id`) into, as the agent validation found it before `PP2`: one exact-name match, else one alias match, else one match of a submitted alias. Return None when no match or more than one match is found. A stored entity with the other worldview is never a match (I1, ``resolver.worldview_conflict``).

    Validation only (`PP2` verification 1): the relation gates of the dry run use the result to predict an endpoint. The store does not use it; the store finds each endpoint among the payload entities and the envelope references (`D15`).
    """

    def _stored(text_or_norm: str) -> list[Entity]:
        found: dict[str, Entity] = {}
        for variant in norm_lookup_variants(text_or_norm):
            for cand in kb_entities_by_norm.get(variant, []):
                if not worldview_conflict(kb_type, worldview, cand):
                    found[cand.id] = cand
        return list(found.values())

    e_canon = canonical_punct_norm(e_name)
    exact_kb_matches = [cand for cand in _stored(e_norm) if canonical_punct_norm(cand.name) == e_canon and not tbox.is_disjoint_class(eff_type, cand.type) and passes_hard_invariants(e_name, eff_type, cand.name, cand.type, provisional=provisional, cand_aliases=cand.aliases)]
    if len(exact_kb_matches) == 1:
        return exact_kb_matches[0].id
    if exact_kb_matches:
        return None
    alias_kb_matches = [cand for cand in _stored(e_norm) if not tbox.is_disjoint_class(eff_type, cand.type) and passes_hard_invariants(e_name, eff_type, cand.name, cand.type, provisional=provisional, cand_aliases=cand.aliases) and not any(v in alias_store.excluded_norms(conn, int(kb_id), cand.id) for v in norm_lookup_variants(e_norm))]
    if len(alias_kb_matches) == 1:
        return alias_kb_matches[0].id
    submitted_alias_matches: dict[str, Entity] = {}
    for raw_alias in aliases:
        a_str = str(raw_alias or "").strip()
        a_variants = norm_lookup_variants(a_str)
        if not a_variants:
            continue
        a_canon = canonical_punct_norm(a_str)
        for cand in _stored(a_str):
            if a_canon != canonical_punct_norm(cand.name):
                excluded = alias_store.excluded_norms(conn, int(kb_id), cand.id)
                if any(v in excluded for v in a_variants):
                    continue
                if any(collision_other(conn, int(kb_id), v, cand.id) is not None for v in a_variants):
                    continue
            if passes_hard_invariants(a_str, eff_type, cand.name, cand.type, provisional=provisional, cand_aliases=cand.aliases) or passes_hard_invariants(e_name, eff_type, cand.name, cand.type, provisional=provisional, cand_aliases=cand.aliases):
                submitted_alias_matches[cand.id] = cand
    if len(submitted_alias_matches) == 1:
        return next(iter(submitted_alias_matches))
    return None


@dataclass(frozen=True)
class _GateEndpointPrediction:
    """The endpoint prediction of the relation gates of the agent dry run (`D3`, `tbox_cycle_detected`, `relation_self_loop`; `PP2` verification 1). Validation only: it does not select the endpoints that the store writes (`D15`).

    The prediction is the endpoint rule of the agent validation before `PP2`: an envelope reference first; else the payload entities with the same normalized name (a payload entity counts as its stored entity when it has `entity_id` or ``payload_kb_ids`` has it) and the stored entities with that name or alias. ``payload_by_norm`` holds ``(index, name, type, provisional, entity_id)`` of each payload entity that the dry run did not refuse.
    """

    kb_entities_by_id: Mapping[str, Entity]
    kb_entities_by_norm: Mapping[str, list[Entity]]
    payload_by_norm: Mapping[str, list[tuple[int, str, str, bool, str | None]]]
    payload_kb_ids: Mapping[int, str]

    def endpoint(self, name: str, ref_id: str | None, allowed_types: frozenset[str] | None) -> tuple[tuple[str, str], str] | None:
        """Return ``(node, type)``: ``node`` is ``("kb", entity id)`` for a stored entity or ``("payload", index)``; ``type`` is the type that the gates check. Return None when nothing matches."""
        if ref_id is not None:
            stored = self.kb_entities_by_id.get(ref_id)
            return (("kb", ref_id), stored.type) if stored is not None else None
        norm_key = normalize_name(str(name or "").strip())
        if not norm_key:
            return None
        # (node, type, exact name, priority): the payload entities come before the stored entities.
        candidates: list[tuple[tuple[str, str], str, bool, int]] = []
        for p_idx, _p_name, p_type, _p_prov, p_eid in self.payload_by_norm.get(norm_key, []):
            if p_eid and p_eid in self.kb_entities_by_id:
                node = ("kb", p_eid)
            elif p_idx in self.payload_kb_ids:
                node = ("kb", self.payload_kb_ids[p_idx])
            else:
                node = ("payload", str(p_idx))
            candidates.append((node, p_type, True, 0))
        for cand in self.kb_entities_by_norm.get(norm_key, []):
            candidates.append((("kb", cand.id), cand.type, normalize_name(cand.name) == norm_key, 1))
        if not candidates:
            return None
        if len(candidates) > 1 and allowed_types is not None:
            typed = [c for c in candidates if (c_canon := tbox.canonical_class_name(c[1])) is not None and any(tbox.is_subclass_of(c_canon, allowed) for allowed in allowed_types)]
            if typed:
                candidates = typed
        candidates.sort(key=lambda item: (item[3], 0 if item[2] else 1))
        return candidates[0][0], candidates[0][1]


def _predicted_gate_items(conn: sqlite3.Connection, planned: es.PlannedRelation, rel: ClientExtractedRelation, *, kb_id: int, source: tuple[tuple[str, str], str], target: tuple[tuple[str, str], str], gate_edges: list[tuple[str, str, str]]) -> list[dict[str, str]]:
    """The gate errors of one relation with the predicted endpoints, as the agent validation gave them before `PP2`. An accepted edge of an acyclic relation goes into ``gate_edges`` for the cycle check of the next relations."""
    idx = planned.index
    items: list[dict[str, str]] = []
    src_node, src_type = source
    tgt_node, tgt_type = target
    rdef = None if planned.type_provisional else tbox.get_relation(planned.rtype)
    is_self_loop = src_node == tgt_node
    if is_self_loop:
        items.append({"field": f"relations[{idx}]", "code": "relation_self_loop", "message": f"Self-loop relation on {rel.source!r} is forbidden."})
        if rdef is not None and rdef.acyclic:
            items.append({"field": f"relations[{idx}]", "code": "tbox_cycle_detected", "message": f"Self-loop on acyclic relation {rdef.name!r} creates a cycle."})
    if planned.type_provisional:
        return items
    vr = validate_relation(planned.rtype, src_type, tgt_type)
    if not vr.ok:
        items.append({"field": f"relations[{idx}]", "code": "tbox_domain_violation", "message": vr.reason})
    elif not is_self_loop and rdef is not None and rdef.acyclic:
        src_key = src_node[1] if src_node[0] == "kb" else f"__payload_{src_node[1]}"
        tgt_key = tgt_node[1] if tgt_node[0] == "kb" else f"__payload_{tgt_node[1]}"
        if tbox_inference.find_acyclic_path(conn, kb_id=int(kb_id), source_id=src_key, target_id=tgt_key, rel_type=planned.rtype, extra_edges=gate_edges) is not None:
            items.append({"field": f"relations[{idx}]", "code": "tbox_cycle_detected", "message": f"Cycle detected for acyclic relation {planned.rtype!r}."})
        else:
            gate_edges.append((src_key, tgt_key, planned.rtype))
    return items


def _relation_verdict_items(conn: sqlite3.Connection, plan: es.StorePlan, planned: es.PlannedRelation, rel: ClientExtractedRelation, *, kb_id: int, refused_entities: set[int], refused_refs: bool, gate_prediction: _GateEndpointPrediction, gate_edges: list[tuple[str, str, str]], errors: list[dict[str, str]], warnings: list[dict[str, str]]) -> None:
    """The dry-run items of one relation (`W7`). A dangling endpoint comes from the store plan (`D15`). A type that is not in the TBox is a warning (`PO7` (a), `D4`).

    The gates `relation_self_loop`, `tbox_domain_violation` (`D3`), and `tbox_cycle_detected` use the predicted endpoints (`_GateEndpointPrediction`) when one of them is a stored entity: then the errors of the agent validation before `PP2` are added (`PP2` verification 1). A drop verdict of the plan is always an error. The commit drops a relation that fails after the entity resolution and that this prediction did not see (`D17`).
    """
    idx = planned.index
    if planned.type_provisional:
        # As on the API path (`TBoxRegistry.validate_relation` gives `ok=True, provisional=True` for a type that is not in the TBox), the commit stores the relation as provisional (`PO7` (a), `D4`). The API path has no domain/range check for such a type.
        warnings.append({"field": f"relations[{idx}].type", "code": "unknown_relation_type", "message": f"Relation type {rel.type!r} is not a known seed RelationType; the relation is stored as provisional with this type. Choose a valid RelationType and set proposed_type if a seed type fits."})
    if refused_refs:
        return
    dangling: list[tuple[str, str]] = []
    for side, name, index, ref_id in (("source", planned.source_name, planned.source_index, planned.source_ref_id), ("target", planned.target_name, planned.target_index, planned.target_ref_id)):
        if (index is None and ref_id is None) or (index is not None and index in refused_entities):
            dangling.append((side, name))
    if dangling:
        for side, name in dangling:
            other_kb = conn.execute("SELECT kb_id FROM entities WHERE id=?", (name,)).fetchone() if name else None
            if other_kb is not None and int(other_kb["kb_id"]) != int(kb_id):
                errors.append({"field": f"relations[{idx}].{side}", "code": "cross_kb_entity_reference", "message": f"Relation {side} {name!r} references an entity in another knowledge base."})
            else:
                # The API rule (`D15`): an endpoint is the exact name (after stripping) of an entity of the payload, or an envelope reference (`source_id`, `target_id`).
                errors.append({"field": f"relations[{idx}].{side}", "code": "dangling_relation_endpoint", "message": f"Relation {side} {name!r} is not the exact name of an entity of this payload; use the exact entity name or {side}_id."})
        return
    rdef = None if planned.type_provisional else tbox.get_relation(planned.rtype)
    plan_items: list[dict[str, str]] = []
    if planned.verdict == "drop_self_loop":
        plan_items.append({"field": f"relations[{idx}]", "code": "relation_self_loop", "message": f"Self-loop relation on {rel.source!r} is forbidden."})
        if rdef is not None and rdef.acyclic:
            plan_items.append({"field": f"relations[{idx}]", "code": "tbox_cycle_detected", "message": f"Self-loop on acyclic relation {rdef.name!r} creates a cycle."})
    elif planned.verdict == "drop_domain_range":
        plan_items.append({"field": f"relations[{idx}]", "code": "tbox_domain_violation", "message": planned.reason or f"Relation {planned.rtype!r} breaks the domain or the range."})
    elif planned.verdict == "drop_cycle":
        plan_items.append({"field": f"relations[{idx}]", "code": "tbox_cycle_detected", "message": planned.reason or f"Cycle detected for acyclic relation {planned.rtype!r}."})
    elif planned.verdict == "drop_disjoint":
        plan_items.append({"field": f"relations[{idx}]", "code": "tbox_disjoint_relation", "message": planned.reason or f"Disjoint relation conflict for {planned.rtype!r}."})
    elif planned.verdict == "store_provisional" and rdef is not None:
        # A seed type with a proposed type: the store keeps the relation as provisional without the domain check, but the agent dry run keeps the domain/range gate (`D3`, `PO7` (a), part-1 finding 3).
        src_type = _planned_endpoint_type(conn, plan, planned.source_index, planned.source_ref_id)
        tgt_type = _planned_endpoint_type(conn, plan, planned.target_index, planned.target_ref_id)
        if src_type is not None and tgt_type is not None:
            vr = validate_relation(planned.rtype, src_type, tgt_type)
            if not vr.ok:
                plan_items.append({"field": f"relations[{idx}]", "code": "tbox_domain_violation", "message": vr.reason})
    predicted_source = gate_prediction.endpoint(planned.source_name, planned.source_ref_id, rdef.domain_types if rdef is not None else None)
    predicted_target = gate_prediction.endpoint(planned.target_name, planned.target_ref_id, rdef.range_types if rdef is not None else None)
    if predicted_source is not None and predicted_target is not None:
        # The prediction runs for each relation, thus `gate_edges` holds each accepted edge of the payload, as before `PP2`.
        predicted_items = _predicted_gate_items(conn, planned, rel, kb_id=int(kb_id), source=predicted_source, target=predicted_target, gate_edges=gate_edges)
        if predicted_source[0][0] == "kb" or predicted_target[0][0] == "kb":
            # The prediction only adds errors: a drop verdict of the plan stays an error, because the store cannot keep that relation (`PP2` fix audit, B1).
            predicted_codes = {item["code"] for item in predicted_items}
            errors.extend(predicted_items)
            errors.extend(item for item in plan_items if item["code"] not in predicted_codes)
            return
    errors.extend(plan_items)


def _select_embed_provider(theme_svc: Any, root_settings: Any, *, kb_settings: Any = None, root_provider: Any = None) -> Any:
    """Resolve Option B embedding provider while strictly obeying C2 no-fallback policy."""
    from ..extract import provider as _provider_mod

    get_embed_fn = getattr(_provider_mod, "get_embed_provider", None)
    eff_settings = kb_settings if kb_settings is not None else root_settings
    raw_embed_prov = getattr(theme_svc, "embed_provider", None)
    embed_prov = None if isinstance(raw_embed_prov, str) else raw_embed_prov
    svc_provider = embed_prov if embed_prov is not None else getattr(theme_svc, "provider", None)
    if svc_provider is None:
        if kb_settings is not None and get_embed_fn is not None:
            svc_provider = get_embed_fn(kb_settings)
        elif root_provider is not None:
            svc_provider = root_provider
        elif eff_settings is not None:
            svc_provider = get_embed_fn(eff_settings) if get_embed_fn is not None else get_provider(eff_settings)
    if isinstance(svc_provider, UnavailableProvider) or getattr(svc_provider, "name", "") == "unavailable":
        err = getattr(svc_provider, "error", None)
        if isinstance(err, (ProviderKeyRejected, ProviderBudgetExceeded, ProviderNotAllowed)):
            raise err
        if isinstance(err, ProviderNotConfigured):
            if embed_prov is None and get_embed_fn is not None and eff_settings is not None:
                candidate = get_embed_fn(eff_settings)
                if isinstance(candidate, UnavailableProvider) or getattr(candidate, "name", "") == "unavailable":
                    cand_err = getattr(candidate, "error", None)
                    if isinstance(cand_err, (ProviderKeyRejected, ProviderBudgetExceeded, ProviderNotAllowed)):
                        raise cand_err
                elif candidate is not None:
                    return candidate
            candidate_root = root_provider if root_provider is not None else (get_provider(root_settings) if root_settings is not None else None)
            if candidate_root is not None and not isinstance(candidate_root, UnavailableProvider) and getattr(candidate_root, "name", "") == "mock":
                return candidate_root
        raise err if err is not None else ClientExtractionError(503, "provider_unavailable", f"Embedding provider is unavailable: {getattr(svc_provider, 'reason', 'unavailable')}")
    return svc_provider


def check_embed_provider_ready(*, theme_svc: Any = None, kb_settings: Any = None, root_settings: Any = None, root_provider: Any = None) -> Any:
    """Zero-network preflight verifying that an Option B embedding provider is ready and permitted."""
    try:
        embed_provider = _select_embed_provider(theme_svc, root_settings or kb_settings, kb_settings=kb_settings, root_provider=root_provider)
        if embed_provider is None:
            raise ClientExtractionError(503, "provider_unavailable", "No embedding provider is configured.")
        has_embed = bool(embed_provider.has_embed_capability()) if hasattr(embed_provider, "has_embed_capability") else True
        if not has_embed:
            raise ClientExtractionError(503, "provider_unavailable", "Configured provider has no embedding capability.")
        return embed_provider
    except ClientExtractionError:
        raise
    except (ProviderKeyRejected, ProviderBudgetExceeded, ProviderNotAllowed, ProviderNotConfigured) as exc:
        raise ClientExtractionError(403 if isinstance(exc, (ProviderKeyRejected, ProviderBudgetExceeded, ProviderNotAllowed)) else 503, getattr(exc, "code", "provider_policy"), str(exc)) from exc


def _call_provider_embed_many(provider: Any, texts: list[str], *, titles: list[str | None] | None = None, model: str | None = None, dim: int | None = None) -> list[list[float]] | None:
    """Invoke ``provider.embed_many`` with signature-aware optional kwargs."""
    fn = getattr(provider, "embed_many", None)
    if provider is None or not callable(fn):
        return None
    kwargs: dict[str, Any] = {}
    try:
        params = inspect.signature(fn).parameters
        has_varkw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
    except (TypeError, ValueError):
        params = {}
        has_varkw = False
    if "task_type" in params or has_varkw:
        kwargs["task_type"] = "RETRIEVAL_DOCUMENT"
    if titles is not None and ("titles" in params or has_varkw):
        kwargs["titles"] = titles
    if model and ("model" in params or has_varkw):
        kwargs["model"] = model
    if dim and ("output_dimensionality" in params or has_varkw):
        kwargs["output_dimensionality"] = dim
    return fn(texts, **kwargs)


EmbeddingCacheKey = tuple[str, str, str, int, str]


class EntityEmbeddingCache:
    """The vectors of the entity frames that a dry run computed, for the commit of the same frames (owner decision `PO8`; EXTRACTION_PATH_PARITY_DESIGN.md Section 9.3 `J-A`).

    The key is `(embed pin, sha256(entity frame text))` (`embedding_cache_key`), never the ``content_hash`` of the document: an edit of an entity between the dry run and the commit changes its frame, and the content hash stays the same. Only vectors that the provider returned go into the cache; a failed call stores nothing (`C2`). The server has one process, thus the MCP tools and the HTTP routes use the same cache. An entry ends ``ttl_seconds`` after its last `put` or hit, or when ``max_entries`` newer entries are in the cache, or when the vectors of the newer entries use more than ``max_bytes``. A restart empties the cache; a miss calls the provider again.

    An entry keeps its vector as ``array('d')`` (8 bytes for each value; about 24 KB for 3072 values, against about 98 KB for a tuple of Python floats). The type is float64, not float32: the vector store keeps float32 (``vectors.pack_vector``), but the resolver also uses the vector as its query vector at full precision (``VectorStore.search``), thus a float32 copy would give the commit other scores than the dry run that computed the vector. `get` gives back a new list of the same Python floats that `put` got.
    """

    def __init__(self, *, max_entries: int, ttl_seconds: float, max_bytes: int) -> None:
        self._max_entries = int(max_entries)
        self._ttl_seconds = float(ttl_seconds)
        self._max_bytes = int(max_bytes)
        self._bytes = 0
        self._entries: OrderedDict[EmbeddingCacheKey, tuple[float, array]] = OrderedDict()
        self._lock = threading.Lock()

    def _drop(self, key: EmbeddingCacheKey) -> None:
        _stored_at, vector = self._entries.pop(key)
        self._bytes -= vector.itemsize * len(vector)

    def get(self, key: EmbeddingCacheKey) -> list[float] | None:
        now = time.monotonic()
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
            stored_at, vector = entry
            if now - stored_at > self._ttl_seconds:
                self._drop(key)
                return None
            # A hit starts the time of the entry again: each dry run slides the claim lease, thus the entry lives as long as the dry runs of the claim go on.
            self._entries[key] = (now, vector)
            self._entries.move_to_end(key)
            return vector.tolist()

    def put(self, key: EmbeddingCacheKey, vector: Sequence[float]) -> None:
        compact = array("d", (float(v) for v in vector))
        with self._lock:
            if key in self._entries:
                self._drop(key)
            self._entries[key] = (time.monotonic(), compact)
            self._bytes += compact.itemsize * len(compact)
            while self._entries and (len(self._entries) > self._max_entries or self._bytes > self._max_bytes):
                self._drop(next(iter(self._entries)))

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()
            self._bytes = 0

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)

    @property
    def vector_bytes(self) -> int:
        """The number of bytes of the vectors in the cache."""
        with self._lock:
            return self._bytes


def embedding_cache_key(pin: EmbedPin, *, model: str, dim: int | None, frame_text: str) -> EmbeddingCacheKey:
    """The key of one vector in `ENTITY_EMBEDDING_CACHE`: the pin of the embedding provider, the model and the dimension of the space of the vector, and the SHA-256 of the entity frame text (``PlannedEntity.frame_text``). The frame has the name of the entity, which is also the title of the embedding call."""
    return (str(pin.provider), str(pin.model), str(model), int(dim or 0), hashlib.sha256(frame_text.encode("utf-8")).hexdigest())


# The one cache of the server process (`EntityEmbeddingCache`). An entry lives as long as a claim lease. 64 MiB hold about 2700 vectors of 3072 values.
ENTITY_EMBEDDING_CACHE = EntityEmbeddingCache(max_entries=4096, ttl_seconds=dbm.DEFAULT_STAGED_CLAIM_TTL_SECONDS, max_bytes=64 * 1024 * 1024)


def _precompute_entity_embeddings(
    conn: sqlite3.Connection,
    embed_provider: Any,
    *,
    kb_settings: Any,
    plan: es.StorePlan,
) -> tuple[dict[int, tuple[list[float] | None, list[float] | None]], str, str]:
    """Compute Option B active and target embeddings before any DB write transaction so failures write nothing.

    The text of each vector is the frame of the store plan (``PlannedEntity.frame_text``, `D13`), the frame that the API path embeds; an entity with an envelope reference goes through the resolver as each entity (interpretation 15), thus its query vector is also the vector of its payload frame. The dry run and the commit call this function: a vector that `ENTITY_EMBEDDING_CACHE` has is not computed again, and only the misses go to the provider. A failed call raises ``embedding_failed`` (503) and stores nothing. Return the vectors by entity index of the plan, the model, and the provider.
    """
    kb_id = plan.kb_id
    entities = plan.entities
    has_embed = bool(embed_provider.has_embed_capability()) if hasattr(embed_provider, "has_embed_capability") else True
    if not has_embed:
        raise ClientExtractionError(503, "provider_unavailable", "Configured provider has no embedding capability.")

    embed_pin = resolve_embed_identity(embed_provider, kb_settings)
    # The model comes from the active space of the knowledge base, not from the provider (EMD1 rule 3).
    eff_embed_provider, eff_embed_model = kb_embed_pin(conn, kb_id, embed_pin)

    active_sid, target_sid = read_kb_embedding_spaces(conn, kb_id)
    active_eos = is_kb_active_space_eos(conn, kb_id)
    has_target = bool(target_sid and target_sid != active_sid)
    target_space = read_embedding_space(conn, target_sid) if has_target else None

    if not entities and active_eos and not has_target:
        return {}, eff_embed_model, eff_embed_provider

    # Verify embed provider works live even when a note introduces zero new entities.
    if not entities and (not active_eos or has_target):
        probe_model = eff_embed_model if eff_embed_model != embed_pin.model else None
        if active_eos and target_space is not None:
            probe_model = target_space.model
        vec = _call_provider_embed(embed_provider, "probe", model=probe_model)
        if vec is None:
            raise ClientExtractionError(503, "embedding_failed", "Server embedding provider returned no vector.")
        return {}, eff_embed_model, eff_embed_provider

    # (entity index, entity name, frame text, embedding title)
    prepared: list[tuple[int, str, str, str]] = [(entity.index, entity.name, entity.frame_text, entity.name) for entity in entities]

    has_batch = callable(getattr(embed_provider, "embed_many", None)) and not isinstance(embed_provider, UnavailableProvider) and getattr(embed_provider, "name", "") != "unavailable"

    def _embed_all(*, model_arg: str | None, dim_arg: int | None, space_model: str, error_prefix: str) -> list[list[float]]:
        keys = [embedding_cache_key(embed_pin, model=space_model, dim=dim_arg, frame_text=item[2]) for item in prepared]
        found: dict[int, list[float]] = {}
        for pos, key in enumerate(keys):
            cached = ENTITY_EMBEDDING_CACHE.get(key)
            if cached is not None:
                found[pos] = cached
        misses = [pos for pos in range(len(prepared)) if pos not in found]
        computed: dict[int, list[float]] = {}
        if has_batch:
            for start in range(0, len(misses), EMBED_BATCH_CHUNK_SIZE):
                chunk = misses[start : start + EMBED_BATCH_CHUNK_SIZE]
                chunk_frames = [prepared[pos][2] for pos in chunk]
                chunk_titles: list[str | None] = [prepared[pos][3] for pos in chunk]
                chunk_vecs = _call_provider_embed_many(embed_provider, chunk_frames, titles=chunk_titles, model=model_arg, dim=dim_arg)
                if not isinstance(chunk_vecs, (list, tuple)) or len(chunk_vecs) != len(chunk):
                    raise ClientExtractionError(503, "embedding_failed", f"{error_prefix}: batch embedding count mismatch.")
                for pos, vec in zip(chunk, chunk_vecs):
                    if not isinstance(vec, (list, tuple)) or len(vec) == 0:
                        raise ClientExtractionError(503, "embedding_failed", f"{error_prefix} for entity {prepared[pos][1]!r}.")
                    computed[pos] = list(vec)
        else:
            for pos in misses:
                _idx, entity_name, frame_text, embed_title = prepared[pos]
                vec = _call_provider_embed(embed_provider, frame_text, title=embed_title, model=model_arg, dim=dim_arg)
                if vec is None:
                    raise ClientExtractionError(503, "embedding_failed", f"{error_prefix} for entity {entity_name!r}.")
                computed[pos] = list(vec)
        new_entries.extend((keys[pos], vec) for pos, vec in computed.items())
        found.update(computed)
        return [found[pos] for pos in range(len(prepared))]

    # The new vectors of both spaces go into the cache only after each call returned a vector (`C2`: a failure stores nothing).
    new_entries: list[tuple[EmbeddingCacheKey, list[float]]] = []
    primary_model_arg = eff_embed_model if eff_embed_model and eff_embed_model != embed_pin.model else None
    primary_vecs: list[list[float]] | None = _embed_all(model_arg=primary_model_arg, dim_arg=None, space_model=eff_embed_model or embed_pin.model, error_prefix="Embedding failed") if not active_eos else None
    target_vecs: list[list[float]] | None = _embed_all(model_arg=target_space.model, dim_arg=target_space.dim, space_model=target_space.model, error_prefix=f"Dual-embed failed for target space {target_sid!r}") if (has_target and target_space is not None) else None
    for key, vec in new_entries:
        ENTITY_EMBEDDING_CACHE.put(key, vec)

    vectors: dict[int, tuple[list[float] | None, list[float] | None]] = {}
    for pos, (idx, _entity_name, _frame_text, _embed_title) in enumerate(prepared):
        p_vec = primary_vecs[pos] if primary_vecs is not None else None
        t_vec = target_vecs[pos] if target_vecs is not None else None
        vectors[idx] = (p_vec, t_vec)
    return vectors, eff_embed_model, eff_embed_provider


def _committed_document_address(db_path: Path | str, root_settings: Any, document_id: str, kb_id: int) -> str | None:
    """The Silvercord address of a committed document, for the report of the agent plugin to the user. None when the settings give no valid public address of the server or the address token cannot be made."""
    from ..collaboration.contributions import canonical_origin
    from ..store import permalinks

    origin = canonical_origin(root_settings) if root_settings is not None else None
    if origin is None:
        return None
    token = permalinks.ensure_document_token(db_path, document_id, kb_id)
    return None if token is None else permalinks.permalink_url(origin, token)


def submit_client_extraction(
    db_path: Path | str,
    *,
    kb_id: int,
    account_id: int,
    document_id: str,
    claim_token: str,
    expected_content_hash: str,
    payload: dict[str, Any] | ClientExtractionPayload,
    dry_run: bool = False,
    theme_svc: Any = None,
    kb_settings: Any = None,
    root_settings: Any = None,
    root_provider: Any = None,
    client_id: str | None = None,
    oauth_client_id: str | None = None,
    credential_id: str | None = None,
    credential_kind: str | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Run AED9 Layers 2-4 validation, dry-run or atomic DB commit, and Option B AED7 dual-embed."""
    doc_id = str(document_id or "").strip()
    if not doc_id:
        raise ClientExtractionError(400, "document_id_required", "document_id is required.")

    read_conn = dbm.connect_existing(db_path, readonly=True)
    try:
        doc_row, claim_err = _inspect_document_claim_error(
            read_conn,
            doc_id,
            kb_id=int(kb_id),
            claim_token=claim_token,
            expected_content_hash=expected_content_hash,
            require_claim_token=True,
            now=now,
        )
        if claim_err is not None:
            raise claim_err
        assert doc_row is not None
        current_lease = float(doc_row["lease_expires_at"]) if doc_row["lease_expires_at"] is not None else None
        raw_text = str(doc_row["raw_text"] or "")
        claimed_by = str(doc_row["claimed_by_client_id"] or client_id or "agent_plugin")
        resolved_oauth_client = oauth_client_id or resolve_oauth_client_id(
            read_conn, account_id=account_id, credential_id=credential_id, credential_kind=credential_kind
        )
        resolved_oauth_client_name = resolve_oauth_client_name(read_conn, resolved_oauth_client)
        recorded_client_name = agent_plugin_name(read_conn, resolved_oauth_client)
        validated, cleaned_summary, detail_html, clean_claims, dry_plan, errors, validation_warnings = _validate_and_normalize_payload(read_conn, kb_id=int(kb_id), document_id=doc_id, raw_text=raw_text, raw_payload=payload, db_path=db_path)
        rendition_bodies: dict[str, str] = {}
        renditions_stale = False
        if validated is not None:
            try:
                doc_meta = json.loads(doc_row["meta"] or "{}")
            except ValueError:
                doc_meta = {}
            renditions_stale = bool(doc_meta.get("renditions_stale"))
            wanted = requested_client_renditions(doc_meta)
            if sorted(validated.renditions) != sorted(wanted):
                errors.append({"field": "renditions", "code": "renditions_mismatch", "message": f"renditions must have exactly the templates {wanted} of rendition_prompts."})
            else:
                for template in wanted:
                    body_errors: list[dict[str, str]] = []
                    cleaned_body, _ = _validate_asciidoc_detail(validated.renditions[template], body_errors)
                    errors.extend({**e, "field": f"renditions.{template}"} for e in body_errors)
                    if cleaned_body:
                        rendition_bodies[template] = cleaned_body
            # The answers against the judgement request ids that the server issued for this claim (owner decision `PO9` option C). The store transaction checks them again before the claim ends.
            _answers, answer_errors = judgement_answers(validated.judgements, dbm.issued_client_judgement_requests(read_conn, doc_id, claim_token))
            errors.extend(answer_errors)
    finally:
        read_conn.close()

    if errors or validated is None:
        fail_res: dict[str, Any] = {
            "ok": False,
            "error": "validation_failed",
            "dry_run": bool(dry_run),
            "committed": False,
            "document_id": doc_id,
            "kb_id": int(kb_id),
            "errors": errors,
        }
        if dry_run:
            slid_lease = _slide_staged_claim_lease(None, db_path=db_path, kb_id=int(kb_id), account_id=None, document_id=doc_id, claim_token=claim_token, current_lease=current_lease, now=now)
            if slid_lease is not None:
                fail_res["lease_expires_at"] = slid_lease
        return fail_res

    cleaned_model = (validated.model or "").strip() or None
    notification_agent = resolved_oauth_client_name or (claimed_by if not _is_opaque_oauth_client_id(claimed_by) else "agent_plugin")

    cleaned_detail = sanitize_rendered_detail(remove_leading_original_link(validated.detail.strip()), format="adoc").strip()
    # The dry run and the commit both compute the embeddings (`C2`: no fallback): the dry run runs the store of the commit (owner decision `PO8`), and the resolver needs the vectors to find the candidates.
    embed_provider = check_embed_provider_ready(theme_svc=theme_svc, kb_settings=kb_settings, root_settings=root_settings, root_provider=root_provider)
    slid_lease = _slide_staged_claim_lease(None, db_path=db_path, kb_id=int(kb_id), account_id=None, document_id=doc_id, claim_token=claim_token, current_lease=current_lease, now=now, fail_if_lost=not dry_run)

    assert dry_plan is not None
    embed_conn = dbm.connect_existing(db_path, readonly=True)
    try:
        # The frames of the plan of the validation are the frames of the plan of the commit: the normalization of the plan reads only the payload (`D13`).
        precomputed_vectors, eff_embed_model, eff_embed_provider = _precompute_entity_embeddings(embed_conn, embed_provider, kb_settings=kb_settings or root_settings, plan=dry_plan)
    except ClientExtractionError:
        raise
    except (ProviderKeyRejected, ProviderBudgetExceeded, ProviderNotAllowed, ProviderNotConfigured) as exc:
        raise ClientExtractionError(403 if isinstance(exc, (ProviderKeyRejected, ProviderBudgetExceeded, ProviderNotAllowed)) else 503, getattr(exc, "code", "provider_policy"), str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        raise ClientExtractionError(503, "embedding_failed", f"Option B server embedding failed: {exc}") from exc
    finally:
        embed_conn.close()

    inputs = _StoreInputs(
        db_path=db_path,
        kb_id=int(kb_id),
        doc_id=doc_id,
        claim_token=claim_token,
        expected_content_hash=expected_content_hash,
        commit_ts=time.time() if now is None else float(now),
        validated=validated,
        cleaned_summary=cleaned_summary,
        cleaned_detail=cleaned_detail,
        detail_html=detail_html,
        clean_claims=clean_claims,
        cleaned_model=cleaned_model,
        rendition_bodies=rendition_bodies,
        renditions_stale=renditions_stale,
        claimed_by=claimed_by,
        oauth_client_id=resolved_oauth_client,
        client_name=recorded_client_name,
        references=_plan_references(dry_plan),
        settings=kb_settings or root_settings,
        embedder=PrecomputedEmbedder(precomputed_vectors, provider=embed_provider, pin=EmbedPin(eff_embed_provider, eff_embed_model)),
    )
    if dry_run:
        return _simulated_dry_run(inputs, validation_warnings=validation_warnings, lease_expires_at=slid_lease, now=now)

    atomic_conn = _open_atomic_conn(db_path)
    try:
        vstore = make_vector_store(atomic_conn, "brute", kb_id=int(kb_id))
        atomic_conn.begin_atomic()
        # `apply_extraction` writes the graph and `meta` in this transaction, calls `commit_atomic`, and then runs the hooks and the document merge candidate check on a new connection.
        _plan, store = _run_store_transaction(atomic_conn, inputs, mode="atomic", vstore=vstore)
    except es.ExtractionStoreError as exc:
        atomic_conn.rollback_atomic()
        raise ClientExtractionError(exc.status_code, exc.code, exc.message, errors=[{"field": exc.field or "payload", "code": exc.code, "message": exc.message}]) from exc
    except ClientExtractionError:
        atomic_conn.rollback_atomic()
        raise
    except (ProviderKeyRejected, ProviderBudgetExceeded, ProviderNotAllowed, ProviderNotConfigured) as exc:
        atomic_conn.rollback_atomic()
        raise ClientExtractionError(403 if isinstance(exc, (ProviderKeyRejected, ProviderBudgetExceeded, ProviderNotAllowed)) else 503, getattr(exc, "code", "provider_policy"), str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        atomic_conn.rollback_atomic()
        raise ClientExtractionError(500, "commit_failed", f"Client extraction commit failed and rolled back cleanly: {exc}") from exc
    finally:
        atomic_conn.close()

    from ..notifications import events as notification_events

    notification_events.agent_extraction_done(db_path, kb_id=int(kb_id), document_id=doc_id, agent=notification_agent)

    return {
        "ok": True,
        "dry_run": False,
        "committed": True,
        "document_id": doc_id,
        "permalink_url": _committed_document_address(db_path, root_settings, doc_id, int(kb_id)),
        "kb_id": int(kb_id),
        "extraction_status": "extracted",
        "extraction_origin": "agent_plugin",
        "client_id": claimed_by,
        "oauth_client_id": resolved_oauth_client,
        "client_name": recorded_client_name,
        "model": cleaned_model,
        "schema_version": validated.schema_version,
        "expected_content_hash": expected_content_hash,
        "summary": cleaned_summary,
        "entities_created": store.entities_created,
        "entities_linked": store.entities_linked,
        "relations_added": store.relations_added,
        "proposals_logged": store.proposals,
        # The relations that the store did not write after the entity resolution of the commit (`D17`): a merge can change an endpoint after a clean dry run.
        "relations_dropped": [{"field": f"relations[{index}]", "code": code, "message": f"The relation was not stored: {code} after the entity resolution of the commit."} for index, code in store.relations_dropped],
        # The use of the `judgements` of the payload, also in `meta.client_extraction.judgements` (interpretation 14).
        "judgements": judgement_summary(store),
        "errors": [],
    }


def _plan_references(plan: es.StorePlan) -> es.EnvelopeReferences:
    """The envelope references of a store plan, for a new plan of the same payload."""
    return es.EnvelopeReferences(entity_ids={entity.index: entity.referenced_entity_id for entity in plan.entities if entity.referenced_entity_id is not None}, relation_ids={rel.index: (rel.source_ref_id, rel.target_ref_id) for rel in plan.relations if rel.source_ref_id is not None or rel.target_ref_id is not None})


def judgement_summary(report: es.StoreReport) -> dict[str, Any]:
    """The use of the judgement answers in one run of the store (interpretation 14): the value of ``meta.client_extraction.judgements`` and of the field ``judgements`` of the commit result.

    ``answered``: the ids of the requests that the run asked and that had an answer (an answer of the payload, or the reference of an ``entity_id``, status ``answered_by_entity_id``). ``unanswered``: the ids of the requests that the run asked with no answer (the safe default applied; ``agent_unanswered``); a request with the status ``not_reached`` (the decision merged the entity at an earlier candidate) is in neither list. ``unused``: the ids of the answers that the run did not ask (no effect; ``agent_unused``). ``watch``: ``answered`` or ``agent_unanswered`` for the watch request, None when the run asked no watch question (the watch gate, interpretation 16).
    """
    watch_request = next((r for r in report.judgement_requests if r.get("kind") == "watch"), None)
    watch_status = None if watch_request is None else ("agent_unanswered" if watch_request.get("status") == "open" else "answered")
    return {"answered": [str(r["request_id"]) for r in report.judgement_requests if r.get("status") in ("answered", "answered_by_entity_id")], "unanswered": list(report.unanswered), "unused": list(report.unused), "watch": watch_status}


@dataclass(frozen=True)
class _StoreInputs:
    """The validated inputs of one run of `_run_store_transaction` (the dry run and the commit get the same inputs)."""

    db_path: Path | str
    kb_id: int
    doc_id: str
    claim_token: str
    expected_content_hash: str
    commit_ts: float
    validated: ClientExtractionPayload
    cleaned_summary: str
    cleaned_detail: str
    detail_html: str
    clean_claims: list[str]
    cleaned_model: str | None
    rendition_bodies: dict[str, str]
    renditions_stale: bool
    claimed_by: str
    oauth_client_id: str | None
    client_name: str | None
    references: es.EnvelopeReferences
    settings: Any
    embedder: PrecomputedEmbedder


def _run_store_transaction(atomic_conn: _AtomicConnection, inputs: _StoreInputs, *, mode: Literal["simulate", "atomic"], vstore: Any) -> tuple[es.StorePlan, es.StoreReport]:
    """The writes of one agent extraction in the open transaction of ``atomic_conn`` (``begin_atomic``). The dry run and the commit run this one function, thus the dry run asks the judgement requests at the same points and with the same code as the commit (owner decision `PO8`).

    Mode ``simulate`` (dry run): `extraction_store.apply_extraction` stops after the watch step; the caller always rolls back the transaction (``rollback_atomic``). Mode ``atomic`` (commit): `extraction_store.apply_extraction` calls ``commit_atomic`` and then runs the hooks on a new connection.

    The steps: the answers of the payload are checked against the issued request ids of the claim before the claim ends (`PO9` option C, 422 ``unknown_judgement_request``); the guarded ``documents`` UPDATE ends the claim (409 when the claim changed); the issued ids of the claim go in the same transaction; the renditions; the clean-up of the earlier run (`D22`); the ``extractions`` row; the plan in the transaction with the cleaned summary as the context of the relation judgements (the summary that the API path stores); the envelope keys of ``meta``; the inbox row; the watch gate (`agent_watch_gate`); the store with the port `extraction_store.AgentJudgements`.
    """
    validated = inputs.validated
    kb_id = int(inputs.kb_id)
    doc_id = inputs.doc_id
    commit_ts = inputs.commit_ts
    answers, answer_errors = judgement_answers(validated.judgements, dbm.issued_client_judgement_requests(atomic_conn, doc_id, inputs.claim_token))
    if answer_errors:
        raise ClientExtractionError(422, answer_errors[0]["code"], answer_errors[0]["message"], errors=answer_errors)

    # Re-check and transition document state atomically at transaction start to eliminate TOCTOU races.
    from ..translation.detect import compatible_meta_lang, detect_language

    meta_lang = validated.lang.strip() if validated.lang and validated.lang.strip() else None
    summary_lang = (detect_language(inputs.cleaned_summary, format="plain") or compatible_meta_lang(inputs.cleaned_summary, meta_lang)) if (inputs.cleaned_summary or "").strip() else None
    detail_lang = (detect_language(inputs.cleaned_detail, format="adoc") or compatible_meta_lang(inputs.cleaned_detail, meta_lang)) if (inputs.cleaned_detail or "").strip() else None
    cur = atomic_conn.execute(
        "UPDATE documents SET extraction_status='extracted', detail=?, detail_format='adoc', detail_html=?, summary_lang=?, detail_lang=?, claim_token=NULL, lease_expires_at=NULL, claimed_by_client_id=NULL "
        "WHERE id=? AND kb_id=? AND extraction_status='pending' AND claim_token=? AND content_hash=? AND lease_expires_at IS NOT NULL AND lease_expires_at > ?",
        (inputs.cleaned_detail, inputs.detail_html, summary_lang, detail_lang, doc_id, kb_id, inputs.claim_token, inputs.expected_content_hash, commit_ts),
    )
    if cur.rowcount != 1:
        atomic_conn.rollback_atomic()
        _, race_err = _inspect_document_claim_error(atomic_conn, doc_id, kb_id=kb_id, claim_token=inputs.claim_token, expected_content_hash=inputs.expected_content_hash, require_claim_token=True, now=commit_ts)
        raise race_err or ClientExtractionError(409, "claim_conflict", "Document claim state changed before commit.")
    # The claim ends with the commit, thus its issued judgement request ids go in the same transaction.
    dbm.delete_client_judgement_requests(atomic_conn, doc_id)
    # The side effects of a new body, as `set_document_detail` of the API path makes them (`D23`).
    dbm.mark_document_detail_changed(atomic_conn, doc_id, kb_id=kb_id)
    # The body is the 대표 정리본 of the template standard (Section 5.1 rule 4); the other bodies are the requested renditions.
    lineage = {"provider": "agent_plugin", "model": inputs.cleaned_model or ""}
    renditions_store.record_primary(atomic_conn, doc_id, kb_id, lineage=lineage, now=commit_ts)
    for template, body in inputs.rendition_bodies.items():
        renditions_store.store_additional(atomic_conn, doc_id, kb_id, template=template, detail=body, lineage=lineage, now=commit_ts)
    if inputs.renditions_stale:
        for template in ADDITIONAL_RENDITION_TEMPLATES:
            if template not in inputs.rendition_bodies:
                renditions_store.delete_additional(atomic_conn, doc_id, kb_id, template)

    # The clean-up of the earlier run (`D22`) keeps each stored entity that the payload names by reference: the dry run validated the payload against these entities, thus the commit plan must find them (`PP2` audit 1, B1).
    references = inputs.references
    referenced_ids = {*references.entity_ids.values(), *(ref for pair in references.relation_ids.values() for ref in pair if ref is not None)}
    dbm.rollback_document_graph_contributions(atomic_conn, [doc_id], prune_orphans=True, kb_id=kb_id, keep_entity_ids=referenced_ids)
    atomic_conn.execute("DELETE FROM extractions WHERE document_id=? AND kb_id=?", (doc_id, kb_id))
    atomic_conn.execute("DELETE FROM proposals WHERE document_id=? AND kb_id=?", (doc_id, kb_id))

    raw_response = {
        "summary": inputs.cleaned_summary,
        "key_claims": inputs.clean_claims,
        "entities": [ee.model_dump() for ee in validated.entities],
        "relations": [rr.model_dump() for rr in validated.relations],
        "extraction_origin": "agent_plugin",
        "client_id": inputs.claimed_by,
        "oauth_client_id": inputs.oauth_client_id,
        "client_name": inputs.client_name,
        "model": inputs.cleaned_model,
        "schema_version": validated.schema_version,
        "prompt_version": PROMPT_VERSION,
        "prompt_template": PRIMARY_RENDITION_TEMPLATE,
        "template_version": rendition_template(PRIMARY_RENDITION_TEMPLATE).version,
        "expected_content_hash": inputs.expected_content_hash,
    }
    doc_ref = document_ref(atomic_conn, doc_id, kb_id=kb_id)
    dbm.log_extraction(atomic_conn, document_id=doc_id, provider="agent_plugin", model=inputs.cleaned_model or "", prompt_version=PROMPT_VERSION, raw_response=json.dumps(raw_response, ensure_ascii=False), kb_id=kb_id)
    ext_row = atomic_conn.execute("SELECT id FROM extractions WHERE document_id=? AND kb_id=? ORDER BY id DESC LIMIT 1", (doc_id, kb_id)).fetchone()
    ext_id = int(ext_row[0]) if ext_row is not None else None

    # The one store function of both paths (EXTRACTION_PATH_PARITY_DESIGN.md Section 9.2). The plan is made again in the transaction, after the clean-up of the earlier run.
    plan = es.plan_extraction(atomic_conn, validated, kb_id=kb_id, document=doc_ref, references=references)
    if plan.errors:
        first_error = plan.errors[0]
        raise ClientExtractionError(first_error.status_code, first_error.code, first_error.message, errors=[{"field": e.field or "entities", "code": e.code, "message": e.message} for e in plan.errors])
    # The context of the relation judgements is the summary that the store keeps (`clean_plain_summary`), as on the API path (`PP3` map Section 7).
    plan = replace(plan, summary=inputs.cleaned_summary)

    # The envelope keys of the agent payload (`envelope.payload_format` in `ALLOWED_PATH_DIFFERENCES`).
    envelope_meta: dict[str, Any] = {}
    if inputs.rendition_bodies:
        # The requests are done; a later re-extraction does not ask for them again.
        envelope_meta[RENDITION_REQUESTS_META_KEY] = []
    if inputs.renditions_stale:
        envelope_meta["renditions_stale"] = False
    if validated.focus and validated.focus.strip():
        envelope_meta["focus"] = validated.focus.strip()
    if validated.lang and validated.lang.strip():
        envelope_meta["lang"] = validated.lang.strip()
    if envelope_meta:
        dbm.update_document_meta(atomic_conn, doc_id, envelope_meta, kb_id=kb_id)
    inbox_row = atomic_conn.execute("SELECT id, source FROM raw_inbox WHERE document_id=? AND kb_id=? AND status='staged' ORDER BY id DESC LIMIT 1", (doc_id, kb_id)).fetchone()
    atomic_conn.execute("UPDATE raw_inbox SET status='done' WHERE document_id=? AND kb_id=? AND status='staged'", (doc_id, kb_id))
    partial_row = atomic_conn.execute("SELECT partial FROM documents WHERE id=? AND kb_id=?", (doc_id, kb_id)).fetchone()
    classify_watch = agent_watch_gate(staged_inbox=inbox_row is not None, inbox_source=inbox_row["source"] if inbox_row is not None else None, partial=bool(partial_row is not None and partial_row[0]), renditions_stale=inputs.renditions_stale)

    client_provenance = {
        "extraction_origin": "agent_plugin",
        "client_id": inputs.claimed_by,
        "oauth_client_id": inputs.oauth_client_id,
        "client_name": inputs.client_name,
        "model": inputs.cleaned_model,
        "schema_version": validated.schema_version,
        "prompt_version": PROMPT_VERSION,
        "prompt_template": PRIMARY_RENDITION_TEMPLATE,
        "template_version": rendition_template(PRIMARY_RENDITION_TEMPLATE).version,
        "expected_content_hash": inputs.expected_content_hash,
        "committed_at": commit_ts,
    }

    def _finalize_provenance(store: es.StoreReport) -> tuple[dict[str, Any], tuple[str, ...]]:
        """The provenance keys of the agent path with the use of the judgement answers (interpretation 14); the keys of the API path go (`D9`, `D18`)."""
        return {"extraction_origin": "agent_plugin", "client_extraction": {**client_provenance, "judgements": judgement_summary(store)}}, es.API_PROVENANCE_META_KEYS

    # `is_revision`: the document row exists before the commit (the stage made it), as in the dedup rule of the API path (`D8`). The `simulate` mode runs no hooks and has no hook database.
    provenance = es.ExtractionProvenance(path="agent", extraction_id=ext_id, inbox_id=int(inbox_row["id"]) if inbox_row is not None else None, is_revision=True, graph_only=False, classify_watch=classify_watch, settings=inputs.settings, recorded_at=commit_ts, meta_finalizer=_finalize_provenance, cancel_check=None, on_progress=None, hook_db_path=Path(inputs.db_path) if mode == "atomic" else None)
    report = es.apply_extraction(atomic_conn, plan, es.AgentJudgements(answers), provenance=provenance, commit_mode=mode, vstore=vstore, embedder=inputs.embedder)
    return plan, report


def _reference_not_used_warnings(plan: es.StorePlan, report: es.StoreReport) -> list[dict[str, str]]:
    """The dry-run warning ``entity_reference_not_used`` for each entity with ``entity_id`` that the simulated resolution did not merge into the referenced entity (interpretation 15): Gate 1 or Gate 3 merged it into another entity, or the resolver made a new entity. The store writes what the resolver decided, as on the API path."""
    out: list[dict[str, str]] = []
    for entity, res in zip(plan.entities, report.resolution_results):
        ref_id = entity.referenced_entity_id
        if ref_id is None or res.entity.id == ref_id:
            continue
        item = f"entities[{entity.index}].entity_id"
        if res.created:
            what = "the resolver makes a new entity"
        else:
            what = f"the resolver merges the entity into {res.entity.name!r} ({res.entity.type}), another entity"
        out.append({"field": item, "code": "entity_reference_not_used", "message": f"The commit does not merge {entity.name!r} into the referenced entity {ref_id!r}: {what}. The reference is a candidate of the resolver, not a forced merge."})
    return out


def _simulated_dry_run(inputs: _StoreInputs, *, validation_warnings: list[dict[str, str]], lease_expires_at: float | None, now: float | None) -> dict[str, Any]:
    """The dry run after a validation with no errors (owner decision `PO8`): run the store of the commit (`_run_store_transaction`, mode ``simulate``) in a transaction that is always rolled back, then record the issued judgement request ids of the claim (`PO9` option C) on a new connection.

    The result has ``judgement_requests`` (the requests that the run asked, `extraction_store.judgement_request_dicts`) and the warnings ``agent_unused`` (an answer of the payload that the run did not ask; it has no effect), ``judgement_ignored_by_entity_id`` (an answer ``same_entity: false`` to a request that the ``entity_id`` reference answers; it has no effect), and ``entity_reference_not_used``. An error of the store (for example a bridge target) gives a result with ``ok`` False and the error, as an error of the validation.
    """
    doc_id = inputs.doc_id
    kb_id = int(inputs.kb_id)
    atomic_conn = _open_atomic_conn(inputs.db_path)
    try:
        vstore = make_vector_store(atomic_conn, "brute", kb_id=kb_id)
        atomic_conn.begin_atomic()
        try:
            plan, report = _run_store_transaction(atomic_conn, inputs, mode="simulate", vstore=vstore)
        finally:
            # The simulation keeps no write.
            atomic_conn.rollback_atomic()
    except (es.ExtractionStoreError, ClientExtractionError) as exc:
        if isinstance(exc, ClientExtractionError) and (exc.status_code != 422 or not exc.errors):
            raise
        store_errors = exc.errors if isinstance(exc, ClientExtractionError) else [{"field": exc.field or "payload", "code": exc.code, "message": exc.message}]
        fail_res: dict[str, Any] = {"ok": False, "error": "validation_failed", "dry_run": True, "committed": False, "document_id": doc_id, "kb_id": kb_id, "errors": store_errors}
        if lease_expires_at is not None:
            fail_res["lease_expires_at"] = lease_expires_at
        return fail_res
    except (ProviderKeyRejected, ProviderBudgetExceeded, ProviderNotAllowed, ProviderNotConfigured) as exc:
        raise ClientExtractionError(403 if isinstance(exc, (ProviderKeyRejected, ProviderBudgetExceeded, ProviderNotAllowed)) else 503, getattr(exc, "code", "provider_policy"), str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        raise ClientExtractionError(500, "dry_run_failed", f"The simulation of the commit failed; nothing was written: {exc}") from exc
    finally:
        atomic_conn.close()

    issued = [(str(request["request_id"]), str(request["kind"])) for request in report.judgement_requests]
    if issued:
        rw_conn = dbm.connect_existing(inputs.db_path)
        try:
            dbm.record_client_judgement_requests(rw_conn, doc_id, inputs.claim_token, issued, now=now)
            rw_conn.commit()
        finally:
            rw_conn.close()

    warnings: list[dict[str, str]] = list(validation_warnings)
    if inputs.cleaned_model is None:
        warnings.append({"field": "model", "code": "model_missing", "message": "model was omitted; set payload.model to the active processing LLM model name (for example 'gemini-3.8-flash' or 'claude-sonnet-4-6') when known. Without a model, the document shows the name of the agent plugin."})
    warnings.extend(_reference_not_used_warnings(plan, report))
    for request_id in report.unused:
        warnings.append({"field": f"judgements.{request_id}", "code": "agent_unused", "message": f"The run with this payload does not ask the request {request_id!r}; its answer has no effect. An earlier answer can change the later requests."})
    for request_id in report.ignored_by_entity_id:
        warnings.append({"field": f"judgements.{request_id}", "code": "judgement_ignored_by_entity_id", "message": f"The request {request_id!r} is about the entity that the entity_id of the payload entity names; the reference is the SAME answer, thus the answer same_entity: false has no effect. Remove entity_id to keep the entities apart."})
    validated = inputs.validated
    dry_res: dict[str, Any] = {
        "ok": True,
        "dry_run": True,
        "committed": False,
        "document_id": doc_id,
        "kb_id": kb_id,
        "expected_content_hash": str(inputs.expected_content_hash),
        "model": inputs.cleaned_model,
        "summary": inputs.cleaned_summary,
        "entities_count": len(validated.entities),
        "relations_count": len(validated.relations),
        "key_claims_count": len(inputs.clean_claims),
        "detail_chars": len(inputs.cleaned_detail),
        # The requests of the store run with the answers of this payload; an `open` request gets the safe default at the commit.
        "judgement_requests": report.judgement_requests,
        "warnings": warnings,
        "errors": [],
    }
    if lease_expires_at is not None:
        dry_res["lease_expires_at"] = lease_expires_at
    return dry_res


class PrecomputedEmbedder:
    """The embedding port of the agent path (`D21`): the vectors are computed before the transaction (`_precompute_entity_embeddings`), and the store gets them by the entity index of the plan. The resolver can still call ``provider`` for a merge into the target space; an error there fails the commit (``fail_on_target_error``)."""

    fail_on_target_error: bool = True

    def __init__(self, vectors: dict[int, tuple[list[float] | None, list[float] | None]], *, provider: Any, pin: EmbedPin) -> None:
        self._vectors = vectors
        self.provider = provider
        self.pin = pin

    def embed_fn(self, entity: es.PlannedEntity) -> Callable[[], list[float] | None] | None:
        primary, _target = self._vectors.get(entity.index, (None, None))
        if primary is None:
            return None
        vector = list(primary)
        return lambda: vector

    def target_vec(self, entity: es.PlannedEntity) -> Sequence[float] | None:
        return self._vectors.get(entity.index, (None, None))[1]
