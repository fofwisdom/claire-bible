"""엔티티 해소 (entity resolution) — 핵심 가치 "기존 그래프와의 연결".

M3 설계(advisor 반영):
  1) 정규화 이름 exact match → 머지 (임베딩 호출 없음) 2) 별칭(aliases) 일치 → 머지 (임베딩 호출 없음) 3) miss 일 때만 embed_fn() 1회 호출 → 후보 수집(vector + FTS)
       - cosine ≥ AUTO_MERGE: 확신 → 자동 머지
       - CANDIDATE_FLOOR ≤ cosine < AUTO_MERGE 또는 FTS 후보: borderline
         → judge_fn 으로 LLM 동일성 판정(게이팅: 후보 상한 MAX_JUDGE) 4) 없으면 신규 + 임베딩 저장

코사인 임계 자체가 지렛대가 아니다(같은 분야 다른 제품이 0.8+ 로 붙음). 판정의 최종 권한은 LLM judge 에 둔다. judge_fn 이 없으면 AUTO_MERGE 만 적용.
"""

from __future__ import annotations

import concurrent.futures
import inspect
import logging
import re
import sqlite3
import time
from collections.abc import Callable, Sequence
from typing import Any

from ..collaboration import worldview as worldview_mod
from ..collaboration.worldview import AUTHORITY_IDS_MAX, WORLDVIEWS, Worldview, authority_ids
from ..ontology import tbox
from ..ontology.base import Entity, canonical_punct_norm, norm_lookup_variants, normalize_name
from ..store import alias_correction as alias_store
from ..store import db as dbm
from ..store.vectors import (
    DEFAULT_EMBED_DIM,
    EmbeddingModelMismatch,
    EmbedPin,
    VectorStore,
    is_kb_active_space_eos,
    looks_like_hash_fallback,
    parse_space_id,
    read_embed_pin,
    read_embedding_space,
    read_kb_embedding_spaces,
    resolve_embed_identity,
)
from .decision import ResolutionDecision
from .decisions_shadow import DecisionsShadow
from .jev import JevShadow, entity_snapshot, snapshot_of

# 확신 임계: 이 이상이면 judge 없이 자동 머지.
AUTO_MERGE = 0.93
# 후보 하한: 이 이상이면 judge 에게 보낼 borderline 후보.
CANDIDATE_FLOOR = 0.72
# judge 호출 상한(엔티티당) — 비용/지연 통제.
MAX_JUDGE = 3
# 약어 동의어 수렴 최소 길이. 2글자(AI/ML 등)는 충돌 위험이 커 결정론적 매칭에서 제외.
ACRONYM_MIN = 3


def _acronym_of(name: str) -> str:
    """멀티워드 이름의 이니셜 약어. 'Model Context Protocol' -> 'MCP'. 단어<2면 ''."""
    words = [w for w in re.split(r"[\s\-]+", name.strip()) if w]
    if len(words) < 2:
        return ""
    return "".join(w[0] for w in words).upper()


def _is_acronym_token(name: str) -> bool:
    """이름 자체가 약어 토큰인가('MCP' 처럼 길이>=3 의 전부 대문자 알파벳)."""
    s = name.strip()
    return len(s) >= ACRONYM_MIN and s.isalpha() and s.isupper()

# The embedding function of one entity. It can return None (no vector); the resolver then searches by FTS only.
EmbedFn = Callable[[], list[float] | None]

log = logging.getLogger(__name__)


def _extract_embed_provider(embed_fn: EmbedFn | None, provider: Any = None) -> Any:
    if provider is not None:
        return provider
    prov = getattr(embed_fn, "provider", None) if embed_fn is not None else None
    if prov is None and embed_fn is not None:
        try:
            prov = inspect.getclosurevars(embed_fn).nonlocals.get("provider")
        except (TypeError, ValueError):
            prov = None
    return prov


def _call_provider_embed(provider: Any, text: str, *, title: str | None = None, model: str | None = None, dim: int | None = None) -> list[float] | None:
    if provider is None or not hasattr(provider, "embed"):
        return None
    fn = provider.embed
    kwargs: dict[str, Any] = {}
    try:
        params = inspect.signature(fn).parameters
        has_varkw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
    except (TypeError, ValueError):
        params = {}
        has_varkw = False
    if "task_type" in params or has_varkw:
        kwargs["task_type"] = "RETRIEVAL_DOCUMENT"
    if title and ("title" in params or has_varkw):
        kwargs["title"] = title
    if model and ("model" in params or has_varkw):
        kwargs["model"] = model
    if dim and ("output_dimensionality" in params or has_varkw):
        kwargs["output_dimensionality"] = dim
    return fn(text, **kwargs)


