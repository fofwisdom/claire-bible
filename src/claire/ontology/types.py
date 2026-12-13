"""시드 온톨로지 타입.

advisor 조언에 따라 per-type 클래스를 만들지 않고, 검증되는 문자열 enum + 레지스트리로 관리한다(closed enum + escape hatch). LLM 이 enum 밖 타입을 제안하면 provisional 로 보관한다.

새 타입을 "코드로 승격"하려면 아래 리스트에 한 줄 추가하면 된다 = 사용자가 말한 "관계를 코드 인터페이스로 관리".
"""

from __future__ import annotations

from enum import Enum

from .tbox import RELATIONS as _TBOX_RELATIONS
from .tbox import is_subclass_of as _tbox_is_subclass_of


class EntityType(str, Enum):
    TOOL = "Tool"
    FRAMEWORK = "Framework"
    MODEL = "Model"
    PAPER = "Paper"
    ARTICLE = "Article"
    REPO = "Repo"
    CONCEPT = "Concept"
    PERSON = "Person"
    ORG = "Org"
    EVENT = "Event"
    PLACE = "Place"
    CREATIVE_WORK = "CreativeWork"
    PHYSICAL_OBJECT = "PhysicalObject"
    NOTE = "Note"


class RelationType(str, Enum):
    IMPLEMENTS = "implements"
    ALTERNATIVE_TO = "alternative_to"
    COMPETES_WITH = "competes_with"
    AUTHORED_BY = "authored_by"
    CITES = "cites"
    PART_OF = "part_of"
    USES = "uses"
    INTEGRATES_WITH = "integrates_with"
    IMPROVES = "improves"
    DERIVED_FROM = "derived_from"
    LOCATED_IN = "located_in"
    MEMBER_OF = "member_of"
    APPEARS_IN = "appears_in"
    RELATED_TO = "related_to"


# 각 엔티티 타입에 대한 짧은 설명 — LLM 프롬프트에 쓰인다.
ENTITY_DESCRIPTIONS: dict[EntityType, str] = {
    EntityType.TOOL: "A usable software tool, CLI, app, or product.",
    EntityType.FRAMEWORK: "A library or framework developers build on.",
    EntityType.MODEL: "An ML/AI model or model family.",
    EntityType.PAPER: "An academic paper or formal writeup.",
    EntityType.ARTICLE: "A blog post, news article, or informal writeup.",
    EntityType.REPO: "A source code repository.",
    EntityType.CONCEPT: "An abstract idea, technique, pattern, or topic.",
    EntityType.PERSON: "An individual person.",
    EntityType.ORG: "A company, lab, team, or organization.",
    EntityType.EVENT: "A dated happening: release, announcement, benchmark result.",
    EntityType.PLACE: "A location: a country, city, region, building, natural place, or invented place.",
    EntityType.CREATIVE_WORK: "A work of art or entertainment: a novel, film, series, game, piece of music, or artwork.",
    EntityType.PHYSICAL_OBJECT: "A material thing: a device, vehicle, weapon, food, substance, or natural object.",
    EntityType.NOTE: "A free-form note or keyword the user dropped in.",
}

# 관계 타입의 domain(source 허용 타입) / range(target 허용 타입).
# None = 모든 엔티티 타입 허용. TBox 정의를 구체 EntityType 집합으로 전개한다.
def _expand_tbox_types(type_names: frozenset[str] | None) -> set[EntityType] | None:
    if type_names is None:
        return None
    expanded = {
        et
        for et in EntityType
        if any(_tbox_is_subclass_of(et.value, allowed) for allowed in type_names)
    }
    if len(expanded) == len(EntityType):
        return None
    return expanded


RELATION_DOMAIN_RANGE: dict[RelationType, tuple[set[EntityType] | None, set[EntityType] | None]] = {
    rt: (
        _expand_tbox_types(_TBOX_RELATIONS[rt.value].domain_types),
        _expand_tbox_types(_TBOX_RELATIONS[rt.value].range_types),
    )
    for rt in RelationType
}

RELATION_DESCRIPTIONS: dict[RelationType, str] = {
    RelationType.IMPLEMENTS: "source implements/realizes target.",
    RelationType.ALTERNATIVE_TO: "source is an alternative/substitute to target.",
    RelationType.COMPETES_WITH: "source competes with target in the same space.",
    RelationType.AUTHORED_BY: "source was created by target (person/org).",
    RelationType.CITES: "source references/cites target.",
    RelationType.PART_OF: "source is a component/part of target.",
    RelationType.USES: "source uses/depends on target.",
    RelationType.INTEGRATES_WITH: "source integrates/interoperates with target.",
    RelationType.IMPROVES: "source improves upon or optimizes target.",
    RelationType.DERIVED_FROM: "source is derived from, based on, or built upon target.",
    RelationType.LOCATED_IN: "source is located in target (a place).",
    RelationType.MEMBER_OF: "source (person/org) is a member of target (org).",
    RelationType.APPEARS_IN: "source appears in target (a work).",
    RelationType.RELATED_TO: "generic association (use only when nothing fits).",
}
