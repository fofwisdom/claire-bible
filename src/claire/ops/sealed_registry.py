"""Read-only registry of all sealed preparation scaffolds.

This module only collects the ``SEALED_SPEC`` object of each sealed preparation module so that tests and audits can inspect them in one place. It is not an active implementation. No live runtime code can import it, and it registers no route, hook, task, or migration.
"""

from __future__ import annotations

from typing import Final

from ..api.mcp_prep import SEALED_SPEC as _MCP_SPEC
from ..core.account_ingest_limit_prep import SEALED_SPEC as _ACCOUNT_LIMIT_SPEC
from ..core.sealed_prep import SealedFeatureSpec
from ..extract.renditions_and_routing_prep import SEALED_SPEC as _RENDITIONS_SPEC
from ..federation.client_prep import SEALED_SPEC as _FEDERATION_CLIENT_SPEC
from ..federation.fedify_phase3_prep import SEALED_SPEC as _FEDIFY_PHASE3_SPEC
from ..store.embedding_evolution_prep import SEALED_SPEC as _EMBEDDING_SPEC
from ..store.permalinks_prep import SEALED_SPEC as _PERMALINKS_SPEC
from .roadmap_infra_prep import SEALED_SPEC as _ROADMAP_INFRA_SPEC

EXPECTED_PREPARED_ITEMS: Final[frozenset[int]] = frozenset({1, 2, 3, 4, 5, 8, 9})

SEALED_PREPARATION_SPECS: Final[tuple[SealedFeatureSpec, ...]] = (
    _PERMALINKS_SPEC,
    _MCP_SPEC,
    _ACCOUNT_LIMIT_SPEC,
    _FEDERATION_CLIENT_SPEC,
    _FEDIFY_PHASE3_SPEC,
    _EMBEDDING_SPEC,
    _RENDITIONS_SPEC,
    _ROADMAP_INFRA_SPEC,
)

SEALED_PREPARATION_BY_ID: Final[dict[str, SealedFeatureSpec]] = {spec.feature_id: spec for spec in SEALED_PREPARATION_SPECS}


def list_sealed_preparations(item_number: int | None = None) -> tuple[SealedFeatureSpec, ...]:
    """Return all sealed specs, or only the specs of one item number. This function reads module constants only."""
    if item_number is None:
        return SEALED_PREPARATION_SPECS
    return tuple(spec for spec in SEALED_PREPARATION_SPECS if spec.item_number == item_number)


__all__ = [
    "EXPECTED_PREPARED_ITEMS",
    "SEALED_PREPARATION_BY_ID",
    "SEALED_PREPARATION_SPECS",
    "list_sealed_preparations",
]