def sync_entity_space_embeddings(
    conn: sqlite3.Connection,
    vstore: VectorStore,
    provider: Any,
    ent: Entity,
    *,
    kb_id: int = 0,
    primary_vec: list[float] | None = None,
    primary_pin: EmbedPin | None = None,
    target_vec: list[float] | None = None,
    write_active: bool = True,
    fail_on_target_error: bool = False,
) -> None:
    """Apply AED7 live dual-embed across active_space_id (unless eos_retired) and shadow target_space_id."""
    active_sid, target_sid = read_kb_embedding_spaces(conn, kb_id)
    active_eos = is_kb_active_space_eos(conn, kb_id)
    pin = read_embed_pin(conn, kb_id)
    has_target = bool(target_sid and target_sid != active_sid)
    if not write_active and not has_target:
        return

    from .frame import format_entity_frame

    frame_text: str | None = None

    if write_active and not active_eos:
        act_model = (pin.model if pin is not None else "") or (primary_pin.model if primary_pin is not None else "")
        act_prov = (pin.provider if pin is not None else "") or (primary_pin.provider if primary_pin is not None else "")
        vec_to_put: list[float] | None = None
        if primary_vec is not None and act_model and (primary_pin is None or not primary_pin.model or primary_pin.model == act_model):
            vec_to_put = primary_vec
        elif act_model and provider is not None:
            frame_text = format_entity_frame(ent)
            vec_to_put = _call_provider_embed(provider, frame_text, title=ent.name, model=act_model)
        if vec_to_put and act_model:
            try:
                vstore.put(ent.id, vec_to_put, model=act_model, kb_id=kb_id, embed_provider=act_prov or None, space_id=active_sid or None)
            except EmbeddingModelMismatch as exc:
                log.warning("entity %s active space embed skipped: %s", ent.id, exc)

    if has_target and (target_vec is not None or provider is not None):
        info = read_embedding_space(conn, target_sid)
        if info is not None:
            t_prov, t_model, t_dim = info.provider, info.model, info.dim
        else:
            try:
                t_prov, t_model, t_dim, _ = parse_space_id(target_sid)
            except ValueError:
                return
        try:
            eff_target_vec = target_vec
            if eff_target_vec is None:
                if frame_text is None:
                    frame_text = format_entity_frame(ent)
                eff_target_vec = _call_provider_embed(provider, frame_text, title=ent.name, model=t_model, dim=t_dim or DEFAULT_EMBED_DIM)
            if eff_target_vec:
                vstore.put(ent.id, eff_target_vec, model=t_model, kb_id=kb_id, embed_provider=t_prov, space_id=target_sid)
            elif fail_on_target_error:
                raise RuntimeError(f"target space dual-embed returned no vector for entity {ent.id}")
        except Exception as exc:  # noqa: BLE001
            if fail_on_target_error:
                raise
            log.warning("entity %s shadow target dual-embed (%s) skipped: %s", ent.id, target_sid, exc)


def _embed_identity(
    embed_fn: EmbedFn | None, embed_model: str | None, embed_provider: str | None
) -> tuple[EmbedPin, bool]:
    """``embed_fn``이 만드는 벡터의 (프로바이더, 모델)과, 그것이 실제 프로바이더에서 확인됐는지.

    명시 인자 → ``embed_fn.provider`` → 클로저의 ``provider``(ingest 파이프라인의 ``_embed``) 순. 셋 다 없으면 설정의 ``gemini_embed_model``로 추정하고 확인되지 않음(False)으로 둔다.
    """
    if embed_model:
        return EmbedPin((embed_provider or "").strip(), embed_model), True
    provider = getattr(embed_fn, "provider", None) if embed_fn is not None else None
    if provider is None and embed_fn is not None:
        try:
            provider = inspect.getclosurevars(embed_fn).nonlocals.get("provider")
        except (TypeError, ValueError):
            provider = None
    ident = resolve_embed_identity(provider)
    if embed_provider:
        ident = EmbedPin(embed_provider.strip(), ident.model)
    return ident, provider is not None
# Call (new_name, new_type, new_observations, candidate[, new_aliases]) to check if the entities are the same. True: SAME; False: DIFFERENT; None: the judge has no answer (the agent client did not answer the request, EXTRACTION_PATH_PARITY_DESIGN.md Section 9.3 item 3). The resolver does with None what it does with DIFFERENT, and records the outcome `agent_unanswered`.
JudgeFn = Callable[..., bool | None]

# The trace outcome of a borderline candidate whose judge gave no answer.
AGENT_UNANSWERED = "agent_unanswered"


class ResolutionResult(tuple):
    """(Entity, created) 튜플과 100% 하위 호환되며, 4-티어 대역별 후보 정보 및 의사결정 레코드를 함께 제공."""

    entity: Entity
    created: bool
    relational_candidates: list[tuple[str, float]]
    multihop_candidates: list[tuple[str, float]]
    decision: ResolutionDecision | None
    candidate_snapshots: dict[str, dict[str, Any]]

    def __new__(
        cls,
        entity: Entity,
        created: bool,
        relational_candidates: list[tuple[str, float]] | None = None,
        multihop_candidates: list[tuple[str, float]] | None = None,
        decision: ResolutionDecision | None = None,
        candidate_snapshots: dict[str, dict[str, Any]] | None = None,
    ):
        instance = super().__new__(cls, (entity, created))
        instance.entity = entity
        instance.created = created
        instance.relational_candidates = relational_candidates or []
        instance.multihop_candidates = multihop_candidates or []
        instance.decision = decision
        instance.candidate_snapshots = candidate_snapshots or {}
        return instance


def _get_tier_thresholds() -> tuple[float, float, float, float, bool]:
    try:
        from ..core.config import get_settings

        s = get_settings()
        return (
            getattr(s, "sim_tier_auto_merge", AUTO_MERGE),
            getattr(s, "sim_tier_borderline", CANDIDATE_FLOOR),
            getattr(s, "sim_tier_relational", 0.70),
            getattr(s, "sim_tier_multihop", 0.55),
            getattr(s, "vector_adaptive_centering", False),
        )
    except Exception:
        return (AUTO_MERGE, CANDIDATE_FLOOR, 0.70, 0.55, False)


_VERSION_RE = re.compile(r"\b\d+(?:\.\d+)*\b")

GENERIC_ENTITY_TYPES: set[str] = {name for name in tbox.generic_class_names() if not tbox.is_abstract_class(name)}


def is_type_compatible(type1: str, type2: str, provisional: bool = False) -> bool:
    """TBox 기반 온톨로지 타입 호환성 판정."""
    return tbox.are_classes_compatible(type1, type2, provisional=provisional)


def _refined_entity_type(cand_type: str, new_type: str | None) -> str | None:
    if not new_type:
        return None
    eff_new = tbox.canonical_class_name(new_type)
    if eff_new is None:
        return None
    eff_cand = tbox.canonical_class_name(cand_type) or cand_type.strip()
    if eff_new == eff_cand:
        return None
    if tbox.is_disjoint_class(eff_cand, eff_new):
        return None
    if tbox.is_abstract_class(eff_new):
        return None
    if (tbox.is_generic_class(eff_cand) or tbox.is_abstract_class(eff_cand)) and not tbox.is_generic_class(eff_new):
        return eff_new
    if tbox.is_subclass_of(eff_new, eff_cand) and not tbox.is_generic_class(eff_new):
        return eff_new
    if eff_cand == "Tool" and eff_new in ("CreativeWork", "PhysicalObject"):
        return eff_new
    return None


