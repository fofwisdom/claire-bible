"""Sealed preparation scaffold for embedding model change review (R0-R7) and AED11 Stage 2 multimodal vectors.

This module defines data contracts and fail-closed service interfaces only. Every method calls ``require_unsealed`` so no database write, network request, or live behavior occurs before redesign against HEAD ``e4aa3d10`` (``claire.db`` v96).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Final, NoReturn

from ..core.sealed_prep import SealedFeatureSpec, require_unsealed

BASELINE_EMBED_MODEL: Final[str] = "gemini-embedding-001"
BASELINE_EMBED_EOS_DATE: Final[str] = "2028-05-14"
BASELINE_SIM_THRESHOLDS: Final[dict[str, float]] = {
    "auto_merge": 0.93,
    "borderline": 0.72,
    "relational": 0.70,
    "multihop": 0.55,
    "document_merge_cosine": 0.88,
    "theme_centroid_weight": 0.3,
}

SEALED_SPEC: Final[SealedFeatureSpec] = SealedFeatureSpec(
    feature_id="PREP-8-EMBEDDING-R0-R7-AED11-STAGE2",
    item_number=8,
    title="Embedding model change review (R0-R7) and AED11 Stage 2 multimodal vector preparation",
    design_docs=(
        "docs/design/EMBEDDING_MODEL_CHANGE_DESIGN.md",
        "docs/design/AGENT_DRIVEN_EXTRACTION_AND_EMBEDDING_DESIGN.md",
    ),
    current_code_anchors=(
        "src/claire/store/vectors.py",
        "src/claire/extract/gemini_provider.py",
        "src/claire/extract/resolver.py",
        "src/claire/collaboration/theme_judgement.py",
        "src/claire/extract/document_merge.py",
    ),
    redesign_required_reasons=(
        "Sealed preparation only: redesign against HEAD e4aa3d10 (claire.db v96) is required before unsealing.",
        "At HEAD e4aa3d10 (claire.db v96), src/claire/store/vectors.py fixes gemini-embedding-001 (EOS 2028-05-14) under EMD1 and EMW1-EMW7 and restricts served models with GEMINI_SERVED_EMBED_MODELS.",
        "Resolution decision records in src/claire/extract/resolver.py do not tag space_id (finding F7), so scores from two spaces mix in one series.",
        "Similarity thresholds (0.93, 0.72, 0.70, 0.55, 0.88 document merge cosine in src/claire/extract/document_merge.py, and 0.3 centroid weight in src/claire/collaboration/theme_judgement.py) are calibrated only for gemini-embedding-001 (finding F6).",
        "The re-embed workflow lacks multi-KB chunked resume, a full coverage gate with draining retention, and account-key billing rules for personal knowledge bases (findings F3, F4, and F5).",
        "AED11 Stage 2 multimodal vectors require chunk storage and space_id partitioning that do not degrade brute-force cosine latency in src/claire/store/vectors.py.",
    ),
)


class EmbeddingReviewStage(StrEnum):
    """Review stages defined in EMBEDDING_MODEL_CHANGE_DESIGN.md section 7."""

    R0 = "R0"
    R1 = "R1"
    R2 = "R2"
    R3 = "R3"
    R4 = "R4"
    R5 = "R5"
    R6 = "R6"
    R7 = "R7"


class MultimodalModality(StrEnum):
    """Supported input modalities for future AED11 Stage 2 embedding requests."""

    TEXT = "text"
    IMAGE = "image"
    PDF = "pdf"
    AUDIO = "audio"
    VIDEO = "video"


@dataclass(frozen=True, slots=True)
class ProductionEmbeddingInventoryRow:
    """One knowledge base inventory row collected during review stage R0."""

    kb_id: int
    active_space_id: str
    target_space_id: str | None
    entity_count: int
    vector_count: int
    credential_scope: str
    is_personal: bool = False
    eos_date: str | None = None


@dataclass(frozen=True, slots=True)
class ThresholdCalibrationProposal:
    """Proposed similarity thresholds for one target embedding space from review stage R3."""

    space_id: str
    auto_merge: float
    borderline: float
    relational: float
    multihop: float
    document_merge_cosine: float
    theme_centroid_weight: float
    false_auto_merges: int
    missed_positives: int
    sample_decision_count: int
    requires_per_space_override: bool


@dataclass(frozen=True, slots=True)
class BackfillCutoverPlan:
    """Chunked backfill and cutover plan produced during review stages R4 to R6."""

    kb_ids: tuple[int, ...]
    source_space_id: str
    target_space_id: str
    chunk_size: int
    estimated_tokens: int
    estimated_cost_usd: float
    estimated_duration_seconds: float
    billing_scope: str
    drain_retention_days: int
    require_full_coverage: bool = True
    resume_cursor: str | None = None


@dataclass(frozen=True, slots=True)
class MultimodalEmbeddingRequest:
    """Request contract for an AED11 Stage 2 multimodal embedding call."""

    kb_id: int
    space_id: str
    artifact_id: str
    modality: MultimodalModality
    chunk_index: int
    content_sha256: str
    mime_type: str
    output_dimensionality: int = 3072
    task_prefix: str = ""


class EmbeddingEvolutionReviewService:
    """Sealed service contract for the R0-R7 embedding model change review."""

    def collect_inventory_r0(
        self,
        *,
        kb_ids: Sequence[int] | None = None,
        include_personal: bool = True,
    ) -> NoReturn:
        """Collect per-KB active space, entity count, vector count, and billing scope for stage R0."""
        require_unsealed(SEALED_SPEC, "EmbeddingEvolutionReviewService.collect_inventory_r0")

    def replay_resolution_decisions_r2(
        self,
        *,
        bundle_paths: Sequence[str],
        source_space_id: str,
        target_space_id: str,
        include_search_queries: bool = True,
    ) -> NoReturn:
        """Replay recorded resolution decisions and search queries across two embedding spaces for stage R2."""
        require_unsealed(SEALED_SPEC, "EmbeddingEvolutionReviewService.replay_resolution_decisions_r2")

    def propose_thresholds_r3(
        self,
        *,
        source_space_id: str,
        target_space_id: str,
        replay_metrics: dict[str, float],
    ) -> NoReturn:
        """Propose calibrated or space-scoped similarity thresholds from stage R2 metrics."""
        require_unsealed(SEALED_SPEC, "EmbeddingEvolutionReviewService.propose_thresholds_r3")

    def estimate_backfill_cost_r4(
        self,
        *,
        inventory: Sequence[ProductionEmbeddingInventoryRow],
        target_space_id: str,
        mode: str = "batch",
    ) -> NoReturn:
        """Estimate token volume, cost, runtime, and API tier limits for stage R4."""
        require_unsealed(SEALED_SPEC, "EmbeddingEvolutionReviewService.estimate_backfill_cost_r4")

    def execute_chunked_backfill_r5_r6(
        self,
        *,
        plan: BackfillCutoverPlan,
        dry_run: bool = True,
    ) -> NoReturn:
        """Run or rehearse resumable chunked dual-embed backfill and coverage-gated cutover."""
        require_unsealed(SEALED_SPEC, "EmbeddingEvolutionReviewService.execute_chunked_backfill_r5_r6")


class MultimodalVectorPrepService:
    """Sealed service contract for AED11 Stage 2 multimodal chunk vectors."""

    def embed_multimodal_artifact(
        self,
        *,
        request: MultimodalEmbeddingRequest,
    ) -> NoReturn:
        """Embed one multimodal artifact chunk into a space-partitioned vector store."""
        require_unsealed(SEALED_SPEC, "MultimodalVectorPrepService.embed_multimodal_artifact")

    def query_multimodal_neighbors(
        self,
        *,
        kb_id: int,
        space_id: str,
        query_vector: Sequence[float],
        modalities: Sequence[MultimodalModality] | None = None,
        limit: int = 20,
    ) -> NoReturn:
        """Search multimodal chunk vectors within one knowledge base and space partition."""
        require_unsealed(SEALED_SPEC, "MultimodalVectorPrepService.query_multimodal_neighbors")


__all__ = [
    "BASELINE_EMBED_EOS_DATE",
    "BASELINE_EMBED_MODEL",
    "BASELINE_SIM_THRESHOLDS",
    "BackfillCutoverPlan",
    "EmbeddingEvolutionReviewService",
    "EmbeddingReviewStage",
    "MultimodalEmbeddingRequest",
    "MultimodalModality",
    "MultimodalVectorPrepService",
    "ProductionEmbeddingInventoryRow",
    "SEALED_SPEC",
    "ThresholdCalibrationProposal",
]
