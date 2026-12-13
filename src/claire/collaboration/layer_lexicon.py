"""Deterministic read-only reference lexicon builder, pre-commit bridge validation, and post-ingest suggestion scanner (zero LLM calls)."""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass
from typing import Any

from ..core import ids
from ..ontology import tbox
from ..ontology import bridges as _bridges_mod
from ..ontology.base import normalize_name
from ..ontology.bridges import (
    BridgeKind,
    BridgeWorldviewError,
    MENTION_BRIDGE_KINDS,
    check_bridge_worldview,
    is_bridge_class_compatible,
    is_work_like_type as _is_work_like_type,
    parse_bridge_kind,
)
from ..store import db as dbm
from ..store import layer_bridges
from . import worldview as worldview_mod

MAX_LEXICON_ENTRIES = 60
MAX_LEXICON_CHARS = 6000
MAX_LEXICON_SUMMARY_CHARS = 140
MAX_SOURCE_TEXT_WINDOW = 8000
MIN_SUGGESTION_NAME_LEN = 3
_MAX_DISPLAY_ALIASES = 8

_TOKEN_RE = re.compile(r"[0-9a-zA-Z가-힣_\-]+")
_ASCII_TOKEN_RE = re.compile(r"^[0-9a-zA-Z_\-]+$")


class BridgeTargetValidationError(ValueError):
    """Raised when an extracted cross-layer bridge target fails deterministic validation."""

    def __init__(self, code: str, *, status_code: int = 422, message: str | None = None) -> None:
        self.code = code
        self.status_code = int(status_code)
        self.message = message or code
        super().__init__(self.message)


@dataclass(frozen=True, slots=True)
class ValidatedBridgeTarget:
    """Deterministic pre-commit resolution result for one extracted bridge target (theme-anchored or direct-KB)."""

    target_theme_id: int | None
    resolved_target_kb_id: int
    resolved_target_entity_id: str
    target_norm_name: str
    target_entity_type: str
    bridge_kind: BridgeKind
    target_kb_id: int | None = None


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=? LIMIT 1", (table,)).fetchone() is not None


def _loads_list(raw: Any) -> list[Any]:
    if not raw:
        return []
    try:
        parsed = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError):
        return []
    return parsed if isinstance(parsed, list) else []


def _loads_dict(raw: Any) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _single_line(text: str) -> str:
    return " ".join(str(text or "").split()).strip()


def _neutralize_lexicon_tags(text: str) -> str:
    return re.sub(r"<(\s*/?\s*reference_layer_lexicon)\b", r"&lt;\1", text, flags=re.IGNORECASE)


def _tokenize(text: str) -> set[str]:
    return {tok.casefold() for tok in _TOKEN_RE.findall(text or "") if tok}


def _phrase_in_text(norm_phrase: str, doc_casefold: str, doc_tokens: set[str]) -> bool:
    if not norm_phrase or len(norm_phrase) < 2:
        return False
    if _ASCII_TOKEN_RE.fullmatch(norm_phrase) and len(norm_phrase) <= 4:
        return norm_phrase in doc_tokens
    return norm_phrase in doc_casefold


def _hidden_doc_ids_for_kb(conn: sqlite3.Connection, kb_id: int) -> set[str]:
    hidden = dbm.hidden_document_ids(conn, kb_id=int(kb_id)) | dbm.pending_document_ids(conn, kb_id=int(kb_id))
    if _table_exists(conn, "purged_tombstones"):
        rows = conn.execute("SELECT id FROM purged_tombstones WHERE kb_id=?", (int(kb_id),)).fetchall()
        hidden |= {str(r[0]) for r in rows}
    return hidden


def _visible_source_count(sources_raw: Any, hidden_docs: set[str]) -> tuple[bool, int]:
    sources = _loads_list(sources_raw)
    if not sources:
        return True, 0
    visible = [str(src) for src in sources if str(src) not in hidden_docs]
    if not visible:
        return False, 0
    return True, len(visible)