def _entity_relations_valid_for_type(conn: sqlite3.Connection, kb_id: int, entity_id: str, candidate_type: str) -> bool:
    """Return True when every active non-provisional relation of ``entity_id`` validates under ``candidate_type``."""
    cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(relations)").fetchall()}
    if not cols:
        return True
    sup_filter = " AND superseded_at IS NULL" if "superseded_at" in cols else ""
    rows = conn.execute(
        f"SELECT type, source_id, target_id FROM relations WHERE kb_id = ? AND (source_id = ? OR target_id = ?) AND COALESCE(provisional, 0) = 0{sup_filter}",
        (int(kb_id), entity_id, entity_id),
    ).fetchall()
    if not rows:
        return True
    other_ids = list({str(r[1]) if str(r[2]) == entity_id else str(r[2]) for r in rows})
    other_types: dict[str, str] = {}
    for start in range(0, len(other_ids), 500):
        chunk = other_ids[start : start + 500]
        placeholders = ",".join("?" for _ in chunk)
        for er in conn.execute(
            f"SELECT id, type FROM entities WHERE kb_id = ? AND id IN ({placeholders})",
            (int(kb_id), *chunk),
        ).fetchall():
            other_types[str(er[0])] = str(er[1])
    for r in rows:
        rel_type = str(r[0])
        src_id = str(r[1])
        tgt_id = str(r[2])
        if src_id == entity_id and tgt_id == entity_id:
            src_type = candidate_type
            tgt_type = candidate_type
        elif src_id == entity_id:
            src_type = candidate_type
            tgt_type = other_types.get(tgt_id, "")
        else:
            src_type = other_types.get(src_id, "")
            tgt_type = candidate_type
        if not src_type or not tgt_type:
            continue
        if not tbox.validate_relation(rel_type, src_type, tgt_type).ok:
            return False
    return True


def passes_hard_invariants(
    new_name: str,
    new_type: str,
    cand_name: str,
    cand_type: str,
    provisional: bool = False,
    *,
    cand_aliases: Sequence[str] = (),
) -> bool:
    """Gate 2: 온톨로지 불변식 및 절대 차단 검증. 위반 시 False 반환."""
    n1_norm = normalize_name(new_name)
    n2_norm = normalize_name(cand_name)
    n1_canon = canonical_punct_norm(new_name)
    n2_canon = canonical_punct_norm(cand_name)

    # 0) TBox 배반 클래스(disjoint_with)는 정규화 이름이 일치하거나 provisional=True 여도 절대 자동 병합하지 않는다.
    if tbox.is_disjoint_class(new_type, cand_type):
        return False

    # 1) 버전/릴리즈 토큰 충돌 검사 (예: vSphere 8.0 vs vSphere 7.0)
    v1 = _VERSION_RE.findall(new_name)
    v2 = _VERSION_RE.findall(cand_name)
    if v1 and v2 and v1 != v2:
        return False

    # 2) 2글자 모호 약어(AI, ML, OS 등) 자동 병합 배제 (단, 완전 동일 이름 제외)
    n1_strip = new_name.strip()
    n2_strip = cand_name.strip()
    n1_short_acr = len(n1_strip) <= 2 and n1_strip.isalpha() and n1_strip.isupper()
    n2_short_acr = len(n2_strip) <= 2 and n2_strip.isalpha() and n2_strip.isupper()
    if n1_short_acr or n2_short_acr:
        if n1_norm != n2_norm:
            return False

    # 3) If the normalized name or a candidate alias matches after colon-spacing normalization, allow non-disjoint type differences.
    if n1_canon == n2_canon:
        return True
    for alias in cand_aliases:
        if not alias:
            continue
        alias_strip = alias.strip()
        if canonical_punct_norm(alias) != n1_canon:
            continue
        alias_short_acr = len(alias_strip) <= 2 and alias_strip.isalpha() and alias_strip.isupper()
        if (n1_short_acr or alias_short_acr) and n1_norm != normalize_name(alias):
            continue
        va = _VERSION_RE.findall(alias)
        if v1 and va and v1 != va:
            continue
        return True

    # 4) 서로 다른 이름 후보군(Gate 3/4 등)에 대한 구체 타입 불일치 차단
    if not is_type_compatible(new_type, cand_type, provisional=provisional):
        return False

    return True


def _trace_entry(
    owner_id: str,
    score: float,
    from_vector: bool,
    outcome: str,
    cand: Entity | None = None,
    judge_ms: float | None = None,
    *,
    reference: bool = False,
) -> dict[str, Any]:
    """검토 증거용 후보 1건 추적 레코드. FTS 단독 후보는 코사인 점수가 없으므로 score=None.

    ``reference``: the candidate is only in the list because the extraction names it by ``entity_id`` (the vector search and the FTS search did not find it); the origin is ``reference``.
    """
    entry: dict[str, Any] = {
        "id": owner_id,
        "origin": "vector" if from_vector else ("reference" if reference else "fts"),
        "score": round(score, 6) if from_vector else None,
        "outcome": outcome,
    }
    if cand is not None:
        entry.update(name=cand.name, type=cand.type, cand_obs_count=len(cand.observations))
    if judge_ms is not None:
        entry["judge_ms"] = judge_ms
    return entry


