"""Sealed preparatory scaffold for remaining Fedify Phase 3 (FN8) deferred capabilities.

This module is a sealed preparation scaffold, not an active implementation. Every public method calls ``require_unsealed(SEALED_SPEC, operation)`` and fails closed. It performs no database writes, no network requests, and no runtime wiring.

This scaffold covers only the remaining officially deferred ``FN8`` items against HEAD ``e4aa3d10`` (``claire.db`` v96, ``client.db`` v26, ``auth.db`` v12, Fedify ``2.4.6``, Internal Contract ``1.42``). Already-completed original ``FN8`` items are listed in ``ALREADY_COMPLETED_FN8_ITEMS`` so future redesign does not duplicate them.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Final

from ..core.sealed_prep import BASELINE_COMMIT, SealedFeatureSpec, require_unsealed

__all__ = [
    "ALREADY_COMPLETED_FN8_ITEMS",
    "SEALED_SPEC",
    "C2sOutboxSubmission",
    "EmojiReactRecord",
    "FeaturedCollectionSpec",
    "FedifyPhase3Capability",
    "FedifyPhase3ContractService",
]

ALREADY_COMPLETED_FN8_ITEMS: Final[tuple[str, ...]] = (
    "FNU3: FEP-ef61/FEP-fe34 portable identity (mapPortableActorId, mapPortableOwner, setHashlinkMediaDispatcher, verifyPortableObject, portableInboxForwarding, fetchPortableMedia) and Move account migration.",
    "FNU6: setObjectDispatcher.authorize (stealth-deny 404 semantics for non-public objects) and FEP-22cd Translation objects.",
    "FNU7: setFollowingDispatcher, unlisted visibility, accounts.moved_locked read-only lock, and pinned notes in /featured.",
)

SEALED_SPEC: Final[SealedFeatureSpec] = SealedFeatureSpec(
    feature_id="PREP-5-FEDIFY-PHASE3-FN8",
    item_number=5,
    title="Fedify Phase 3 remaining FN8 deferred items (C2S, actor authorize, liked, routeActivity, defineTask, EmojiReact, FeaturedCollection)",
    baseline_commit=BASELINE_COMMIT,
    design_docs=(
        "docs/design/FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md",
        "docs/design/USER_HOME_ACTIVITYPUB_DESIGN.md",
        "docs/design/FEDERATION_REMOTE_READING_DESIGN.md",
    ),
    current_code_anchors=(
        "sidecar/fedify/src/federation.ts",
        "sidecar/fedify/src/actors.ts",
        "sidecar/fedify/src/collections.ts",
        "sidecar/fedify/src/objects.ts",
        "sidecar/fedify/src/inbox.ts",
        "sidecar/fedify/src/queues.ts",
        "sidecar/fedify/src/main.ts",
        "src/claire/api/federation_routes.py",
        "src/claire/api/oauth.py",
        "src/claire/api/mastodon_api/routes.py",
        "src/claire/store/accounts.py",
    ),
    redesign_required_reasons=(
        "Sealed preparation only: redesign against HEAD e4aa3d10 (claire.db v96, client.db v26, auth.db v12) is required before unsealing.",
        "Align remaining FN8 capabilities with Fedify 2.4.6, Internal Contract 1.42 (CONTRACT_VERSION in src/claire/api/federation_routes.py), and the Lane A (standard ActivityPub S2S) / Lane B (Knowledge Federation) boundary.",
        "Reconcile ActivityPub C2S (setOutboxListeners, setInboxDispatcher, setMediaUploader) with built-in OAuth 2.1 (BO1-BO9 in src/claire/api/oauth.py), FNU5 Mastodon/Flare client API, and accounts.moved_locked (added in claire.db v94; current HEAD e4aa3d10 is claire.db v96 with volatile ingest cockpit telemetry and two-stage meta-graph entry with organic cluster contours).",
        "Keep setActorDispatcher.authorize aligned with FNU6 stealth-deny (404) semantics so private or non-actor accounts do not leak existence.",
        "Consolidate sidecar polling loops into Fedify defineTask only after verifying queue semantics against role-split fedify.db tables (fedify_msg_task in sidecar/fedify/src/queues.ts).",
        "Keep EmojiReact blocked until owner decision PI11 leaves hold, and scope FeaturedCollection (FEP-7aa9) so it does not collide with existing FNU7 pinned notes in /featured.",
    ),
)


class FedifyPhase3Capability(StrEnum):
    """Remaining officially deferred FN8 capabilities only."""

    C2S_OUTBOX_LISTENERS = "c2s_outbox_listeners"
    C2S_INBOX_DISPATCHER = "c2s_inbox_dispatcher"
    C2S_MEDIA_UPLOADER = "c2s_media_uploader"
    ACTOR_AUTHORIZE = "actor_authorize"
    LIKED_DISPATCHER = "liked_dispatcher"
    ROUTE_ACTIVITY = "route_activity"
    DEFINE_TASK = "define_task"
    EMOJI_REACT = "emoji_react"
    FEATURED_COLLECTION = "featured_collection"


@dataclass(frozen=True, slots=True)
class C2sOutboxSubmission:
    """Request contract for a future ActivityPub C2S outbox submission."""

    actor_public_id: str
    activity_type: str
    object_payload: dict[str, Any]
    audience: tuple[str, ...] = ()
    oauth_scope: str = ""


@dataclass(frozen=True, slots=True)
class EmojiReactRecord:
    """Record contract for deferred EmojiReact support (PI11 on hold)."""

    actor_iri: str
    object_iri: str
    content: str
    custom_emoji_uri: str | None = None


@dataclass(frozen=True, slots=True)
class FeaturedCollectionSpec:
    """Collection metadata contract for deferred FEP-7aa9 FeaturedCollection."""

    actor_public_id: str
    collection_id: str
    name: str
    item_iris: tuple[str, ...] = ()


class FedifyPhase3ContractService:
    """Sealed Python contract surface for remaining FN8 deferred items."""

    def handle_c2s_outbox(self, submission: C2sOutboxSubmission) -> dict[str, Any]:
        """Fail closed until C2S outbox listeners are redesigned with BO1-BO9 and FNU5."""
        _ = submission
        require_unsealed(SEALED_SPEC, "FedifyPhase3ContractService.handle_c2s_outbox")

    def authorize_actor_fetch(self, *, actor_public_id: str, signed_actor_iri: str | None) -> bool:
        """Fail closed until setActorDispatcher.authorize matches FNU6 404 stealth-deny semantics."""
        _ = (actor_public_id, signed_actor_iri)
        require_unsealed(SEALED_SPEC, "FedifyPhase3ContractService.authorize_actor_fetch")

    def list_liked_collection(self, *, actor_public_id: str, cursor: str | None = None, limit: int = 20) -> dict[str, Any]:
        """Fail closed until setLikedDispatcher privacy and hide_collections rules are redesigned."""
        _ = (actor_public_id, cursor, limit)
        require_unsealed(SEALED_SPEC, "FedifyPhase3ContractService.list_liked_collection")

    def route_custom_activity(self, *, activity_id: str, activity_type: str, target_lane: str) -> dict[str, Any]:
        """Fail closed until ctx.routeActivity boundaries between Lane A and Lane B are designed."""
        _ = (activity_id, activity_type, target_lane)
        require_unsealed(SEALED_SPEC, "FedifyPhase3ContractService.route_custom_activity")

    def schedule_sidecar_task(self, *, task_name: str, payload: dict[str, Any], dedupe_key: str | None = None) -> str:
        """Fail closed until polling loops migrate to defineTask on fedify_msg_task."""
        _ = (task_name, payload, dedupe_key)
        require_unsealed(SEALED_SPEC, "FedifyPhase3ContractService.schedule_sidecar_task")

    def record_emoji_reaction(self, reaction: EmojiReactRecord) -> dict[str, Any]:
        """Fail closed while EmojiReact remains deferred under PI11 hold."""
        _ = reaction
        require_unsealed(SEALED_SPEC, "FedifyPhase3ContractService.record_emoji_reaction")

    def list_featured_collection(self, spec: FeaturedCollectionSpec) -> dict[str, Any]:
        """Fail closed until FEP-7aa9 FeaturedCollection is separated from FNU7 pinned notes."""
        _ = spec
        require_unsealed(SEALED_SPEC, "FedifyPhase3ContractService.list_featured_collection")