def _hint_snippet(observations_raw: Any, props_raw: Any) -> str:
    props = _loads_dict(props_raw)
    summary = _single_line(str(props.get("summary") or ""))
    candidate = summary
    if not candidate:
        for item in _loads_list(observations_raw):
            text = _single_line(str(item))
            if text:
                candidate = text
                break
    if not candidate:
        return ""
    if len(candidate) > MAX_LEXICON_SUMMARY_CHARS:
        return candidate[: MAX_LEXICON_SUMMARY_CHARS - 3].rstrip() + "..."
    return candidate


# _is_work_like_type and is_bridge_class_compatible live in ontology.bridges (CB7 single source of truth).


def build_reference_lexicon(conn: sqlite3.Connection, kb_id: int, title: str | None = None, raw_text: str | None = None) -> str:
    """Build a bounded read-only reference lexicon from active subscribed themes and direct-KB layers (CB6, CB8).

    The worldview of an entry is the target worldview that ``validate_bridge_target`` uses: the knowledge type of the theme or of the shared target knowledge base, else (a personal target knowledge base) the worldview of the entity. An entity of a personal target knowledge base that is not judged has no entry, because a bridge to it is refused (rule U10).
    """
    if not _table_exists(conn, "kb_layer_subscriptions") or not _table_exists(conn, "entities"):
        return ""
    subs = layer_bridges.list_subscriptions(conn, int(kb_id), mode="active", auto_ground_only=True)
    if not subs:
        return ""

    doc_window = f"{title or ''}\n{(raw_text or '')[:MAX_SOURCE_TEXT_WINDOW]}"
    doc_casefold = " ".join(doc_window.casefold().split())
    doc_tokens = _tokenize(doc_casefold)

    candidates: list[tuple[int, int, str, str, str]] = []
    seen_keys: set[tuple[str, int, int, str]] = set()
    hidden_cache: dict[int, set[str]] = {}

    for sub in subs:
        if sub.get("target_theme_id") is not None:
            if not _table_exists(conn, "themes"):
                continue
            res = layer_bridges.resolve_theme_canonical(conn, int(sub["target_theme_id"]), preferred_kb_id=sub["preferred_kb_id"])
            if res.resolved_theme_id is None or res.theme_state != "active" or res.canonical_kb_id is None:
                continue
            target_kb_id = int(res.canonical_kb_id)
            if target_kb_id == int(kb_id):
                continue
            target_kind = "theme"
            target_scope_id = int(res.resolved_theme_id)
            ref_num_str = ids.format_public_id(int(res.theme_number)) if res.theme_number is not None else str(res.resolved_theme_id)
            layer_wv: str | None = res.theme_knowledge_type
        elif sub.get("target_kb_id") is not None:
            resolved = layer_bridges.resolve_subscription_target(conn, sub)
            if not resolved["active"] or resolved["resolved_kb_id"] is None:
                continue
            target_kb_id = int(resolved["resolved_kb_id"])
            if target_kb_id == int(kb_id):
                continue
            target_kind = "kb"
            target_scope_id = target_kb_id
            ref_num_str = str(resolved["kb_number"] or target_kb_id)
            # ``None`` for a personal target knowledge base: each entry has the worldview of its entity.
            layer_wv = resolved["worldview"]
        else:
            continue

        hidden_docs = hidden_cache.setdefault(target_kb_id, _hidden_doc_ids_for_kb(conn, target_kb_id))
        ent_rows = conn.execute(
            "SELECT id, type, name, norm_name, aliases, props, observations, sources, worldview FROM entities WHERE kb_id=? ORDER BY id ASC",
            (target_kb_id,),
        ).fetchall()
        for er in ent_rows:
            ent_id = str(er["id"])
            key = (target_kind, target_scope_id, target_kb_id, ent_id)
            if key in seen_keys:
                continue
            visible, support_count = _visible_source_count(er["sources"], hidden_docs)
            if not visible:
                continue
            worldview = layer_wv if layer_wv is not None else worldview_mod.effective_unit_worldview(None, er["worldview"])
            if worldview is None:
                continue
            seen_keys.add(key)

            clean_name = _single_line(str(er["name"] or ""))
            if not clean_name:
                continue
            etype = _single_line(str(er["type"] or "Concept"))
            raw_aliases = _loads_list(er["aliases"])
            clean_aliases = []
            seen_alias_cf: set[str] = {clean_name.casefold()}
            for a in raw_aliases:
                ca = _single_line(str(a or ""))
                if ca and ca.casefold() not in seen_alias_cf:
                    seen_alias_cf.add(ca.casefold())
                    clean_aliases.append(ca)

            overlap_score = 0
            variants = [clean_name, *clean_aliases]
            matched_tokens: set[str] = set()
            for var in variants:
                norm_var = normalize_name(var)
                if not norm_var:
                    continue
                if _phrase_in_text(norm_var, doc_casefold, doc_tokens):
                    overlap_score += 3
                matched_tokens |= (_tokenize(norm_var) & doc_tokens)
            overlap_score += len(matched_tokens)

            alias_part = f" (aliases: {', '.join(clean_aliases[:_MAX_DISPLAY_ALIASES])})" if clean_aliases else ""
            snippet = _hint_snippet(er["observations"], er["props"])
            if target_kind == "kb":
                head = f"[kb:{ref_num_str}|{worldview}|ent:{ent_id}|type:{etype}] {clean_name}{alias_part}"
            else:
                head = f"[theme:{ref_num_str}|{worldview}|kb:{target_kb_id}|ent:{ent_id}|type:{etype}] {clean_name}{alias_part}"
            raw_line = f"{head} — {snippet}" if snippet else head
            line = _neutralize_lexicon_tags(raw_line)
            candidates.append((overlap_score, support_count, f"{target_kind}:{ref_num_str}", ent_id, line))

    if not candidates:
        return ""

    candidates.sort(key=lambda item: (-item[0], -item[1], item[2], item[3]))

    lines: list[str] = []
    total_chars = 0
    for _, _, _, _, line in candidates:
        if len(lines) >= MAX_LEXICON_ENTRIES:
            break
        added = len(line) + (1 if lines else 0)
        if total_chars + added > MAX_LEXICON_CHARS:
            if not lines:
                lines.append(line[:MAX_LEXICON_CHARS])
            break
        lines.append(line)
        total_chars += added
    return "\n".join(lines)


