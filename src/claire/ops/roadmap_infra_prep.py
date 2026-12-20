"""Sealed preparation scaffold for chaos recovery harness, cross-KB document migration, documents order index, and large-graph spatial grid.

This module defines data contracts and fail-closed service interfaces only. Every method calls ``require_unsealed`` so no database write, network request, or live behavior occurs before redesign against HEAD ``e4aa3d10`` (``claire.db`` v96).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final, NoReturn

from ..core.sealed_prep import (
    DEFAULT_NON_GOALS_WHILE_SEALED,
    SealedFeatureSpec,
    require_unsealed,
)

EXCLUDED_FRONTEND_NOTE: Final[str] = "HD8 tablet width (721-1100px) is frontend UI work and is intentionally excluded from backend-only preparation."

SEALED_SPEC: Final[SealedFeatureSpec] = SealedFeatureSpec(
    feature_id="PREP-9B-CHAOS-MIGRATION-INDEX-SPATIAL",
    item_number=9,
    title="Chaos recovery harness, cross-KB document migration, documents order index, and large-graph spatial grid preparation",
    design_docs=(
        "docs/GOALS.md",
        "docs/implementation/IMPLEMENTATION_STATUS.md",
        "docs/implementation/GRAPH_ENGINE.md",
        "docs/implementation/SCHEMA_VERSIONING.md",
        "docs/design/KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md",
    ),
    current_code_anchors=(
        "ops/dev/devnet/faults.py",
        "src/claire/collaboration/contributions.py",
        "src/claire/collaboration/worldview.py",
        "src/claire/store/permalinks.py",
        "src/claire/store/queries.py",
        "src/claire/store/graph_cache.py",
    ),
    redesign_required_reasons=(
        "Sealed preparation only: redesign against HEAD e4aa3d10 (claire.db v96) is required before unsealing.",
        "ops/dev/devnet/faults.py already provides gateway federation fault profiles (normal, gf8, gf9, gf10, gf14, gf15, gf16, gf17) under DE5. A chaos recovery harness must build on those profiles instead of duplicating fault injection.",
        "src/claire/collaboration/contributions.py and src/claire/collaboration/worldview.py (v85-v88) enforce strict real and fictional worldview projection and provenance rules. Cross-KB document migration must preserve those rules.",
        "src/claire/store/permalinks.py binds address tokens to (kb_id, target). Moving documents across knowledge bases must preserve token identity and alias continuity without breaking external links.",
        "src/claire/store/queries.py (documents_page) sorts matching rows on each request without the deferred (kb_id, fetched_at DESC, id DESC) index noted in docs/implementation/IMPLEMENTATION_STATUS.md. Adding the index requires schema planning with multi-user workload data.",
        "HEAD e4aa3d10 (claire.db v96, including volatile ingest cockpit telemetry and two-stage meta-graph entry with organic cluster contours) builds on the declarative 5-lens SceneSpec engine and 3-tier src/claire/store/graph_cache.py cache (gt-v2, zstd disk cache). Any spatial grid index must align with that cache and payload format.",
        EXCLUDED_FRONTEND_NOTE,
    ),
    non_goals_while_sealed=(
        *DEFAULT_NON_GOALS_WHILE_SEALED,
        EXCLUDED_FRONTEND_NOTE,
    ),
)


@dataclass(frozen=True, slots=True)
class ChaosFaultScenario:
    """One fault injection and recovery verification scenario."""

    scenario_id: str
    fault_profile: str
    target_service: str
    duration_seconds: float
    expected_recovery_seconds: float
    assert_zero_data_loss: bool = True


@dataclass(frozen=True, slots=True)
class ChaosRecoveryReport:
    """Measured outcome of one chaos recovery scenario."""

    scenario_id: str
    fault_profile: str
    recovered: bool
    recovery_seconds: float
    failed_checks: tuple[str, ...]
    data_loss_detected: bool


@dataclass(frozen=True, slots=True)
class CrossKbMigrationPlan:
    """Dry-run plan for moving or copying a document across knowledge bases."""

    source_kb_id: int
    target_kb_id: int
    document_id: str
    source_knowledge_type: str | None
    target_knowledge_type: str | None
    dropped_statement_count: int
    preserve_permalink: bool
    permalink_token: str | None
    provenance_mode: str = "human_curated"


@dataclass(frozen=True, slots=True)
class DocumentsOrderIndexProposal:
    """Schema index proposal for ordered pagination of the documents table."""

    index_name: str
    table_name: str
    key_columns: tuple[str, ...]
    where_clause: str | None
    target_schema_version: int
    estimated_write_overhead_pct: float
    covering_query_anchors: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class SpatialGridCell:
    """One 2D grid cell bucket that indexes graph node positions."""

    cell_x: int
    cell_y: int
    cell_size: float
    node_ids: tuple[str, ...]
    algo_version: str = "gt-v2"


class ChaosRecoveryHarness:
    """Sealed service contract for injecting faults and verifying automatic recovery."""

    def inject_and_verify(
        self,
        *,
        scenario: ChaosFaultScenario,
        dry_run: bool = True,
    ) -> NoReturn:
        """Inject one devnet-compatible fault profile and verify recovery invariants."""
        require_unsealed(SEALED_SPEC, "ChaosRecoveryHarness.inject_and_verify")


class CrossKbDocumentMigrator:
    """Sealed service contract for worldview-safe and permalink-safe cross-KB document migration."""

    def plan_migration(
        self,
        *,
        source_kb_id: int,
        target_kb_id: int,
        document_id: str,
        preserve_permalink: bool = True,
    ) -> NoReturn:
        """Build a dry-run migration plan that checks worldview projection and permalink binding."""
        require_unsealed(SEALED_SPEC, "CrossKbDocumentMigrator.plan_migration")

    def execute_migration(
        self,
        *,
        plan: CrossKbMigrationPlan,
        dry_run: bool = True,
    ) -> NoReturn:
        """Execute a validated cross-KB document migration plan."""
        require_unsealed(SEALED_SPEC, "CrossKbDocumentMigrator.execute_migration")


class DocumentsIndexMigrationPrep:
    """Sealed service contract for validating the deferred documents ordering index proposal."""

    def validate_index_plan(
        self,
        *,
        proposal: DocumentsOrderIndexProposal,
    ) -> NoReturn:
        """Validate index column order, query coverage, and schema migration impact."""
        require_unsealed(SEALED_SPEC, "DocumentsIndexMigrationPrep.validate_index_plan")


class GraphSpatialGridPrep:
    """Sealed service contract for spatial grid indexing aligned with gt-v2 graph intelligence."""

    def build_spatial_grid(
        self,
        *,
        kb_id: int,
        positions: dict[str, tuple[float, float]],
        cell_size: float = 256.0,
        algo_version: str = "gt-v2",
    ) -> NoReturn:
        """Partition graph node coordinates into deterministic spatial grid cells."""
        require_unsealed(SEALED_SPEC, "GraphSpatialGridPrep.build_spatial_grid")

    def query_viewport_cells(
        self,
        *,
        cells: Sequence[SpatialGridCell],
        min_x: float,
        min_y: float,
        max_x: float,
        max_y: float,
    ) -> NoReturn:
        """Return node identifiers from cells that intersect the given viewport rectangle."""
        require_unsealed(SEALED_SPEC, "GraphSpatialGridPrep.query_viewport_cells")


__all__ = [
    "ChaosFaultScenario",
    "ChaosRecoveryHarness",
    "ChaosRecoveryReport",
    "CrossKbDocumentMigrator",
    "CrossKbMigrationPlan",
    "DocumentsIndexMigrationPrep",
    "DocumentsOrderIndexProposal",
    "EXCLUDED_FRONTEND_NOTE",
    "GraphSpatialGridPrep",
    "SEALED_SPEC",
    "SpatialGridCell",
]
