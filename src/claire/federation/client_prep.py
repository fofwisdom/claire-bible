"""Sealed preparatory scaffold for deferred FP4 federation client items (D2, D4/RD12, and feed auto-ingest).

This module is a sealed preparation scaffold, not an active implementation. Every public method calls ``require_unsealed(SEALED_SPEC, operation)`` and fails closed. It performs no database writes, no network requests, and no runtime wiring.

Redesign against HEAD ``e4aa3d10`` (``client.db`` v26, ``claire.db`` v96, ``auth.db`` v12; ``v94`` added ``accounts.moved_locked``, ``v95`` stripped ``heatmap_matrix``, ``v96`` added ``contradiction_groups``, and ``e4aa3d10`` added volatile ingest cockpit telemetry and two-stage meta-graph entry with organic cluster contours) is required before unsealing. Deferred item ``D1`` (per-account moderation) is already resolved by ``FN7b`` (``Block``/``Undo(Block)`` and inbound/outbound ``Flag``) and is intentionally excluded from this scaffold.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Final

from ..core.sealed_prep import BASELINE_COMMIT, SealedFeatureSpec, require_unsealed

__all__ = [
    "SEALED_SPEC",
    "AccountOutboundRateLimiter",
    "ExternalAccountBridge",
    "ExternalAccountProtocol",
    "ExternalConnectedAccount",
    "FeedAutoIngestEvaluator",
    "FeedAutoIngestRule",
    "OutboundActionKind",
    "OutboundRateLimitDecision",
    "OutboundRateLimitPolicy",
]

SEALED_SPEC: Final[SealedFeatureSpec] = SealedFeatureSpec(
    feature_id="PREP-4-FEDERATION-CLIENT-FP4-DEFERRED",
    item_number=4,
    title="Federation Client FP4 deferred items (D2 outbound rate limits, D4/RD12 external accounts, feed auto-ingest)",
    baseline_commit=BASELINE_COMMIT,
    design_docs=(
        "docs/design/FEDERATION_REMOTE_READING_DESIGN.md",
        "docs/design/FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md",
        "docs/design/DATA_STORE_LAYOUT_DESIGN.md",
        "docs/design/PRIVATE_NETWORK_FEDERATION_DESIGN.md",
    ),
    current_code_anchors=(
        "src/claire/federation/notes.py",
        "src/claire/store/federation_client.py",
        "src/claire/store/federation_notes.py",
        "src/claire/store/federation_blocks.py",
        "src/claire/store/federation_reports.py",
        "src/claire/feeds/poller.py",
        "src/claire/feeds/fetch.py",
        "src/claire/store/feeds.py",
        "src/claire/store/client_db.py",
        "src/claire/store/accounts.py",
        "src/claire/store/db.py",
        "src/claire/store/auth_db.py",
        "src/claire/store/secrets.py",
        "src/claire/federation/private_network.py",
        "src/claire/api/accounts_routes/federation_notes.py",
        "src/claire/api/mastodon_api/routes.py",
        "src/claire/api/mastodon_api/scopes.py",
        "src/claire/api/mastodon_api/entities.py",
    ),
    redesign_required_reasons=(
        "Reconcile D2 per-account outbound rate limits across both /syndication routes and FNU5 Mastodon/Flare client endpoints (src/claire/api/mastodon_api/routes.py), enforce FNU6/FNU7 visibilities (public, unlisted, followers, direct, kb), and block outbound actions for accounts with accounts.moved_locked=True (added in claire.db v94; current HEAD e4aa3d10 is claire.db v96 with volatile ingest cockpit telemetry and two-stage meta-graph entry with organic cluster contours).",
        "Decide D4 (RD12) connected external account custody and encryption in auth.db v12 via src/claire/store/secrets.py (B4 secret hygiene) without colliding with FNU5 server-side Mastodon/Flare OAuth emulation (src/claire/api/mastodon_api/scopes.py).",
        "Redesign feed auto-ingest (FEDERATION_REMOTE_READING_DESIGN.md Section 1.3 rule 7) to carry per-request extraction_mode (AED4-rev, raw_inbox.extraction_mode), enforce DS-3 per-account ingest limits, and preserve B2 private-network SSRF guards (src/claire/feeds/fetch.py and src/claire/federation/private_network.py).",
        "Do not duplicate D1 per-account moderation: FN7b already delivers Block, Undo(Block), and inbound/outbound Flag through src/claire/store/federation_blocks.py and src/claire/store/federation_reports.py.",
    ),
)


class OutboundActionKind(StrEnum):
    """Outbound action categories covered by future D2 per-account rate limits."""

    NOTE = "note"
    REPLY = "reply"
    FAVOURITE = "favourite"
    BOOST = "boost"
    FOLLOW = "follow"
    QUOTE = "quote"
    REPORT = "report"


@dataclass(frozen=True, slots=True)
class OutboundRateLimitPolicy:
    """Rate limit configuration for one outbound action category."""

    action: OutboundActionKind
    max_per_window: int
    window_seconds: int
    visibility_scope: str = "all"
    block_when_moved_locked: bool = True


@dataclass(frozen=True, slots=True)
class OutboundRateLimitDecision:
    """Result contract for a future D2 outbound rate limit check."""

    allowed: bool
    action: OutboundActionKind
    remaining: int
    retry_after_seconds: int | None
    reason_code: str | None = None


class AccountOutboundRateLimiter:
    """Sealed contract for D2 per-account outbound rate limiting."""

    def check_outbound_action(
        self,
        *,
        account_id: int,
        action: OutboundActionKind,
        visibility: str = "public",
        surface: str = "syndication",
        now: float | None = None,
    ) -> OutboundRateLimitDecision:
        """Fail closed until D2 is redesigned against FNU5, FNU6, FNU7, and client.db v26."""
        _ = (account_id, action, visibility, surface, now)
        require_unsealed(SEALED_SPEC, "AccountOutboundRateLimiter.check_outbound_action")


class ExternalAccountProtocol(StrEnum):
    """Protocols considered under deferred decision D4 (RD12)."""

    MASTODON = "mastodon"
    ATPROTO = "atproto"


@dataclass(frozen=True, slots=True)
class ExternalConnectedAccount:
    """Metadata contract for a future connected external account."""

    account_id: int
    protocol: ExternalAccountProtocol
    instance_origin: str
    remote_handle: str
    credential_ref: str
    enabled: bool = True


class ExternalAccountBridge:
    """Sealed contract for D4 (RD12) connected external accounts."""

    def connect_account(
        self,
        *,
        account_id: int,
        protocol: ExternalAccountProtocol,
        instance_origin: str,
        remote_handle: str,
        secret_material: str,
    ) -> ExternalConnectedAccount:
        """Fail closed until RD12 custody and B4 encryption rules are approved."""
        _ = (account_id, protocol, instance_origin, remote_handle, secret_material)
        require_unsealed(SEALED_SPEC, "ExternalAccountBridge.connect_account")

    def fetch_external_timeline(
        self,
        *,
        connected_account: ExternalConnectedAccount,
        cursor: str | None = None,
        limit: int = 20,
    ) -> tuple[dict[str, Any], ...]:
        """Fail closed until RD12 timeline isolation from FNU5 is designed."""
        _ = (connected_account, cursor, limit)
        require_unsealed(SEALED_SPEC, "ExternalAccountBridge.fetch_external_timeline")

    def dispatch_external_action(
        self,
        *,
        connected_account: ExternalConnectedAccount,
        action: OutboundActionKind,
        target_iri: str,
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Fail closed until RD12 outbound actions share D2 rate limit checks."""
        _ = (connected_account, action, target_iri, payload)
        require_unsealed(SEALED_SPEC, "ExternalAccountBridge.dispatch_external_action")


@dataclass(frozen=True, slots=True)
class FeedAutoIngestRule:
    """Standing rule contract for future feed auto-ingest (Section 1.3 rule 7)."""

    account_id: int
    feed_id: int
    target_kb_id: int
    enabled: bool = False
    required_categories: tuple[str, ...] = ()
    extraction_mode: str = "provider"


@dataclass(frozen=True, slots=True)
class FeedAutoIngestEvaluator:
    """Sealed contract for evaluating and enqueueing automatic feed ingest."""

    def evaluate_feed_item(
        self,
        *,
        rule: FeedAutoIngestRule,
        item: dict[str, Any],
    ) -> bool:
        """Fail closed until feed auto-ingest rules and DS-3 limits are redesigned."""
        _ = (rule, item)
        require_unsealed(SEALED_SPEC, "FeedAutoIngestEvaluator.evaluate_feed_item")

    def enqueue_matched_item(
        self,
        *,
        rule: FeedAutoIngestRule,
        item: dict[str, Any],
        now: float | None = None,
    ) -> int:
        """Fail closed until extraction_mode (AED4-rev) and B2 guards are integrated."""
        _ = (rule, item, now)
        require_unsealed(SEALED_SPEC, "FeedAutoIngestEvaluator.enqueue_matched_item")
