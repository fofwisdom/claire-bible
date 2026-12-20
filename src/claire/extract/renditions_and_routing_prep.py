"""Sealed preparation scaffold for academic rendition customization (O2/O17), publisher reputation (O8), and dynamic multi-LLM routing.

This module defines data contracts and fail-closed service interfaces only. Every method calls ``require_unsealed`` so no database write, network request, or live behavior occurs before redesign against HEAD ``e4aa3d10`` (``claire.db`` v96).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Final, NoReturn

from ..core.sealed_prep import SealedFeatureSpec, require_unsealed

SEALED_SPEC: Final[SealedFeatureSpec] = SealedFeatureSpec(
    feature_id="PREP-9A-RENDITIONS-REPUTATION-ROUTING",
    item_number=9,
    title="Academic template customization (O2/O17), publisher reputation (O8), and dynamic multi-LLM routing preparation",
    design_docs=(
        "docs/implementation/RENDITIONS_HANDOFF.md",
        "docs/design/DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md",
        "docs/design/PROVIDER_SETTINGS_SIMPLIFICATION_DESIGN.md",
        "docs/design/AGENT_DRIVEN_EXTRACTION_AND_EMBEDDING_DESIGN.md",
        "docs/GOALS.md",
    ),
    current_code_anchors=(
        "src/claire/extract/rendition_templates.py",
        "src/claire/collaboration/reputation.py",
        "src/claire/store/plus_ones.py",
        "src/claire/core/provider_manager.py",
        "src/claire/accounts/provider_policy.py",
    ),
    redesign_required_reasons=(
        "Sealed preparation only: redesign against HEAD e4aa3d10 (claire.db v96) is required before unsealing.",
        "src/claire/extract/rendition_templates.py defines versioned templates (standard-v5, concise-v6, academic-v5 at HEAD e4aa3d10, claire.db v96; earlier baseline noted concise-v5 and academic-v4). Academic customization must keep version IDs strict without breaking tests/test_extraction_path_parity.py or cached remote renditions.",
        "src/claire/collaboration/reputation.py enforces OD5 personal knowledge base immunity and wrong_knowledge_type penalty weight 2.0 with strike thresholds 2 and 4 (schema v86 and v88). Publisher reputation under O8 must preserve OD5 immunity while preventing +1 and Like gaming or federation sybil attacks around src/claire/store/plus_ones.py.",
        "src/claire/core/provider_manager.py and src/claire/accounts/provider_policy.py follow PROVIDER_SETTINGS_SIMPLIFICATION_DESIGN.md and AED4-rev (per-request extraction_mode, explicit FEATURE_SLOTS, and no silent fallback from member BYOK keys to server tier). Dynamic multi-LLM routing must reconcile with BYOK isolation and agent_client mode.",
    ),
)


@dataclass(frozen=True, slots=True)
class AcademicTemplateProfile:
    """Versioned customization profile for the academic rendition template."""

    profile_id: str
    base_version: str
    target_version: str
    keep_source_tables: bool = True
    keep_full_derivations: bool = True
    keep_appendix_proofs: bool = True
    extra_slot_rules: tuple[tuple[str, str], ...] = ()
    citation_style: str = "inline_preserved"


@dataclass(frozen=True, slots=True)
class PublisherReputationSignal:
    """Anti-gaming publisher reputation summary derived from local decisions and bounded +1 signals."""

    actor_iri: str
    local_level: str
    local_approval_rate: float | None
    worldview_rejections: int
    personal_kb_immune: bool
    plus_one_score: int
    distinct_server_count: int
    sybil_discount_factor: float
    effective_weight: float


@dataclass(frozen=True, slots=True)
class ProviderRoutingDecision:
    """Selected provider, model, and effort decision for one feature slot."""

    slot: str
    provider: str
    model: str
    effort: str
    context_source: str
    extraction_mode: str
    reason: str
    allow_fallback: bool = False


class AcademicTemplateCustomizer:
    """Sealed service contract for compiling versioned academic rendition instructions."""

    def compile_custom_academic_prompt(
        self,
        *,
        profile: AcademicTemplateProfile,
        body: str,
        images: Sequence[Mapping[str, object]] | None = None,
        merged: bool = False,
        scale: int = 1,
        focus: str | None = None,
    ) -> NoReturn:
        """Compile a versioned academic prompt without replacing fixed rendition rules."""
        require_unsealed(SEALED_SPEC, "AcademicTemplateCustomizer.compile_custom_academic_prompt")


class PublisherReputationIntegrator:
    """Sealed service contract for O8 publisher reputation signals that preserve OD5 immunity."""

    def compute_publisher_signal(
        self,
        *,
        actor_iri: str,
        account_id: int | None,
        plus_one_counts_by_host: Mapping[str, int],
        like_count: int = 0,
        now: float | None = None,
    ) -> NoReturn:
        """Compute one sybil-resistant publisher reputation signal without changing personal KB access."""
        require_unsealed(SEALED_SPEC, "PublisherReputationIntegrator.compute_publisher_signal")


class DynamicProviderRouter:
    """Sealed service contract for calibrating and selecting providers per feature slot."""

    def calibrate_providers(
        self,
        *,
        candidate_providers: Sequence[str],
        context_source: str,
        sample_tasks: Sequence[str] | None = None,
    ) -> NoReturn:
        """Measure latency, schema validity, and token cost across candidate providers."""
        require_unsealed(SEALED_SPEC, "DynamicProviderRouter.calibrate_providers")

    def select_provider_for_slot(
        self,
        *,
        slot: str,
        context_source: str,
        extraction_mode: str,
        byok_configured: bool,
        constraints: Mapping[str, object] | None = None,
    ) -> NoReturn:
        """Select a provider route for one feature slot without violating BYOK or agent_client boundaries."""
        require_unsealed(SEALED_SPEC, "DynamicProviderRouter.select_provider_for_slot")


__all__ = [
    "AcademicTemplateCustomizer",
    "AcademicTemplateProfile",
    "DynamicProviderRouter",
    "ProviderRoutingDecision",
    "PublisherReputationIntegrator",
    "PublisherReputationSignal",
    "SEALED_SPEC",
]
