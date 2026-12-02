"""온톨로지 레지스트리 — 타입 정의 + 관계 유효성 검증 + provisional 판정.

이 모듈이 "시드 + LLM 확장"의 게이트키퍼다:
- 알려진 타입인지 판정
- 관계의 domain/range 검증
- enum 밖 타입은 거부하지 않고 provisional 로 표시(정보 보존)
"""

from __future__ import annotations

from .tbox import (
    CLASSES,
    PROVISIONAL_TYPE_PATTERN,
    RELATIONS,
    TBOX_VERSION,
    ValidationResult,
    ancestors,
    effective_disjoint_classes,
    validate_relation as _tbox_validate_relation,
)
from .types import (
    ENTITY_DESCRIPTIONS,
    RELATION_DESCRIPTIONS,
    RELATION_DOMAIN_RANGE,
    EntityType,
    RelationType,
)

KNOWN_ENTITY_TYPES: set[str] = {t.value for t in EntityType}
KNOWN_RELATION_TYPES: set[str] = {t.value for t in RelationType}


def classify_entity_type(raw: str) -> tuple[str, bool]:
    """(정규화된 타입, provisional?) 반환. enum 매칭은 대소문자 무시."""
    for t in EntityType:
        if raw.strip().casefold() == t.value.casefold():
            return t.value, False
    return raw.strip(), True


def classify_relation_type(raw: str) -> tuple[str, bool]:
    for t in RelationType:
        if raw.strip().casefold() == t.value.casefold():
            return t.value, False
    return raw.strip(), True


def validate_relation(rel_type: str, source_type: str, target_type: str) -> ValidationResult:
    """관계의 domain/range 검증 (TBox subClassOf 확장 + provisional 허용)."""
    return _tbox_validate_relation(rel_type, source_type, target_type)


def ontology_prompt_block() -> str:
    """LLM 추출 프롬프트에 삽입할 온톨로지 명세 텍스트."""
    lines = ["ENTITY TYPES (choose the single best fit):"]
    for t in EntityType:
        lines.append(f"  - {t.value}: {ENTITY_DESCRIPTIONS[t]}")
    lines.append("")
    lines.append("RELATION TYPES (choose the single best fit):")
    for t in RelationType:
        lines.append(f"  - {t.value}: {RELATION_DESCRIPTIONS[t]}")
    lines.append("")
    lines.append(
        "If and only if NO type fits, you may propose a new snake_case type in the "
        "'proposed_type' field; do NOT fall back to related_to/Note as a dumping ground."
    )
    return "\n".join(lines)


def export_ontology_spec() -> dict[str, object]:
    """Return the active ontology types, TBox hierarchy/axioms, domain/range rules, and provisional type constraints."""
    entity_types = [{"name": t.value, "description": ENTITY_DESCRIPTIONS[t]} for t in EntityType]
    relation_types = []
    for t in RelationType:
        domains, ranges = RELATION_DOMAIN_RANGE.get(t, (frozenset(), frozenset()))
        relation_types.append(
            {
                "name": t.value,
                "description": RELATION_DESCRIPTIONS[t],
                "domains": sorted(d.value for d in (domains or ())),
                "ranges": sorted(r.value for r in (ranges or ())),
            }
        )
    classes = {
        name: {
            "parent": cdef.parent,
            "is_abstract": cdef.is_abstract,
            "is_generic": cdef.is_generic,
            "disjoint_with": sorted(effective_disjoint_classes(name)),
            "description": cdef.description,
        }
        for name, cdef in CLASSES.items()
    }
    class_hierarchy = {
        name: {
            "parent": cdef.parent,
            "ancestors": list(ancestors(name)),
            "children": sorted(k for k, v in CLASSES.items() if v.parent == name),
        }
        for name, cdef in CLASSES.items()
    }
    relation_axioms = {
        name: {
            "parent": rdef.parent,
            "domain_types": sorted(rdef.domain_types) if rdef.domain_types is not None else [],
            "range_types": sorted(rdef.range_types) if rdef.range_types is not None else [],
            "inverse_of": rdef.inverse_of,
            "symmetric": rdef.symmetric,
            "materialize_symmetry": rdef.materialize_symmetry,
            "transitive": rdef.transitive,
            "acyclic": rdef.acyclic,
            "exclusive_temporal": rdef.exclusive_temporal,
            "disjoint_with": sorted(rdef.disjoint_with),
            "description": rdef.description,
        }
        for name, rdef in RELATIONS.items()
    }
    return {
        "entity_types": entity_types,
        "relation_types": relation_types,
        "provisional_type_pattern": PROVISIONAL_TYPE_PATTERN,
        "catch_all_disallowed_as_dump": [EntityType.NOTE.value, RelationType.RELATED_TO.value],
        "prompt_block": ontology_prompt_block(),
        "tbox_version": TBOX_VERSION,
        "classes": classes,
        "class_hierarchy": class_hierarchy,
        "relation_axioms": relation_axioms,
    }