def collision_other(conn: sqlite3.Connection, kb_id: int, norm_alias: str, entity_id: str | None) -> str | None:
    """Admission check (ALIAS_CORRECTION_DESIGN.md Section 15 rule 1): the ID of another entity of the knowledge base whose ``norm_name`` is ``norm_alias``, or None.

    An alias equal to the name of the entity itself is never a collision. ``entity_id`` None: the entity is not stored yet (the create step).
    """
    if not norm_alias:
        return None
    if entity_id is None:
        row = conn.execute("SELECT id FROM entities WHERE kb_id=? AND norm_name=? ORDER BY id LIMIT 1", (kb_id, norm_alias)).fetchone()
    else:
        own = conn.execute("SELECT norm_name FROM entities WHERE id=?", (entity_id,)).fetchone()
        if own is not None and own[0] == norm_alias:
            return None
        row = conn.execute("SELECT id FROM entities WHERE kb_id=? AND norm_name=? AND id<>? ORDER BY id LIMIT 1", (kb_id, norm_alias, entity_id)).fetchone()
    return str(row[0]) if row is not None else None


def _matches_through_alias(conn: sqlite3.Connection, kb_id: int, text: str, cand: Entity, *, check_collision: bool) -> bool:
    """True when Gate 1 must not match ``cand`` by ``text``: ``text`` is not the name of ``cand`` and is an excluded alias of ``cand`` (Section 9.3), or, with ``check_collision``, the name of another entity (Section 15 rule 3)."""
    if canonical_punct_norm(text) == canonical_punct_norm(cand.name):
        return False
    variants = norm_lookup_variants(text)
    excluded = alias_store.excluded_norms(conn, kb_id, cand.id)
    if any(v in excluded for v in variants):
        return True
    return check_collision and any(collision_other(conn, kb_id, v, cand.id) is not None for v in variants)


def _checked_entity_worldview(worldview: str | None) -> Worldview | None:
    if worldview is None:
        return None
    if worldview not in WORLDVIEWS:
        raise ValueError(f"invalid worldview: {worldview!r}")
    return worldview


def worldview_conflict(kb_type: Worldview | None, new_worldview: Worldview | None, cand: Entity) -> bool:
    """True when ``cand`` is not a candidate of the new entity (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md I1): the two effective worldviews (U9) are judged and different. A not-judged entity can merge with a judged entity."""
    cand_worldview = worldview_mod.effective_unit_worldview(kb_type, cand.worldview)
    return new_worldview is not None and cand_worldview is not None and cand_worldview != new_worldview


def _normalize_authority_list(values: Any) -> list[str]:
    if not isinstance(values, list):
        return []
    valid: list[str] = []
    for item in values:
        if isinstance(item, str):
            checked = authority_ids([item])
            if checked:
                valid.append(checked[0])
    return sorted(set(valid))[:AUTHORITY_IDS_MAX]


def _sanitize_entity_props(existing_props: dict[str, Any] | None, incoming_props: dict[str, Any] | None, *, worldview: Worldview | None) -> tuple[dict[str, Any], bool]:
    """Merge the props of an entity. ``worldview`` is the effective worldview of the entity after the merge (U9). Only a `real` entity has ``same_as`` (I2): a `fictional` entity and a not-judged entity drop it. ``based_on`` stays for each entity."""
    merged = dict(existing_props or {})
    changed = False
    if worldview != "real" and "same_as" in merged:
        merged.pop("same_as", None)
        changed = True
    if incoming_props:
        for k, v in incoming_props.items():
            if k == "same_as":
                if worldview != "real":
                    continue
                combined_sa = _normalize_authority_list([*_normalize_authority_list(merged.get("same_as")), *_normalize_authority_list(v)])
                if combined_sa and combined_sa != merged.get("same_as"):
                    merged["same_as"] = combined_sa
                    changed = True
            elif k == "based_on":
                combined_bo = _normalize_authority_list([*_normalize_authority_list(merged.get("based_on")), *_normalize_authority_list(v)])
                if combined_bo and combined_bo != merged.get("based_on"):
                    merged["based_on"] = combined_bo
                    changed = True
            elif merged.get(k) != v:
                merged[k] = v
                changed = True
    return merged, changed


def _execute_reversible_merge(
    conn: sqlite3.Connection,
    cand: Entity,
    name: str,
    aliases: list[str],
    observations: list[str],
    document_id: str,
    *,
    new_type: str | None = None,
    stage: str,
    score: float | None = None,
    reason: str = "",
    kb_id: int = 0,
    props: dict[str, Any] | None = None,
    worldview: Worldview | None = None,
) -> tuple[Entity, ResolutionDecision]:
    """엔티티를 안전하게 병합하고 롤백 페이로드가 포함된 ResolutionDecision을 생성.

    ``worldview`` is the worldview of the new entity. The merged entity keeps its judged worldview, and a not-judged entity takes the judged worldview of the new entity (U8). A merge of a `real` entity and a `fictional` entity raises ``ValueError`` (I1): the resolver never makes such a merge, thus the error is a guard.
    """
    changed = False
    prev_type: str | None = None
    merged_worldview = worldview_mod.merged_entity_worldview(cand.worldview, worldview)
    if merged_worldview != cand.worldview:
        cand.worldview = merged_worldview
        changed = True
    eff_wv = worldview_mod.effective_unit_worldview(worldview_mod.kb_knowledge_type(conn, kb_id), cand.worldview)

    # TBox 계층/범용 타입에서 구체 비추상 하위 타입으로의 승격/정제
    refined_type = _refined_entity_type(cand.type, new_type)
    if refined_type is not None and (tbox.canonical_class_name(cand.type) or cand.type.strip()) == "Tool" and refined_type in ("CreativeWork", "PhysicalObject"):
        if not _entity_relations_valid_for_type(conn, kb_id, cand.id, refined_type):
            refined_type = None
    if refined_type is not None:
        prev_type = cand.type
        cand.type = refined_type
        changed = True

    if props is not None or (eff_wv != "real" and "same_as" in (cand.props or {})):
        merged_props, props_changed = _sanitize_entity_props(cand.props, props, worldview=eff_wv)
        if props_changed:
            cand.props = merged_props
            changed = True

    added_aliases: list[str] = []
    # Exclusions come first (Section 9.3); then the admission check (Section 15 rule 2). The extracted name is never a collision.
    excluded = alias_store.excluded_norms(conn, kb_id, cand.id)
    name_norm = normalize_name(name)
    excluded_aliases: list[str] = []
    refused_aliases: list[dict[str, str]] = []
    for a in aliases:
        if a and a != cand.name and a not in cand.aliases:
            a_norm = normalize_name(a)
            if a_norm in excluded:
                if a not in excluded_aliases:
                    excluded_aliases.append(a)
                continue
            if a_norm != name_norm:
                other = collision_other(conn, kb_id, a_norm, cand.id)
                if other is not None:
                    if all(r["alias"] != a for r in refused_aliases):
                        refused_aliases.append({"alias": a, "other_id": other})
                    continue
            cand.aliases.append(a)
            added_aliases.append(a)
            changed = True

    added_observations: list[str] = []
    for o in observations:
        if o and o not in cand.observations:
            cand.observations.append(o)
            added_observations.append(o)
            changed = True

    added_source = None
    if document_id not in cand.sources:
        cand.sources.append(document_id)
        added_source = document_id
        changed = True

    if changed:
        dbm.upsert_entity(conn, cand, kb_id=kb_id)

    rollback_payload: dict[str, Any] = {
        "target_entity_id": cand.id,
        "added_aliases": added_aliases,
        "added_observations": added_observations,
        "added_source": added_source,
        "prev_type": prev_type,
    }
    if excluded_aliases:
        rollback_payload["excluded_aliases"] = excluded_aliases
    if refused_aliases:
        rollback_payload["refused_aliases"] = refused_aliases

    decision = ResolutionDecision(
        entity=name,
        stage=stage,
        decision="MERGE",
        candidate=cand.name,
        score=score,
        reason=reason,
        target_entity_id=cand.id,
        rollback_payload=rollback_payload,
    )
    return cand, decision


