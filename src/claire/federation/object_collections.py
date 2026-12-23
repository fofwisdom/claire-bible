"""Collections of an own published object: structured metadata for ``replies``, ``likes``, and ``shares`` (moved to Fedify ``setOrderedCollectionDispatcher`` in FNU1) and Lane B builders for ``renditions``, ``plus-ones``, ``rendition_body``, and ``source_index``.

The builders have no database access and no network access.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

__all__ = [
    "COLLECTION_NAMES",
    "REPLIES_PAGE_SIZE",
    "plus_ones_collection",
    "rendition_body_document",
    "rendition_body_translation_document",
    "renditions_collection",
    "source_index",
]

COLLECTION_NAMES: tuple[str, ...] = ("replies", "likes", "shares", "renditions", "plus-ones")
REPLIES_PAGE_SIZE = 20
FEP22CD_CONTEXT = "https://w3id.org/fep/22cd"


def renditions_collection(iri: str, items: list[str]) -> dict[str, Any]:
    """The collection ``claire:renditions`` of a document object (DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md Section 5.5): the published rendition objects, the document object (the 대표 정리본) first, then the template order. No pages: a document has at most three renditions."""
    from .knowledge.vocabulary import WIRE_CONTEXT_V2

    return {"@context": list(WIRE_CONTEXT_V2), "id": iri, "type": "OrderedCollection", "totalItems": len(items), "orderedItems": list(items)}


def rendition_body_document(
    iri: str,
    rendition_iri: str,
    *,
    html: str,
    source: str,
    body_hash: str,
    language: str | None = None,
    translations: Sequence[dict[str, Any]] = (),
) -> dict[str, Any]:
    """The body representation of a rendition (Section 5.5): the compiled body (``content``, cleaned by the caller) and the AsciiDoc text (``source``), with optional ``inLanguage`` and FEP-22cd ``translations`` manifest."""
    from .knowledge.vocabulary import BODY_HASH, RENDITION, RENDITION_BODY, WIRE_CONTEXT_V2

    context = list(WIRE_CONTEXT_V2)
    if (translations or language) and FEP22CD_CONTEXT not in context:
        context.append(FEP22CD_CONTEXT)
    doc: dict[str, Any] = {
        "@context": context,
        "id": iri,
        "type": RENDITION_BODY,
        RENDITION: rendition_iri,
        "mediaType": "text/html",
        "content": html,
        "source": {"mediaType": "text/asciidoc", "content": source},
        BODY_HASH: body_hash,
    }
    if language:
        doc["inLanguage"] = language
    if translations:
        doc["translations"] = list(translations)
    return doc


def rendition_body_translation_document(
    iri: str,
    rendition_iri: str,
    *,
    language: str,
    body_hash: str,
    translator_iri: str,
    source_updated: str,
    html: str,
    name: str | None = None,
    summary: str | None = None,
) -> dict[str, Any]:
    """The translated body representation of a rendition (FNU6 Lane B, contract 1.41)."""
    from .knowledge.vocabulary import BODY_HASH, RENDITION, WIRE_CONTEXT_V2

    context = list(WIRE_CONTEXT_V2)
    if FEP22CD_CONTEXT not in context:
        context.append(FEP22CD_CONTEXT)
    doc: dict[str, Any] = {
        "@context": context,
        "id": iri,
        "type": "claire:RenditionBodyTranslation",
        RENDITION: rendition_iri,
        "inLanguage": language,
        BODY_HASH: body_hash,
        "sourceUpdated": source_updated,
        "translator": [translator_iri],
        "mediaType": "text/html",
        "content": html,
    }
    if name is not None:
        doc["name"] = name
    if summary is not None:
        doc["summary"] = summary
    return doc


def source_index(iri: str, items: list[str]) -> dict[str, Any]:
    """The source index of one source key (DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md Section 5.4 rule 3): the published rendition objects of this server, each document object followed by its rendition objects."""
    from .knowledge.vocabulary import WIRE_CONTEXT_V2

    return {"@context": list(WIRE_CONTEXT_V2), "id": iri, "type": "OrderedCollection", "totalItems": len(items), "orderedItems": list(items)}


def plus_ones_collection(iri: str, marks: dict[str, int]) -> dict[str, Any]:
    """The collection ``claire:plusOnes`` of a rendition object (Section 5.12 rule 7): the counts only. Who gave a +1 is not public."""
    from .knowledge.vocabulary import SCORE, SERVERS, WIRE_CONTEXT_V2

    return {"@context": list(WIRE_CONTEXT_V2), "id": iri, "type": "Collection", "totalItems": marks["total"], SERVERS: marks["servers"], SCORE: marks["score"]}