def validate_bridge_target(
    conn: sqlite3.Connection,
    *,
    kb_id: int,
    source_entity_type: str,
    bridge_kind: str,
    target_theme_number: str | None = None,
    target_kb_number: str | None = None,
    target_entity_id: str,
    source_entity_worldview: str | None,
) -> ValidatedBridgeTarget:
    """Validate one extracted cross-layer bridge target (theme-anchored or direct-KB) deterministically before DB commit.

    ``source_entity_worldview`` is the worldview that the source entity has after the commit (the extracted worldview of the entity, or ``None`` when it is not judged). The source worldview of the bridge is the effective worldview of that entity (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 12, rule U9): in a personal knowledge base an entity that is not judged refuses the bridge with ``bridge_source_unjudged`` (rule U10). The target worldview is the knowledge type of the target theme or of the shared target knowledge base, else the worldview of the target entity (a personal target knowledge base); a target entity that is not judged refuses the bridge with ``bridge_target_unjudged``.
    """
    try:
        kind = parse_bridge_kind(bridge_kind)
    except BridgeWorldviewError as exc:
        raise BridgeTargetValidationError("bridge_kind_worldview_mismatch", status_code=422, message=str(exc)) from None

    raw_theme_num = str(target_theme_number or "").strip()
    raw_kb_num = str(target_kb_number or "").strip()
    if not raw_theme_num and not raw_kb_num:
        raise BridgeTargetValidationError("bridge_target_not_subscribed", status_code=422, message="Either target_theme_number or target_kb_number must be provided.")

    if not _table_exists(conn, "kb_layer_subscriptions"):
        raise BridgeTargetValidationError("bridge_target_not_subscribed", status_code=422, message="Layer subscriptions are not initialized.")

    resolved_theme_id: int | None = None
    direct_target_kb_id: int | None = None
    target_kb_id: int
    target_wv: str | None

    if raw_theme_num:
        try:
            parsed_num = ids.parse_public_id(raw_theme_num)
        except (TypeError, ValueError):
            raise BridgeTargetValidationError("bridge_target_not_subscribed", status_code=422, message=f"Invalid target_theme_number: {target_theme_number!r}") from None
        if not _table_exists(conn, "themes"):
            raise BridgeTargetValidationError("bridge_target_not_subscribed", status_code=422, message="Theme subscriptions are not initialized.")
        trow = conn.execute("SELECT id FROM themes WHERE number=?", (int(parsed_num),)).fetchone()
        if trow is None:
            raise BridgeTargetValidationError("bridge_target_not_subscribed", status_code=422, message=f"Theme {raw_theme_num!r} is not subscribed.")
        requested_theme_id = int(trow[0])
        theme = layer_bridges.resolve_active_theme(conn, requested_theme_id)
        if theme is None or theme["state"] != "active":
            raise BridgeTargetValidationError("bridge_target_not_subscribed", status_code=422, message=f"Theme {raw_theme_num!r} is not active.")
        resolved_theme_id = int(theme["id"])
        sub = layer_bridges.get_subscription(conn, int(kb_id), resolved_theme_id)
        if sub is None and requested_theme_id != resolved_theme_id:
            sub = layer_bridges.get_subscription(conn, int(kb_id), requested_theme_id)
        if sub is None or sub["mode"] != "active":
            raise BridgeTargetValidationError("bridge_target_not_subscribed", status_code=422, message=f"Knowledge base {kb_id} does not have an active subscription to theme {raw_theme_num!r}.")
        canon = layer_bridges.resolve_theme_canonical(conn, resolved_theme_id, preferred_kb_id=sub["preferred_kb_id"])
        if canon.canonical_kb_id is None:
            raise BridgeTargetValidationError("bridge_target_not_found", status_code=422, message=f"Theme {raw_theme_num!r} has no active canonical knowledge base.")
        target_kb_id = int(canon.canonical_kb_id)
        target_wv = str(theme["knowledge_type"])
    else:
        try:
            parsed_kb_num = ids.parse_public_id(raw_kb_num)
        except (TypeError, ValueError):
            raise BridgeTargetValidationError("bridge_target_not_subscribed", status_code=422, message=f"Invalid target_kb_number: {target_kb_number!r}") from None
        krow = conn.execute("SELECT id, state FROM knowledge_bases WHERE number=?", (int(parsed_kb_num),)).fetchone()
        if krow is None or str(krow[1] or "active") != "active":
            raise BridgeTargetValidationError("bridge_target_not_subscribed", status_code=422, message=f"Knowledge base {raw_kb_num!r} is not active or not subscribed.")
        direct_target_kb_id = int(krow[0])
        sub = layer_bridges.get_subscription(conn, int(kb_id), target_kb_id=direct_target_kb_id)
        if sub is None or sub["mode"] != "active":
            raise BridgeTargetValidationError("bridge_target_not_subscribed", status_code=422, message=f"Knowledge base {kb_id} does not have an active direct subscription to knowledge base {raw_kb_num!r}.")
        target_kb_id = direct_target_kb_id
        target_wv = None

    clean_ent_id = str(target_entity_id or "").strip()
    if not clean_ent_id:
        raise BridgeTargetValidationError("bridge_target_not_found", status_code=422, message="target_entity_id must not be empty.")
    ent_row = conn.execute(
        "SELECT id, type, name, norm_name, sources FROM entities WHERE id=? AND kb_id=?",
        (clean_ent_id, target_kb_id),
    ).fetchone()
    if ent_row is None:
        raise BridgeTargetValidationError("bridge_target_not_found", status_code=422, message=f"Target entity {clean_ent_id!r} was not found in target knowledge base {target_kb_id}.")
    hidden_docs = _hidden_doc_ids_for_kb(conn, target_kb_id)
    visible, _ = _visible_source_count(ent_row["sources"], hidden_docs)
    if not visible:
        raise BridgeTargetValidationError("bridge_target_not_found", status_code=422, message=f"Target entity {clean_ent_id!r} is not backed by visible documents in target knowledge base {target_kb_id}.")

    source_wv = worldview_mod.effective_unit_worldview(layer_bridges.layer_kb_worldview(conn, int(kb_id)), source_entity_worldview)
    if source_wv is None:
        raise BridgeTargetValidationError(layer_bridges.BRIDGE_SOURCE_UNJUDGED, status_code=422, message=layer_bridges.BRIDGE_SOURCE_UNJUDGED_MESSAGE)
    if target_wv is None:
        target_wv = layer_bridges.direct_target_worldview(conn, target_kb_id, clean_ent_id)
    if target_wv is None:
        raise BridgeTargetValidationError(layer_bridges.BRIDGE_TARGET_UNJUDGED, status_code=422, message=layer_bridges.BRIDGE_TARGET_UNJUDGED_MESSAGE)
    try:
        check_bridge_worldview(source_wv, target_wv, kind)
    except BridgeWorldviewError as exc:
        raise BridgeTargetValidationError("bridge_kind_worldview_mismatch", status_code=422, message=str(exc)) from None

    target_etype = str(ent_row["type"])
    if not is_bridge_class_compatible(source_entity_type, target_etype, kind):
        raise BridgeTargetValidationError(
            "bridge_homonym_disjoint_blocked",
            status_code=422,
            message=f"Bridge blocked by CB7 TBox compatibility guard: {source_entity_type!r} -> {target_etype!r} ({kind.value}).",
        )

    target_norm = str(ent_row["norm_name"] or normalize_name(str(ent_row["name"] or "")) or clean_ent_id)
    return ValidatedBridgeTarget(
        target_theme_id=resolved_theme_id,
        target_kb_id=direct_target_kb_id,
        resolved_target_kb_id=target_kb_id,
        resolved_target_entity_id=clean_ent_id,
        target_norm_name=target_norm,
        target_entity_type=target_etype,
        bridge_kind=kind,
    )


