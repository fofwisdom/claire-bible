"""Sealed preparation guardrails for future redesign work.

This module provides shared types and fail-closed guards for sealed preparatory scaffolds. It does not activate any runtime feature, route, migration, or hook.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final, NoReturn

BASELINE_COMMIT: Final[str] = "e4aa3d10"
BASELINE_SCHEMAS: Final[dict[str, int]] = {"claire_db": 96, "client_db": 26, "auth_db": 12}
VALID_PREPARED_ITEMS: Final[frozenset[int]] = frozenset({1, 2, 3, 4, 5, 8, 9})
DEFAULT_NON_GOALS_WHILE_SEALED: Final[tuple[str, ...]] = (
    "No live routes or HTTP handlers.",
    "No database migrations or schema version changes.",
    "No runtime hooks, background tasks, or live wiring.",
)


class SealedPreparationError(NotImplementedError):
    """Error raised whenever code calls a sealed preparation scaffold."""

    feature_id: str
    operation: str
    redesign_reasons: tuple[str, ...]

    def __init__(self, feature_id: str, operation: str, redesign_reasons: tuple[str, ...]) -> None:
        self.feature_id = feature_id
        self.operation = operation
        self.redesign_reasons = tuple(redesign_reasons)
        first_reason = self.redesign_reasons[0] if self.redesign_reasons else "Unspecified redesign blocker."
        message = (
            f"{feature_id}::{operation}: "
            "SEALED PREPARATION ONLY: redesign against the current codebase is required before unsealing. "
            f"First reason: {first_reason}"
        )
        super().__init__(message)


@dataclass(frozen=True, slots=True)
class SealedFeatureSpec:
    """Metadata that records the baseline and redesign blockers for one sealed scaffold."""

    feature_id: str
    item_number: int
    title: str
    design_docs: tuple[str, ...]
    current_code_anchors: tuple[str, ...]
    redesign_required_reasons: tuple[str, ...]
    non_goals_while_sealed: tuple[str, ...] = DEFAULT_NON_GOALS_WHILE_SEALED
    baseline_commit: str = BASELINE_COMMIT
    sealed: bool = True

    def __post_init__(self) -> None:
        if self.sealed is not True:
            raise ValueError("sealed must be True for a sealed preparation spec.")
        if self.item_number not in VALID_PREPARED_ITEMS:
            raise ValueError(f"item_number must be in {sorted(VALID_PREPARED_ITEMS)}, got {self.item_number}.")
        if not self.feature_id or not self.feature_id.strip():
            raise ValueError("feature_id must be a non-empty string.")
        if not self.title or not self.title.strip():
            raise ValueError("title must be a non-empty string.")
        if not self.design_docs or any(not doc.strip() for doc in self.design_docs):
            raise ValueError("design_docs must be a non-empty tuple of non-empty strings.")
        if not self.current_code_anchors or any(not anchor.strip() for anchor in self.current_code_anchors):
            raise ValueError("current_code_anchors must be a non-empty tuple of non-empty strings.")
        if not self.redesign_required_reasons or any(not reason.strip() for reason in self.redesign_required_reasons):
            raise ValueError("redesign_required_reasons must be a non-empty tuple of non-empty strings.")


def require_unsealed(spec: SealedFeatureSpec, operation: str) -> NoReturn:
    """Fail closed for every call into a sealed preparation scaffold."""
    raise SealedPreparationError(
        feature_id=spec.feature_id,
        operation=operation,
        redesign_reasons=spec.redesign_required_reasons,
    )
