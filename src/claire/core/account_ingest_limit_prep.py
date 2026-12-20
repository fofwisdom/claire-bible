"""Sealed preparatory scaffold for DS-3 per-account ingest limits.

This module is a sealed preparatory scaffold, not an active implementation. Redesign against baseline commit ``e4aa3d10`` (``claire.db`` v96 / ``client.db`` v26 / ``auth.db`` v12 / ``AED4-rev``) is required before unsealing. Do not wire this module into live routes, CLI commands, workers, or database migrations.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final, Literal, NoReturn

from .sealed_prep import SealedFeatureSpec, require_unsealed

ExtractionMode = Literal["provider", "client"]

SEALED_SPEC: Final[SealedFeatureSpec] = SealedFeatureSpec(
    feature_id="PREP-3-DATA-STORE-DS3-ACCOUNT-LIMIT",
    item_number=3,
    title="DS-3 per-account ingest limit policy and quota enforcement",
    design_docs=(
        "docs/design/DATA_STORE_LAYOUT_DESIGN.md",
        "docs/design/AGENT_DRIVEN_EXTRACTION_AND_EMBEDDING_DESIGN.md",
        "docs/design/SHARED_KNOWLEDGE_BASES_AND_THEMES_DESIGN.md",
    ),
    current_code_anchors=(
        "src/claire/core/ingest_limit_manager.py::IngestLimitManager",
        "src/claire/store/accounts.py::AccountStore",
        "src/claire/store/usage_ledger.py::try_reserve_ingest",
        "src/claire/store/usage_ledger.py::record_tokens",
        "src/claire/store/auth_db.py::AUTH_DB_SCHEMA_VERSION",
        "src/claire/store/auth_db.py::record_admin_audit",
        "src/claire/store/db.py::SCHEMA_VERSION",
    ),
    redesign_required_reasons=(
        "Authoritative storage is not decided across auth.db (account_usage), claire.db (accounts and server_settings), and data/ingest_limits.json (IngestLimitManager).",
        "Counting semantics are not redesigned across provider versus client extraction modes under AED4-rev and shared knowledge base contributions.",
        "Entrypoint enforcement must be unified across Web, API, Telegram, MCP, and CLI ingest paths without bypassing atomic reservation.",
        "Admin policy changes require step-up verification and immutable audit records via record_admin_audit in auth.db.",
    ),
)


@dataclass(frozen=True, slots=True)
class AccountIngestLimitPolicy:
    """Draft policy contract for per-account ingest limits while sealed."""

    account_id: int
    daily_ingest_limit: int | None = None
    monthly_ingest_limit: int | None = None
    monthly_token_limit: int | None = None
    storage_byte_limit: int | None = None
    updated_at: float | None = None
    updated_by_account_id: int | None = None


@dataclass(frozen=True, slots=True)
class AccountIngestQuotaDecision:
    """Draft decision contract for an ingest allowance check while sealed."""

    allowed: bool
    account_id: int
    extraction_mode: ExtractionMode
    reason: str
    remaining_daily_ingests: int | None = None
    remaining_monthly_tokens: int | None = None


class AccountIngestLimitService:
    """Sealed service contract for DS-3 per-account ingest limits."""

    def get_account_policy(self, account_id: int) -> NoReturn:
        """Fail closed: reading a per-account ingest limit policy is sealed."""
        require_unsealed(SEALED_SPEC, "AccountIngestLimitService.get_account_policy")

    def set_account_policy(
        self,
        policy: AccountIngestLimitPolicy,
        *,
        actor_account_id: int,
    ) -> NoReturn:
        """Fail closed: updating a per-account ingest limit policy is sealed."""
        require_unsealed(SEALED_SPEC, "AccountIngestLimitService.set_account_policy")

    def check_ingest_allowance(
        self,
        account_id: int,
        *,
        extraction_mode: ExtractionMode = "provider",
        estimated_tokens: int = 0,
        estimated_bytes: int = 0,
    ) -> NoReturn:
        """Fail closed: checking per-account ingest allowance is sealed."""
        require_unsealed(SEALED_SPEC, "AccountIngestLimitService.check_ingest_allowance")

    def record_ingest_consumption(
        self,
        account_id: int,
        *,
        extraction_mode: ExtractionMode = "provider",
        tokens_in: int = 0,
        tokens_out: int = 0,
        storage_bytes: int = 0,
    ) -> NoReturn:
        """Fail closed: recording per-account ingest consumption is sealed."""
        require_unsealed(SEALED_SPEC, "AccountIngestLimitService.record_ingest_consumption")


__all__ = [
    "AccountIngestLimitPolicy",
    "AccountIngestLimitService",
    "AccountIngestQuotaDecision",
    "ExtractionMode",
    "SEALED_SPEC",
]