def detect_bridge_suggestions(conn: sqlite3.Connection, *, kb_id: int, document_id: str) -> list[dict[str, Any]]:
    """Scan unbridged entities of a committed document against unsubscribed active public themes, active direct-KB layers, and unsubscribed public shared KBs without themes (CB6, CB7; zero LLM calls).

    The source worldview of a suggestion is the effective worldview of its source entity (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 12, rule U9). An entity that is not judged (in a personal knowledge base) gets no suggestion (rule U10). The target worldview is the knowledge type of the target theme or of the shared target knowledge base, else the worldview of the target entity (a personal target knowledge base).
    """
    required_tables = ("documents", "entities", "kb_layer_subscriptions", "cross_layer_bridges", "cross_layer_bridge_suggestions")
    if any(not _table_exists(conn, tbl) for tbl in required_tables):
        return []

    drow = conn.execute(
        "SELECT id, title, raw_text, COALESCE(hidden, 0) AS hidden, COALESCE(extraction_status, 'extracted') AS extraction_status FROM documents WHERE id=? AND kb_id=?",
        (document_id, int(kb_id)),
    ).fetchone()
    if drow is None or int(drow["hidden"] or 0) != 0 or str(drow["extraction_status"]) == "pending":
        return []
    if _table_exists(conn, "purged_tombstones") and conn.execute("SELECT 1 FROM purged_tombstones WHERE id=? AND kb_id=?", (document_id, int(kb_id))).fetchone() is not None:
        return []

    if conn.execute("SELECT 1 FROM knowledge_bases WHERE id=?", (int(kb_id),)).fetchone() is None:
        return []
    source_kb_type = layer_bridges.layer_kb_worldview(conn, int(kb_id))

    doc_entities: list[dict[str, Any]] = []
    doc_entity_norms: set[str] = set()
    for er in conn.execute("SELECT id, type, name, norm_name, aliases, sources, worldview FROM entities WHERE kb_id=? ORDER BY id ASC", (int(kb_id),)).fetchall():
        sources = [str(s) for s in _loads_list(er["sources"])]
        if document_id not in sources:
            continue
        aliases = [str(a) for a in _loads_list(er["aliases"]) if str(a).strip()]
        norms = [n for n in [normalize_name(str(er["name"] or "")), *(normalize_name(a) for a in aliases)] if len(n) >= MIN_SUGGESTION_NAME_LEN]
        doc_entity_norms.update(norms)
        doc_entities.append({"id": str(er["id"]), "type": str(er["type"]), "name": str(er["name"]), "norm_name": str(er["norm_name"] or ""), "norms": norms, "worldview": worldview_mod.effective_unit_worldview(source_kb_type, er["worldview"])})

    if not doc_entities:
        return []

    bridged_entity_ids = {
        str(r[0])
        for r in conn.execute("SELECT DISTINCT source_entity_id FROM cross_layer_bridges WHERE source_kb_id=? AND status='active'", (int(kb_id),)).fetchall()
    }
    # The names of each entity of the document count as context signals above; only a judged entity can get a suggestion.
    unbridged = [ent for ent in doc_entities if ent["id"] not in bridged_entity_ids and ent["norms"] and ent["worldview"] is not None]
    if not unbridged:
        return []

    doc_window = f"{drow['title'] or ''}\n{str(drow['raw_text'] or '')[:MAX_SOURCE_TEXT_WINDOW]}"
    doc_casefold = " ".join(doc_window.casefold().split())
    doc_tokens = _tokenize(doc_casefold)

    subscribed_theme_ids: set[int] = set()
    active_direct_sub_kb_ids: set[int] = set()
    all_direct_sub_kb_ids: set[int] = set()
    for sub in layer_bridges.list_subscriptions(conn, int(kb_id)):
        if sub.get("target_theme_id") is not None:
            tid = int(sub["target_theme_id"])
            subscribed_theme_ids.add(tid)
            active = layer_bridges.resolve_active_theme(conn, tid)
            if active is not None:
                subscribed_theme_ids.add(int(active["id"]))
        elif sub.get("target_kb_id") is not None:
            tkid = int(sub["target_kb_id"])
            all_direct_sub_kb_ids.add(tkid)
            if sub.get("mode") == "active":
                active_direct_sub_kb_ids.add(tkid)

    matched_theme_ids: set[int] = set()
    if _table_exists(conn, "kb_document_matches"):
        for mrow in conn.execute("SELECT theme_id FROM kb_document_matches WHERE kb_id=? AND document_id=? AND theme_id IS NOT NULL", (int(kb_id), document_id)).fetchall():
            matched_theme_ids.add(int(mrow[0]))

    hidden_cache: dict[int, set[str]] = {}
    created_or_updated: list[dict[str, Any]] = []
    covered_theme_kb_ids: set[int] = set()

    def _scan_target(
        *,
        target_theme_id: int | None,
        target_kb_id: int,
        target_wv: str | None,
        label: str,
        extra_terms: list[str],
        bonus_signal: int,
    ) -> None:
        """Scan one target. ``target_wv`` is the knowledge type of the target theme or of the shared target knowledge base, and ``None`` for a personal target knowledge base (each target entity then has its own worldview)."""
        # Tier 1 global real auto-reference projects public real shared KBs onto each fictional entity (v74): no redundant based_on_real suggestion toward an active public real shared KB.
        skip_fictional_sources = False
        if target_wv == "real":
            pub_row = conn.execute("SELECT is_public, is_personal, state FROM knowledge_bases WHERE id=?", (target_kb_id,)).fetchone()
            skip_fictional_sources = pub_row is not None and int(pub_row[0] or 0) == 1 and int(pub_row[1] or 0) == 0 and str(pub_row[2] or "active") == "active"

        hidden_docs = hidden_cache.setdefault(target_kb_id, _hidden_doc_ids_for_kb(conn, target_kb_id))
        target_entities: list[dict[str, Any]] = []
        norm_to_targets: dict[str, list[dict[str, Any]]] = {}
        doc_matched_target_ids: set[str] = set()

        for ter in conn.execute("SELECT id, type, name, norm_name, aliases, sources, worldview FROM entities WHERE kb_id=? ORDER BY id ASC", (target_kb_id,)).fetchall():
            visible, _ = _visible_source_count(ter["sources"], hidden_docs)
            if not visible:
                continue
            t_aliases = [str(a) for a in _loads_list(ter["aliases"]) if str(a).strip()]
            t_norms = [n for n in [normalize_name(str(ter["name"] or "")), *(normalize_name(a) for a in t_aliases)] if len(n) >= MIN_SUGGESTION_NAME_LEN]
            if not t_norms:
                continue
            t_info = {
                "id": str(ter["id"]),
                "type": str(ter["type"]),
                "name": str(ter["name"]),
                "norm_name": str(ter["norm_name"] or t_norms[0]),
                "norms": t_norms,
                "worldview": target_wv if target_wv is not None else worldview_mod.effective_unit_worldview(None, ter["worldview"]),
            }
            target_entities.append(t_info)
            for nv in t_norms:
                norm_to_targets.setdefault(nv, []).append(t_info)
                if nv in doc_entity_norms or _phrase_in_text(nv, doc_casefold, doc_tokens):
                    doc_matched_target_ids.add(t_info["id"])

        if not target_entities:
            return

        context_terms: set[str] = set()
        for part in [label, *re.split(r"[·,/|]+", label), *extra_terms]:
            norm_part = normalize_name(part)
            if len(norm_part) >= MIN_SUGGESTION_NAME_LEN:
                context_terms.add(norm_part)
        doc_matching_context_terms = {term for term in context_terms if term in doc_entity_norms or _phrase_in_text(term, doc_casefold, doc_tokens)}

        for src_ent in unbridged:
            source_wv = src_ent["worldview"]
            if source_wv == "fictional" and skip_fictional_sources:
                continue
            matched_targets: dict[str, tuple[dict[str, Any], bool]] = {}
            for s_norm in src_ent["norms"]:
                for t_info in norm_to_targets.get(s_norm, []):
                    exact_name = s_norm == normalize_name(t_info["name"])
                    prev = matched_targets.get(t_info["id"])
                    matched_targets[t_info["id"]] = (t_info, exact_name or (prev[1] if prev else False))

            for t_id, (t_info, exact_name) in matched_targets.items():
                other_entity_signals = len(doc_matched_target_ids - {t_id})
                other_context_signals = len(doc_matching_context_terms - set(src_ent["norms"]))
                cooccurrence_signals = other_entity_signals + other_context_signals + bonus_signal
                if cooccurrence_signals < 1:
                    continue

                entity_target_wv = t_info["worldview"]
                if source_wv == "real" and entity_target_wv == "fictional":
                    proposed_kind = BridgeKind.ABOUT_WORK if _is_work_like_type(t_info["type"]) else BridgeKind.DISCUSSES_FICTIONAL
                elif source_wv == "real" and entity_target_wv == "real":
                    proposed_kind = BridgeKind.SAME_SUBJECT_CROSS_LAYER
                elif source_wv == "fictional" and entity_target_wv == "real":
                    proposed_kind = BridgeKind.BASED_ON_REAL
                elif source_wv == "fictional" and entity_target_wv == "fictional":
                    proposed_kind = BridgeKind.CANON_VARIANT_OF
                else:
                    continue

                try:
                    check_bridge_worldview(source_wv, entity_target_wv, proposed_kind)
                except BridgeWorldviewError:
                    continue

                if not is_bridge_class_compatible(src_ent["type"], t_info["type"], proposed_kind):
                    continue

                score = min(1.0, 0.5 + (0.25 if exact_name else 0.1) + 0.08 * min(3, cooccurrence_signals))
                sug = layer_bridges.upsert_suggestion(
                    conn,
                    source_kb_id=int(kb_id),
                    source_entity_id=src_ent["id"],
                    source_document_id=document_id,
                    target_theme_id=target_theme_id,
                    target_kb_id=target_kb_id,
                    target_entity_id=t_id,
                    target_norm_name=t_info["norm_name"],
                    target_entity_type=t_info["type"],
                    proposed_bridge_kind=proposed_kind,
                    score=score,
                    status="pending",
                )
                created_or_updated.append(sug)

    if _table_exists(conn, "themes") and _table_exists(conn, "theme_knowledge_bases"):
        theme_rows = conn.execute("SELECT id, label, knowledge_type, top_entities FROM themes WHERE state='active' ORDER BY id ASC").fetchall()
        for trow in theme_rows:
            theme_id = int(trow["id"])
            res = layer_bridges.resolve_theme_canonical(conn, theme_id)
            if res.resolved_theme_id is None or res.theme_state != "active" or res.canonical_kb_id is None:
                continue
            target_kb_id = int(res.canonical_kb_id)
            covered_theme_kb_ids.add(target_kb_id)
            if theme_id in subscribed_theme_ids or target_kb_id == int(kb_id):
                continue
            tkb_row = conn.execute("SELECT is_public, is_personal, state FROM knowledge_bases WHERE id=?", (target_kb_id,)).fetchone()
            if tkb_row is None or int(tkb_row[0] or 0) != 1 or int(tkb_row[1] or 0) != 0 or str(tkb_row[2] or "active") != "active":
                continue
            _scan_target(
                target_theme_id=theme_id,
                target_kb_id=target_kb_id,
                target_wv=str(trow["knowledge_type"]),
                label=str(trow["label"] or ""),
                extra_terms=[str(x) for x in _loads_list(trow["top_entities"])],
                bonus_signal=1 if theme_id in matched_theme_ids else 0,
            )

    scanned_direct_kb_ids: set[int] = set()
    for tkb_id in sorted(active_direct_sub_kb_ids):
        if tkb_id == int(kb_id):
            continue
        krow = conn.execute("SELECT id, label, state, is_personal FROM knowledge_bases WHERE id=?", (tkb_id,)).fetchone()
        if krow is None or str(krow[2] or "active") != "active":
            continue
        scanned_direct_kb_ids.add(tkb_id)
        # A personal target knowledge base has no knowledge type (``None``): each target entity has its own worldview. A shared target without a valid knowledge type is not scanned.
        direct_wv = layer_bridges.layer_kb_worldview(conn, tkb_id)
        if direct_wv is None and int(krow[3] or 0) != 1:
            continue
        _scan_target(
            target_theme_id=None,
            target_kb_id=tkb_id,
            target_wv=direct_wv,
            label=str(krow[1] or ""),
            extra_terms=[],
            bonus_signal=1,
        )

    for krow in conn.execute("SELECT id, label FROM knowledge_bases WHERE COALESCE(is_public, 0)=1 AND COALESCE(is_personal, 0)=0 AND COALESCE(state, 'active')='active' ORDER BY id ASC").fetchall():
        tkb_id = int(krow[0])
        if tkb_id == int(kb_id) or tkb_id in covered_theme_kb_ids or tkb_id in all_direct_sub_kb_ids or tkb_id in scanned_direct_kb_ids:
            continue
        public_wv = layer_bridges.layer_kb_worldview(conn, tkb_id)
        if public_wv is None:
            continue
        _scan_target(
            target_theme_id=None,
            target_kb_id=tkb_id,
            target_wv=public_wv,
            label=str(krow[1] or ""),
            extra_terms=[],
            bonus_signal=0,
        )

    return created_or_updated


generate_post_ingest_suggestions = detect_bridge_suggestions