def _run_judge(judge_fn: JudgeFn, name: str, etype: str, observations: list[str], cand: Entity, aliases: list[str]) -> tuple[bool | None, float]:
    """One judge call and its duration in ms. It runs on the caller thread or on a judge worker thread; it does not read the database. The answer is None when the judge has no answer."""
    started = time.perf_counter()
    try:
        is_same = judge_fn(name, etype, observations, cand, aliases)
    except TypeError:
        is_same = judge_fn(name, etype, observations, cand)
    return (None if is_same is None else bool(is_same)), round((time.perf_counter() - started) * 1000.0, 1)


def resolve_or_create(
    conn: sqlite3.Connection,
    vstore: VectorStore,
    *,
    name: str,
    etype: str,
    aliases: list[str],
    observations: list[str],
    document_id: str,
    embed_fn: EmbedFn | None = None,
    judge_fn: JudgeFn | None = None,
    provisional: bool = False,
    on_judge: Callable[[str, str], None] | None = None,
    shadow: JevShadow | None = None,
    decisions_shadow: DecisionsShadow | None = None,
    context_fn: Callable[[str, list[str]], dict[str, Any] | None] | None = None,
    judge_workers: int = MAX_JUDGE,
    kb_id: int = 0,
    embed_model: str | None = None,
    embed_provider: str | None = None,
    provider: Any = None,
    target_vec: list[float] | None = None,
    fail_on_target_error: bool = False,
    props: dict[str, Any] | None = None,
    worldview: Worldview | None = None,
    reference_entity_id: str | None = None,
) -> ResolutionResult:
    """기존 엔티티에 머지하거나 신규 생성 (5단계 Multi-Tier Safe Gating 적용). (entity, created?) 반환.

    shadow 가 주어지면 후보 루프 진입 시 같은 후보를 Jev 에 동시 질의해 결과를 판정 기록에만 남긴다 (판정 불관여).
    decisions_shadow asks Gemini Decisions about the same candidates in two requests (plain, and context with the source text windows that context_fn gives) and only records the answers (DECISIONS_SHADOW_DESIGN.md).
    ``worldview`` is the worldview of the new entity (``real``, ``fictional``, or None when it is not judged). Before any model call, a stored entity whose effective worldview (U9) is judged and differs from the effective worldview of the new entity is not a candidate (I1, trace outcome ``worldview_reject``). A new entity gets ``worldview``; a merge gives the merged entity the judged worldview (U8). ``same_as`` stays only on an entity whose effective worldview is ``real`` (I2).
    The judge calls of one decision (at most MAX_JUDGE) run at the same time on judge_workers threads. The decision and its record are those of the calls in sequence: the first SAME in candidate order merges, the candidates after it stay not_reached, and an error of a call after it is not raised.

    A judge answer None (no answer) has the flow of DIFFERENT and the trace outcome ``agent_unanswered``.

    ``reference_entity_id`` is a stored entity that the extraction names by ``entity_id`` (EXTRACTION_PATH_PARITY_DESIGN.md Section 9.3 item 4, interpretation 15). Gate 1 does not change: a name or alias match merges as for each extraction. Else the referenced entity is a candidate with its vector score when the vector search found it, else with the score 0.0 and the trace origin ``reference``; Gate 2 and Gate 3 apply to it as to each candidate, and it is the first candidate of Gate 4, thus the judge cap never drops it. The judge decides the merge; the resolver gives the reference no other effect.
    """
    new_worldview = _checked_entity_worldview(worldview)
    kb_type = worldview_mod.kb_knowledge_type(conn, kb_id)
    new_eff_wv = worldview_mod.effective_unit_worldview(kb_type, new_worldview)
    norm = normalize_name(name)
    tier_auto, tier_borderline, tier_relational, tier_multihop, adaptive_center = (
        _get_tier_thresholds()
    )
    active_sid, target_sid = read_kb_embedding_spaces(conn, kb_id)
    has_shadow_target = bool(target_sid and target_sid != active_sid)
    active_eos = is_kb_active_space_eos(conn, kb_id)
    eff_provider = _extract_embed_provider(embed_fn, provider)

    # 1) Gate 1: 새 이름이 기존 name 또는 기존 alias 와 일치 (임베딩 불필요)
    for cand in dbm.find_entities_by_name_or_alias(conn, norm, kb_id=kb_id):
        if worldview_conflict(kb_type, new_eff_wv, cand) or _matches_through_alias(conn, kb_id, name, cand, check_collision=False):
            continue
        if passes_hard_invariants(name, etype, cand.name, cand.type, provisional, cand_aliases=cand.aliases):
            cand_m, dec = _execute_reversible_merge(
                conn, cand, name, aliases + [name], observations, document_id,
                new_type=etype, stage="exact_match", score=1.0, reason="Exact normalized name match",
                kb_id=kb_id, props=props, worldview=new_worldview,
            )
            if has_shadow_target and eff_provider is not None:
                sync_entity_space_embeddings(conn, vstore, eff_provider, cand_m, kb_id=kb_id, write_active=True, fail_on_target_error=fail_on_target_error)
            return ResolutionResult(cand_m, False, decision=dec)

    # 2) Gate 1: 새 별칭이 기존 name 또는 기존 alias 와 일치 (임베딩 불필요)
    v_name = _VERSION_RE.findall(name)
    for alias in aliases:
        if not alias:
            continue
        alias_norm = normalize_name(alias)
        for cand in dbm.find_entities_by_name_or_alias(conn, alias_norm, kb_id=kb_id):
            if worldview_conflict(kb_type, new_eff_wv, cand) or _matches_through_alias(conn, kb_id, alias, cand, check_collision=True):
                continue
            v_cand = _VERSION_RE.findall(cand.name)
            if v_name and v_cand and v_name != v_cand:
                continue
            if passes_hard_invariants(alias, etype, cand.name, cand.type, provisional, cand_aliases=cand.aliases) or passes_hard_invariants(name, etype, cand.name, cand.type, provisional, cand_aliases=cand.aliases):
                cand_m, dec = _execute_reversible_merge(
                    conn, cand, name, aliases + [name], observations, document_id,
                    new_type=etype, stage="alias_match", score=1.0, reason=f"Matched registered alias '{alias}'",
                    kb_id=kb_id, props=props, worldview=new_worldview,
                )
                if has_shadow_target and eff_provider is not None:
                    sync_entity_space_embeddings(conn, vstore, eff_provider, cand_m, kb_id=kb_id, write_active=True, fail_on_target_error=fail_on_target_error)
                return ResolutionResult(cand_m, False, decision=dec)

    # 2.5) Gate 1: 약어 ↔ 풀네임 결정론적 수렴 (임베딩 불필요, quota 0)
    acr_self = _acronym_of(name)
    new_is_acr = _is_acronym_token(name)
    if (acr_self and len(acr_self) >= ACRONYM_MIN) or new_is_acr:
        target_acr = name.strip().upper()
        for cand in dbm.all_entities(conn, kb_id=kb_id):
            if cand.type != etype or worldview_conflict(kb_type, new_eff_wv, cand) or not passes_hard_invariants(name, etype, cand.name, cand.type, provisional):
                continue
            cand_names = [cand.name, *cand.aliases]
            hit = (
                (acr_self and len(acr_self) >= ACRONYM_MIN
                 and any(normalize_name(n) == normalize_name(acr_self) for n in cand_names))
                or (new_is_acr and any(_acronym_of(n) == target_acr for n in cand_names))
            )
            if hit:
                cand_m, dec = _execute_reversible_merge(
                    conn, cand, name, aliases + [name], observations, document_id,
                    new_type=etype, stage="acronym_match", score=1.0, reason="Deterministic acronym match",
                    kb_id=kb_id, props=props, worldview=new_worldview,
                )
                if has_shadow_target and eff_provider is not None:
                    sync_entity_space_embeddings(conn, vstore, eff_provider, cand_m, kb_id=kb_id, write_active=True, fail_on_target_error=fail_on_target_error)
                return ResolutionResult(cand_m, False, decision=dec)

    # 3) Gate 3: miss → 이제서야 임베딩 1회 생성 (EOS-retired active space skips embedding call per C2)
    embedding = embed_fn() if (embed_fn and not active_eos) else None
    ident, ident_known = (
        _embed_identity(embed_fn, embed_model, embed_provider)
        if embedding
        else (EmbedPin("", ""), False)
    )

    # 후보 수집: vector(점수 있음) + FTS(점수 없음, 토큰 겹침)
    scored: dict[str, float] = {}
    vector_ids: set[str] = set()
    relational_candidates: list[tuple[str, float]] = []
    multihop_candidates: list[tuple[str, float]] = []

    if embedding:
        # 테마 고정 모델과 다른 공간의 쿼리는 벡터 후보를 내지 않는다(§10.4). 모델을 확인 못 했으면 고정 행 기준으로만 본다.
        for owner_id, score in vstore.search(
            embedding, limit=16, adaptive_center=adaptive_center,
            kb_id=kb_id, query_model=ident.model if ident_known and ident.model else None,
        ):
            if score >= tier_borderline:
                scored[owner_id] = score
                vector_ids.add(owner_id)
            elif score >= tier_relational:
                relational_candidates.append((owner_id, score))
            elif score >= tier_multihop:
                multihop_candidates.append((owner_id, score))

    for eid in dbm.fts_search(conn, name, limit=8, kb_id=kb_id):
        scored.setdefault(eid, 0.0)

    # The referenced entity is a candidate also when the searches did not find it (trace origin `reference`).
    reference_only_id: str | None = None
    if reference_entity_id is not None and reference_entity_id not in scored:
        scored[reference_entity_id] = 0.0
        reference_only_id = reference_entity_id

    # 점수 높은 순. tier_auto 이상은 즉시 머지.
    ordered = sorted(scored.items(), key=lambda kv: kv[1], reverse=True)
    judged = 0
    # 검토 증거: 후보별 Gate 결과를 판정 레코드에 남긴다 (docs/implementation/GRAPH_BUNDLE_REVIEW.md §2)
    trace: list[dict[str, Any]] = []
    # 병합이 후보를 변경하기 전 상태로 미리 읽는다: Jev shadow 입력이 병합 결과를 보지 않게 하기 위함
    loaded = {owner_id: dbm.get_entity(conn, owner_id, kb_id=kb_id) for owner_id, _ in ordered}
    # I1 holds before any model call: a candidate with the other worldview goes to no judge and to no shadow.
    worldview_rejected = {oid for oid, c in loaded.items() if c is not None and worldview_conflict(kb_type, new_eff_wv, c)}
    shadow_call = None
    decisions_call = None
    candidate_snapshots: dict[str, dict[str, Any]] = {}
    if (shadow is not None or decisions_shadow is not None) and any(c is not None and oid not in worldview_rejected for oid, c in loaded.items()):
        candidate_snapshots = {oid: snapshot_of(c) for oid, c in loaded.items() if c is not None and oid not in worldview_rejected}
        new_snapshot = entity_snapshot(name, etype, aliases, observations)
        if shadow is not None:
            shadow_call = shadow.submit(new_snapshot, list(candidate_snapshots.items()))
        if decisions_shadow is not None:
            decisions_call = decisions_shadow.submit_entity(
                new_snapshot, list(candidate_snapshots.items()),
                source_document=context_fn(name, list(aliases)) if context_fn is not None else None,
            )


    def _finish(dec: ResolutionDecision, rest: list[tuple[str, float]]) -> ResolutionDecision:
        # The pre-merge state keeps name and type, so that a review record names each candidate (loaded is read before the loop)
        trace.extend(_trace_entry(oid, sc, oid in vector_ids, "not_reached", loaded.get(oid), reference=oid == reference_only_id) for oid, sc in rest)
        if trace:
            dec.candidates = trace
            dec.input_snapshot = {
                "name": name,
                "type": etype,
                "aliases": list(aliases),
                "observations": list(observations),
                "provisional": provisional,
            }
            dec.gate_params = {
                "auto": tier_auto,
                "borderline": tier_borderline,
                "relational": tier_relational,
                "max_judge": MAX_JUDGE,
                "adaptive_center": bool(adaptive_center),
                "embedding_dim": len(embedding) if embedding else 0,
                "embedding_hash_fallback": looks_like_hash_fallback(embedding),
            }
        # Collect shadow scores at finish and attach them to candidate trace entries.
        if shadow is not None and shadow_call is not None:
            dec.shadow, noul = shadow.collect(shadow_call)
            for entry in trace:
                if entry["id"] in noul:
                    entry["jev_noul"] = noul[entry["id"]]
        if decisions_shadow is not None and decisions_call is not None:
            dec.decisions_shadow, plain_answers, context_noul = decisions_shadow.collect_entity(decisions_call)
            for entry in trace:
                if entry["id"] in plain_answers:
                    entry["decisions_noul"] = plain_answers[entry["id"]]["noul"]
                if entry["id"] in context_noul:
                    entry["decisions_noul_context"] = context_noul[entry["id"]]
        return dec

    # Gate 2 (ontology invariants) and Gate 3 (tier_auto merge) for all candidates, then Gate 4 for the borderline candidates.
    borderline_ordered: list[tuple[str, float]] = []
    for idx, (owner_id, score) in enumerate(ordered):
        cand = loaded.get(owner_id)
        if cand is None:
            continue
        from_vector = owner_id in vector_ids
        is_reference_only = owner_id == reference_only_id

        # I1: a `real` entity and a `fictional` entity are never the same entity. The candidate can still be a relational candidate (for example `derived_from`, I3).
        if owner_id in worldview_rejected:
            trace.append(_trace_entry(owner_id, score, from_vector, "worldview_reject", cand, reference=is_reference_only))
            if score >= tier_relational:
                relational_candidates.append((owner_id, score))
            elif score >= tier_multihop:
                multihop_candidates.append((owner_id, score))
            continue

        # Gate 2: 온톨로지 불변식 검증 (타입, 버전 충돌 등)
        if not passes_hard_invariants(name, etype, cand.name, cand.type, provisional, cand_aliases=cand.aliases):
            trace.append(_trace_entry(owner_id, score, from_vector, "invariant_reject", cand, reference=is_reference_only))
            if score >= tier_relational:
                relational_candidates.append((owner_id, score))
            elif score >= tier_multihop:
                multihop_candidates.append((owner_id, score))
            continue

        # Gate 3: 점수 대역 판정 (초고신뢰도 자동 병합)
        if score >= tier_auto:
            trace.append(_trace_entry(owner_id, score, from_vector, "auto_merge", cand, reference=is_reference_only))
            cand_m, dec = _execute_reversible_merge(
                conn, cand, name, aliases + [name], observations, document_id,
                new_type=etype, stage="high_confidence_vector", score=score,
                reason=f"Vector similarity {score:.4f} >= auto-merge threshold {tier_auto}",
                kb_id=kb_id, props=props, worldview=new_worldview,
            )
            if has_shadow_target and eff_provider is not None:
                sync_entity_space_embeddings(conn, vstore, eff_provider, cand_m, kb_id=kb_id, write_active=True, fail_on_target_error=fail_on_target_error)
            return ResolutionResult(
                cand_m, False, relational_candidates, multihop_candidates,
                decision=_finish(dec, ordered[idx + 1:]), candidate_snapshots=candidate_snapshots,
            )

        borderline_ordered.append((owner_id, score))

    # The referenced entity is the first candidate of Gate 4 (the sort is stable: the other candidates keep their order).
    if reference_entity_id is not None:
        borderline_ordered.sort(key=lambda kv: kv[0] != reference_entity_id)

    def _announce_judge(cand_name: str) -> None:
        if on_judge is not None:
            try:
                on_judge(name, cand_name)
            except Exception:
                pass

    judge_answers: dict[str, tuple[bool | None, float]] = {}
    judge_errors: dict[str, Exception] = {}
    if judge_fn is not None and judge_workers > 1:
        judge_first = [jc for oid, _ in borderline_ordered if (jc := loaded.get(oid)) is not None][:MAX_JUDGE]
        if len(judge_first) > 1:
            with concurrent.futures.ThreadPoolExecutor(max_workers=min(len(judge_first), judge_workers), thread_name_prefix="entity-judge") as judge_pool:
                judge_futures = {}
                for jc in judge_first:
                    _announce_judge(jc.name)
                    judge_futures[jc.id] = judge_pool.submit(_run_judge, judge_fn, name, etype, observations, jc, aliases)
                for jc_id, fut in judge_futures.items():
                    try:
                        judge_answers[jc_id] = fut.result()
                    except Exception as exc:  # noqa: BLE001
                        judge_errors[jc_id] = exc

    for idx, (owner_id, score) in enumerate(borderline_ordered):
        cand = loaded.get(owner_id)
        if cand is None:
            continue
        from_vector = owner_id in vector_ids
        is_reference_only = owner_id == reference_only_id

        # Gate 4: 경계선(borderline) → System 2 LLM judge (게이팅)
        if judge_fn is not None and judged < MAX_JUDGE:
            judged += 1
            if owner_id in judge_errors:
                raise judge_errors[owner_id]
            if owner_id in judge_answers:
                is_same, judge_ms = judge_answers[owner_id]
            else:
                _announce_judge(cand.name)
                is_same, judge_ms = _run_judge(judge_fn, name, etype, observations, cand, aliases)
            trace.append(_trace_entry(
                owner_id, score, from_vector,
                AGENT_UNANSWERED if is_same is None else ("judge_same" if is_same else "judge_different"), cand, judge_ms,
                reference=is_reference_only,
            ))
            if is_same:
                # FTS 단독 후보는 코사인 점수가 없다: 0.0 대신 None 으로 남겨 점수 분포를 오염시키지 않는다
                cand_m, dec = _execute_reversible_merge(
                    conn, cand, name, aliases + [name], observations, document_id,
                    new_type=etype, stage="borderline_llm_judge",
                    score=score if from_vector else None,
                    reason=(
                        f"Judge confirmed SAME at score {score:.4f}" if from_vector
                        else ("Judge confirmed SAME (reference candidate, no vector score)" if is_reference_only else "Judge confirmed SAME (FTS candidate, no vector score)")
                    ),
                    kb_id=kb_id, props=props, worldview=new_worldview,
                )
                if has_shadow_target and eff_provider is not None:
                    sync_entity_space_embeddings(conn, vstore, eff_provider, cand_m, kb_id=kb_id, write_active=True, fail_on_target_error=fail_on_target_error)
                return ResolutionResult(
                    cand_m, False, relational_candidates, multihop_candidates,
                    decision=_finish(dec, borderline_ordered[idx + 1:]), candidate_snapshots=candidate_snapshots,
                )
            else:
                # DIFFERENT 판정된 후보 (또는 응답 없음): 버리지 않고 Tier 3 직접 관계 후보로 보존
                relational_candidates.append((owner_id, score))
        else:
            trace.append(_trace_entry(
                owner_id, score, from_vector, "no_judge" if judge_fn is None else "judge_cap", cand,
                reference=is_reference_only,
            ))
            if score >= tier_relational:
                relational_candidates.append((owner_id, score))

    # Gate 5: 미병합 시 신규 생성. The admission check (Section 15 rule 2) leaves out each alias that is the name of another entity; the extracted name is never a collision.
    create_refused: list[dict[str, str]] = []
    create_aliases: list[str] = []
    for a in sorted(set(aliases)):
        a_norm = normalize_name(a)
        other = collision_other(conn, kb_id, a_norm, None) if a and a_norm != norm else None
        if other is not None:
            create_refused.append({"alias": a, "other_id": other})
        else:
            create_aliases.append(a)
    create_props, _ = _sanitize_entity_props(None, props, worldview=new_eff_wv)
    ent = Entity(
        type=etype,
        name=name,
        aliases=create_aliases,
        props=create_props,
        observations=list(dict.fromkeys(observations)),
        sources=[document_id],
        provisional=provisional,
        worldview=new_worldview,
    )
    dbm.upsert_entity(conn, ent, kb_id=kb_id)
    if has_shadow_target and (target_vec is not None or eff_provider is not None):
        sync_entity_space_embeddings(conn, vstore, eff_provider, ent, kb_id=kb_id, primary_vec=embedding, primary_pin=ident, target_vec=target_vec, write_active=True, fail_on_target_error=fail_on_target_error)
    elif embedding and ident.model:
        try:
            vstore.put(ent.id, embedding, model=ident.model, kb_id=kb_id, embed_provider=ident.provider or None)
        except EmbeddingModelMismatch as exc:
            # 엔티티는 남기고 벡터만 버린다. FTS 로는 찾힌다. re-embed 로 복구한다.
            log.warning("entity %s stored without vector: %s", ent.id, exc)

    new_dec = _finish(ResolutionDecision(
        entity=name,
        stage="no_match",
        decision="CREATE_NEW",
        target_entity_id=ent.id,
        reason="No candidate satisfied safe gating criteria.",
        rollback_payload={"refused_aliases": create_refused} if create_refused else None,
    ), [])
    return ResolutionResult(ent, True, relational_candidates, multihop_candidates, decision=new_dec, candidate_snapshots=candidate_snapshots)


def _merge(
    conn: sqlite3.Connection,
    cand: Entity,
    aliases: list[str],
    observations: list[str],
    document_id: str,
    kb_id: int = 0,
    *,
    props: dict[str, Any] | None = None,
    worldview: Worldview | None = None,
) -> Entity:
    """하위 호환성을 위한 내부 헬퍼 (단일 엔티티 반환)."""
    cand_m, _ = _execute_reversible_merge(
        conn, cand, cand.name, aliases, observations, document_id, stage="merge", kb_id=kb_id, props=props, worldview=worldview,
    )
    return cand_m

