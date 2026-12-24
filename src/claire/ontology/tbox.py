"""Declarative TBox (Terminological Box) for Claire Bible's ontology.

Defines the 19-class `subClassOf` / `disjoint_with` lattice and the 14-relation `subPropertyOf` / domain-range / axiom specification without any LLM or database dependencies.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

TBOX_VERSION = "tbox-v2"

PROVISIONAL_TYPE_PATTERN = r"^[a-z][a-z0-9_]{1,47}$"
_PROVISIONAL_TYPE_RE = re.compile(PROVISIONAL_TYPE_PATTERN)


@dataclass(frozen=True)
class ClassDef:
    name: str
    parent: str | None
    is_abstract: bool = False
    is_generic: bool = False
    disjoint_with: frozenset[str] = frozenset()
    description: str = ""


@dataclass(frozen=True)
class RelationDef:
    name: str
    parent: str | None
    domain_types: frozenset[str] | None
    range_types: frozenset[str] | None
    inverse_of: str | None = None
    symmetric: bool = False
    materialize_symmetry: bool = True
    transitive: bool = False
    acyclic: bool = False
    exclusive_temporal: bool = False
    disjoint_with: frozenset[str] = frozenset()
    description: str = ""


@dataclass
class ValidationResult:
    ok: bool
    provisional: bool
    reason: str = ""


CLASSES: dict[str, ClassDef] = {
    "Thing": ClassDef(
        name="Thing",
        parent=None,
        is_abstract=True,
        is_generic=True,
        description="Root class of all ontology entities.",
    ),
    "Concept": ClassDef(
        name="Concept",
        parent="Thing",
        is_abstract=False,
        is_generic=True,
        description="An abstract idea, technique, pattern, or topic.",
    ),
    "Note": ClassDef(
        name="Note",
        parent="Concept",
        is_abstract=False,
        is_generic=True,
        description="A free-form note or keyword the user dropped in.",
    ),
    "Agent": ClassDef(
        name="Agent",
        parent="Thing",
        is_abstract=True,
        is_generic=False,
        disjoint_with=frozenset({"Work", "SoftwareArtifact", "Publication", "Event"}),
        description="An autonomous actor such as a person or organization.",
    ),
    "Person": ClassDef(
        name="Person",
        parent="Agent",
        is_abstract=False,
        is_generic=False,
        description="An individual person.",
    ),
    "Org": ClassDef(
        name="Org",
        parent="Agent",
        is_abstract=False,
        is_generic=False,
        description="A company, lab, team, or organization.",
    ),
    "Work": ClassDef(
        name="Work",
        parent="Thing",
        is_abstract=True,
        is_generic=False,
        disjoint_with=frozenset({"Agent"}),
        description="A created artifact, software system, model, or publication.",
    ),
    "SoftwareArtifact": ClassDef(
        name="SoftwareArtifact",
        parent="Work",
        is_abstract=True,
        is_generic=False,
        disjoint_with=frozenset({"Agent", "Event"}),
        description="A software tool, framework, model, or code repository.",
    ),
    "Tool": ClassDef(
        name="Tool",
        parent="SoftwareArtifact",
        is_abstract=False,
        is_generic=False,
        description="A usable software tool, CLI, app, or product.",
    ),
    "Framework": ClassDef(
        name="Framework",
        parent="SoftwareArtifact",
        is_abstract=False,
        is_generic=False,
        description="A library or framework developers build on.",
    ),
    "Model": ClassDef(
        name="Model",
        parent="SoftwareArtifact",
        is_abstract=False,
        is_generic=False,
        description="An ML/AI model or model family.",
    ),
    "Repo": ClassDef(
        name="Repo",
        parent="SoftwareArtifact",
        is_abstract=False,
        is_generic=False,
        description="A source code repository.",
    ),
    "Publication": ClassDef(
        name="Publication",
        parent="Work",
        is_abstract=True,
        is_generic=False,
        disjoint_with=frozenset({"Agent"}),
        description="A written work such as an academic paper or article.",
    ),
    "Paper": ClassDef(
        name="Paper",
        parent="Publication",
        is_abstract=False,
        is_generic=False,
        description="An academic paper or formal writeup.",
    ),
    "Article": ClassDef(
        name="Article",
        parent="Publication",
        is_abstract=False,
        is_generic=False,
        description="A blog post, news article, or informal writeup.",
    ),
    "Event": ClassDef(
        name="Event",
        parent="Thing",
        is_abstract=False,
        is_generic=False,
        disjoint_with=frozenset({"Agent", "SoftwareArtifact"}),
        description="A dated happening: release, announcement, benchmark result.",
    ),
    # `Place` is not disjoint with `Org` (a country or a city is a place and an organization), with `Event`, or with `Concept` (tbox-v1 stored places as `Concept`).
    "Place": ClassDef(
        name="Place",
        parent="Thing",
        is_abstract=False,
        is_generic=False,
        disjoint_with=frozenset({"Person", "SoftwareArtifact"}),
        description="A location: a country, city, region, building, natural place, or invented place.",
    ),
    # `CreativeWork` has the disjointness of `Work` only (`Agent`): a game can be a `Tool`, a book can be a publication, a performance can be an `Event`, and an artwork can be a place or a physical object.
    "CreativeWork": ClassDef(
        name="CreativeWork",
        parent="Work",
        is_abstract=False,
        is_generic=False,
        description="A work of art or entertainment: a novel, film, series, game, piece of music, or artwork.",
    ),
    # `PhysicalObject` has no disjoint class: tbox-v1 stored a device as `Tool`, and a ship, a robot character, a spacecraft of a mission, or a painting can sensibly have a second class.
    "PhysicalObject": ClassDef(
        name="PhysicalObject",
        parent="Thing",
        is_abstract=False,
        is_generic=False,
        description="A material thing: a device, vehicle, weapon, food, substance, or natural object.",
    ),
}


# Domain and range rule of tbox-v2: tbox-v1 stored a material thing as `Tool` or `Concept` and a place as `Concept`. `PhysicalObject` is in each tbox-v1 relation whose meaning holds for a material thing (all but `cites`, and not in the range of `implements` and `authored_by`), and `Place` is in `part_of`. Thus these relations of a stored entity stay valid when a merge refines the entity from `Concept` to a new class, and a new extraction can use them. No tbox-v1 domain or range became narrower.
RELATIONS: dict[str, RelationDef] = {
    "related_to": RelationDef(
        name="related_to",
        parent=None,
        domain_types=frozenset({"Thing"}),
        range_types=frozenset({"Thing"}),
        symmetric=True,
        materialize_symmetry=False,
        description="generic association (use only when nothing fits).",
    ),
    "authored_by": RelationDef(
        name="authored_by",
        parent="related_to",
        domain_types=frozenset({"Work", "Event", "PhysicalObject", "Concept"}),
        range_types=frozenset({"Agent"}),
        acyclic=True,
        disjoint_with=frozenset({"part_of"}),
        description="source was created by target (person/org).",
    ),
    "cites": RelationDef(
        name="cites",
        parent="related_to",
        domain_types=frozenset({"Work", "Concept"}),
        range_types=frozenset({"Work", "Event", "Concept"}),
        acyclic=False,
        description="source references/cites target.",
    ),
    "part_of": RelationDef(
        name="part_of",
        parent="related_to",
        domain_types=frozenset({"Work", "Org", "Event", "Concept", "Place", "PhysicalObject"}),
        range_types=frozenset({"Work", "Org", "Event", "Concept", "Place", "PhysicalObject"}),
        transitive=True,
        acyclic=True,
        disjoint_with=frozenset({"authored_by", "competes_with"}),
        description="source is a component/part of target.",
    ),
    "uses": RelationDef(
        name="uses",
        parent="related_to",
        domain_types=frozenset({"Agent", "Work", "Event", "Concept", "PhysicalObject"}),
        range_types=frozenset({"Work", "Concept", "PhysicalObject", "Org"}),
        acyclic=False,
        description="source uses/depends on target.",
    ),
    "implements": RelationDef(
        name="implements",
        parent="related_to",
        domain_types=frozenset({"SoftwareArtifact", "Concept", "PhysicalObject", "Org"}),
        range_types=frozenset({"Concept", "Publication", "SoftwareArtifact"}),
        acyclic=True,
        description="source implements/realizes target.",
    ),
    "integrates_with": RelationDef(
        name="integrates_with",
        parent="related_to",
        domain_types=frozenset({"Work", "PhysicalObject", "Concept", "Org"}),
        range_types=frozenset({"Work", "PhysicalObject", "Concept", "Org"}),
        inverse_of="integrates_with",
        symmetric=True,
        materialize_symmetry=True,
        description="source integrates/interoperates with target.",
    ),
    "alternative_to": RelationDef(
        name="alternative_to",
        parent="related_to",
        domain_types=frozenset({"Work", "Concept", "PhysicalObject"}),
        range_types=frozenset({"Work", "Concept", "PhysicalObject"}),
        inverse_of="alternative_to",
        symmetric=True,
        materialize_symmetry=True,
        description="source is an alternative/substitute to target.",
    ),
    "competes_with": RelationDef(
        name="competes_with",
        parent="related_to",
        domain_types=frozenset({"Agent", "Work", "PhysicalObject", "Concept"}),
        range_types=frozenset({"Agent", "Work", "PhysicalObject", "Concept"}),
        inverse_of="competes_with",
        symmetric=True,
        materialize_symmetry=True,
        disjoint_with=frozenset({"part_of"}),
        description="source competes with target in the same space.",
    ),
    "improves": RelationDef(
        name="improves",
        parent="derived_from",
        domain_types=frozenset({"Work", "Concept", "PhysicalObject"}),
        range_types=frozenset({"Work", "Concept", "PhysicalObject"}),
        acyclic=True,
        description="source improves upon or optimizes target.",
    ),
    "derived_from": RelationDef(
        name="derived_from",
        parent="related_to",
        domain_types=frozenset({"Work", "Concept", "Event", "Person", "Org", "Place", "PhysicalObject"}),
        range_types=frozenset({"Work", "Concept", "Event", "Person", "Org", "Place", "PhysicalObject"}),
        transitive=True,
        acyclic=True,
        description="source is derived from, based on, or built upon target.",
    ),
    # The three relations below have no axiom flag (`transitive`, `acyclic`, `symmetric`, `exclusive_temporal`). The acyclic rule and the transitive rule also read stored rows that tbox-v1 kept as provisional types with the same names, thus a flag could tag or extend stored data.
    "located_in": RelationDef(
        name="located_in",
        parent="related_to",
        domain_types=frozenset({"Place", "Org", "Event", "PhysicalObject", "Person"}),
        range_types=frozenset({"Place"}),
        description="source is located in target (a place).",
    ),
    "member_of": RelationDef(
        name="member_of",
        parent="related_to",
        domain_types=frozenset({"Person", "Org"}),
        range_types=frozenset({"Org"}),
        description="source (person/org) is a member of target (org).",
    ),
    "appears_in": RelationDef(
        name="appears_in",
        parent="related_to",
        domain_types=frozenset({"Thing"}),
        range_types=frozenset({"Work"}),
        description="source appears in target (a work).",
    ),
}


class TBoxRegistry:
    """In-memory declarative TBox registry providing class/relation taxonomy lookups, compatibility checks, and validation."""

    def __init__(
        self,
        classes: dict[str, ClassDef],
        relations: dict[str, RelationDef],
        version: str = TBOX_VERSION,
    ) -> None:
        self.version = version
        self.classes = dict(classes)
        self.relations = dict(relations)
        self._class_case_map: dict[str, str] = {name.casefold(): name for name in self.classes}
        self._relation_case_map: dict[str, str] = {name.casefold(): name for name in self.relations}
        self._validate_integrity()
        self._class_ancestors: dict[str, tuple[str, ...]] = {name: self._compute_class_ancestors(name) for name in self.classes}
        self._effective_disjoint: dict[str, frozenset[str]] = self._compute_effective_disjoint()
        self._relation_ancestors: dict[str, tuple[str, ...]] = {name: self._compute_relation_ancestors(name) for name in self.relations}
        self._relation_descendants: dict[str, frozenset[str]] = self._compute_relation_descendants()

    def _validate_integrity(self) -> None:
        for name, cdef in self.classes.items():
            if cdef.name != name:
                raise ValueError(f"ClassDef key {name!r} does not match name {cdef.name!r}")
            if cdef.parent is not None and cdef.parent not in self.classes:
                raise ValueError(f"Class {name!r} references unknown parent {cdef.parent!r}")
            for target in cdef.disjoint_with:
                if target not in self.classes:
                    raise ValueError(f"Class {name!r} references unknown disjoint class {target!r}")
            seen: set[str] = set()
            cur: str | None = name
            while cur is not None:
                if cur in seen:
                    raise ValueError(f"Cycle detected in class hierarchy at {cur!r}")
                seen.add(cur)
                cur = self.classes[cur].parent

        for name, rdef in self.relations.items():
            if rdef.name != name:
                raise ValueError(f"RelationDef key {name!r} does not match name {rdef.name!r}")
            if rdef.parent is not None and rdef.parent not in self.relations:
                raise ValueError(f"Relation {name!r} references unknown parent {rdef.parent!r}")
            if rdef.inverse_of is not None and rdef.inverse_of not in self.relations:
                raise ValueError(f"Relation {name!r} references unknown inverse_of {rdef.inverse_of!r}")
            for endpoint_set in (rdef.domain_types, rdef.range_types):
                if endpoint_set is not None:
                    for cls_name in endpoint_set:
                        if cls_name not in self.classes:
                            raise ValueError(f"Relation {name!r} references unknown class {cls_name!r}")
            for target in rdef.disjoint_with:
                if target not in self.relations:
                    raise ValueError(f"Relation {name!r} references unknown disjoint relation {target!r}")
            seen_r: set[str] = set()
            cur_r: str | None = name
            while cur_r is not None:
                if cur_r in seen_r:
                    raise ValueError(f"Cycle detected in relation hierarchy at {cur_r!r}")
                seen_r.add(cur_r)
                cur_r = self.relations[cur_r].parent

    def _compute_class_ancestors(self, cls_name: str) -> tuple[str, ...]:
        chain: list[str] = []
        seen: set[str] = set()
        cur: str | None = cls_name
        while cur is not None and cur not in seen and cur in self.classes:
            seen.add(cur)
            chain.append(cur)
            cur = self.classes[cur].parent
        return tuple(chain)

    def _compute_effective_disjoint(self) -> dict[str, frozenset[str]]:
        direct_sym: dict[str, set[str]] = {name: set() for name in self.classes}
        for name, cdef in self.classes.items():
            for other in cdef.disjoint_with:
                direct_sym[name].add(other)
                direct_sym[other].add(name)

        result: dict[str, frozenset[str]] = {}
        for name in self.classes:
            anc_a = set(self._class_ancestors[name])
            disjoint_set: set[str] = set()
            for other in self.classes:
                anc_b = set(self._class_ancestors[other])
                if any(direct_sym[a] & anc_b for a in anc_a):
                    disjoint_set.add(other)
            result[name] = frozenset(disjoint_set)
        return result

    def _compute_relation_ancestors(self, rel_name: str) -> tuple[str, ...]:
        chain: list[str] = []
        seen: set[str] = set()
        cur: str | None = rel_name
        while cur is not None and cur not in seen and cur in self.relations:
            seen.add(cur)
            chain.append(cur)
            cur = self.relations[cur].parent
        return tuple(chain)

    def _compute_relation_descendants(self) -> dict[str, frozenset[str]]:
        desc: dict[str, set[str]] = {name: {name} for name in self.relations}
        for name, anc in self._relation_ancestors.items():
            for parent_name in anc:
                desc[parent_name].add(name)
        return {name: frozenset(items) for name, items in desc.items()}

    def canonical_class_name(self, cls_name: str) -> str | None:
        return self._class_case_map.get(cls_name.strip().casefold())

    def canonical_relation_name(self, rel_name: str) -> str | None:
        return self._relation_case_map.get(rel_name.strip().casefold())

    def get_class(self, cls_name: str) -> ClassDef | None:
        canon = self.canonical_class_name(cls_name)
        return self.classes.get(canon) if canon is not None else None

    def get_relation(self, rel_name: str) -> RelationDef | None:
        canon = self.canonical_relation_name(rel_name)
        return self.relations.get(canon) if canon is not None else None

    def ancestors(self, cls_name: str) -> tuple[str, ...]:
        canon = self.canonical_class_name(cls_name)
        if canon is not None:
            return self._class_ancestors[canon]
        cleaned = cls_name.strip()
        return (cleaned,) if cleaned else ()

    def is_subclass_of(self, sub: str, sup: str) -> bool:
        canon_sub = self.canonical_class_name(sub)
        canon_sup = self.canonical_class_name(sup)
        if canon_sub is None or canon_sup is None:
            return sub.strip() == sup.strip() and bool(sub.strip())
        return canon_sup in self._class_ancestors[canon_sub]

    def subclasses(self, cls_name: str, *, include_abstract: bool = True) -> frozenset[str]:
        canon = self.canonical_class_name(cls_name)
        if canon is None:
            return frozenset()
        return frozenset(
            name
            for name, cdef in self.classes.items()
            if canon in self._class_ancestors[name] and (include_abstract or not cdef.is_abstract)
        )

    def effective_disjoint_classes(self, cls_name: str) -> frozenset[str]:
        canon = self.canonical_class_name(cls_name)
        if canon is None:
            return frozenset()
        return self._effective_disjoint[canon]

    def is_disjoint_class(self, type1: str, type2: str) -> bool:
        c1 = self.canonical_class_name(type1)
        c2 = self.canonical_class_name(type2)
        if c1 is None or c2 is None:
            return False
        return c2 in self._effective_disjoint[c1]

    def is_generic_class(self, cls_name: str) -> bool:
        cdef = self.get_class(cls_name)
        return bool(cdef is not None and cdef.is_generic)

    def is_abstract_class(self, cls_name: str) -> bool:
        cdef = self.get_class(cls_name)
        return bool(cdef is not None and cdef.is_abstract)

    def generic_class_names(self) -> frozenset[str]:
        return frozenset(name for name, cdef in self.classes.items() if cdef.is_generic)

    def are_classes_compatible(self, type1: str, type2: str, *, provisional: bool = False) -> bool:
        if self.is_disjoint_class(type1, type2):
            return False
        c1 = self.canonical_class_name(type1) or type1.strip()
        c2 = self.canonical_class_name(type2) or type2.strip()
        if c1 == c2 and bool(c1):
            return True
        if provisional:
            return True
        if self.is_subclass_of(c1, c2) or self.is_subclass_of(c2, c1):
            return True
        if self.is_generic_class(c1) or self.is_generic_class(c2):
            return True
        if frozenset({c1, c2}) in _TBOX_V2_COMPATIBLE_PAIRS:
            return True
        return False

    def relation_ancestors(self, rel_name: str) -> tuple[str, ...]:
        canon = self.canonical_relation_name(rel_name)
        if canon is not None:
            return self._relation_ancestors[canon]
        cleaned = rel_name.strip()
        return (cleaned,) if cleaned else ()

    def relation_descendants(self, rel_name: str) -> frozenset[str]:
        canon = self.canonical_relation_name(rel_name)
        if canon is None:
            return frozenset()
        return self._relation_descendants[canon]

    def acyclic_family(self, rel_name: str) -> frozenset[str]:
        rdef = self.get_relation(rel_name)
        if rdef is None or not rdef.acyclic:
            return frozenset()
        family: set[str] = {rdef.name}
        family.update(self._relation_descendants[rdef.name])
        for anc in self._relation_ancestors[rdef.name]:
            if self.relations[anc].acyclic:
                family.add(anc)
        return frozenset(family)

    def is_provisional_type_name(self, raw: str) -> bool:
        return bool(_PROVISIONAL_TYPE_RE.match(raw.strip()))

    def validate_relation(self, rel_type: str, source_type: str, target_type: str) -> ValidationResult:
        rdef = self.get_relation(rel_type)
        if rdef is None:
            return ValidationResult(ok=True, provisional=True, reason="unknown relation type")

        src_canon = self.canonical_class_name(source_type)
        tgt_canon = self.canonical_class_name(target_type)

        if rdef.domain_types is not None and src_canon is not None:
            if not any(self.is_subclass_of(src_canon, allowed) for allowed in rdef.domain_types):
                return ValidationResult(
                    ok=False,
                    provisional=False,
                    reason=f"{rdef.name}: source type {src_canon} not in domain",
                )

        if rdef.range_types is not None and tgt_canon is not None:
            if not any(self.is_subclass_of(tgt_canon, allowed) for allowed in rdef.range_types):
                return ValidationResult(
                    ok=False,
                    provisional=False,
                    reason=f"{rdef.name}: target type {tgt_canon} not in range",
                )

        return ValidationResult(ok=True, provisional=False)


_TBOX_V2_COMPATIBLE_PAIRS: frozenset[frozenset[str]] = frozenset({frozenset({"Tool", "CreativeWork"}), frozenset({"Tool", "PhysicalObject"})})

tbox = TBoxRegistry(CLASSES, RELATIONS, version=TBOX_VERSION)
TBox = TBoxRegistry


def get_tbox() -> TBoxRegistry:
    return tbox


def canonical_class_name(cls_name: str) -> str | None:
    return tbox.canonical_class_name(cls_name)


def canonical_relation_name(rel_name: str) -> str | None:
    return tbox.canonical_relation_name(rel_name)


def get_class(cls_name: str) -> ClassDef | None:
    return tbox.get_class(cls_name)


def get_relation(rel_name: str) -> RelationDef | None:
    return tbox.get_relation(rel_name)


def ancestors(cls_name: str) -> tuple[str, ...]:
    return tbox.ancestors(cls_name)


def is_subclass_of(sub: str, sup: str) -> bool:
    return tbox.is_subclass_of(sub, sup)


def subclasses(cls_name: str, *, include_abstract: bool = True) -> frozenset[str]:
    return tbox.subclasses(cls_name, include_abstract=include_abstract)


def effective_disjoint_classes(cls_name: str) -> frozenset[str]:
    return tbox.effective_disjoint_classes(cls_name)


def is_disjoint_class(type1: str, type2: str) -> bool:
    return tbox.is_disjoint_class(type1, type2)


def is_generic_class(cls_name: str) -> bool:
    return tbox.is_generic_class(cls_name)


def is_abstract_class(cls_name: str) -> bool:
    return tbox.is_abstract_class(cls_name)


def generic_class_names() -> frozenset[str]:
    return tbox.generic_class_names()


def are_classes_compatible(type1: str, type2: str, *, provisional: bool = False) -> bool:
    return tbox.are_classes_compatible(type1, type2, provisional=provisional)


def validate_relation(rel_type: str, source_type: str, target_type: str) -> ValidationResult:
    return tbox.validate_relation(rel_type, source_type, target_type)


def relation_ancestors(rel_name: str) -> tuple[str, ...]:
    return tbox.relation_ancestors(rel_name)


def relation_descendants(rel_name: str) -> frozenset[str]:
    return tbox.relation_descendants(rel_name)


def acyclic_family(rel_name: str) -> frozenset[str]:
    return tbox.acyclic_family(rel_name)


def is_provisional_type_name(raw: str) -> bool:
    return tbox.is_provisional_type_name(raw)
