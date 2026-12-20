"""Sealed preparation scaffold for Permalinks phases A2 and A3 (Item 1).

This module is a sealed preparatory scaffold only. It is not an active implementation, registers no route, performs no database write, and sends no federation activity. A full redesign against HEAD ``e4aa3d10`` (``claire.db`` v96) is required before any symbol in this module can be unsealed.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Final, Literal, NoReturn

from ..core.sealed_prep import BASELINE_COMMIT, SealedFeatureSpec, require_unsealed

LegacyLinkKind = Literal[
    "workspace_doc_query",
    "workspace_node_query",
    "legacy_share_query",
    "presentation_query",
    "document_raw_query",
    "document_export_query",
]

CanonicalSurface = Literal["silvercord", "entity", "presentation", "raw", "export", "rendition"]

NoteVisibility = Literal["public", "unlisted", "followers", "direct", "kb"]

SEALED_SPEC: Final[SealedFeatureSpec] = SealedFeatureSpec(
    feature_id="PREP-1-PERMALINKS-A2-A3",
    item_number=1,
    title="Permalinks A2 legacy URL migration and A3 delivered ActivityPub Update backfill",
    baseline_commit=BASELINE_COMMIT,
    design_docs=(
        "docs/design/PERMALINK_UNIFICATION_DESIGN.md",
        "docs/implementation/PERMALINKS.md",
    ),
    current_code_anchors=(
        "src/claire/store/permalinks.py",
        "src/claire/store/federation.py",
        "src/claire/federation/notes.py",
        "src/claire/federation/portable.py",
        "src/claire/api/server.py",
        "src/claire/api/public_kb_routes.py",
        "src/claire/api/accounts_routes/console_ui.py",
        "src/claire/api/accounts_routes/federation_notes.py",
        "src/claire/api/usercontent.py",
        "src/bible/static/js/doc_view.js",
        "src/bible/static/js/reader.js",
        "src/bible/static/js/syndication_live.js",
        "src/bible/templates/share.html",
        "src/bible/slides/hud.py",
    ),
    redesign_required_reasons=(
        "A2 legacy URL builders must be reconciled against HEAD e4aa3d10 (claire.db v96, client.db v26, auth.db v12): console_ui.py and public_kb_routes.py contain no ?doc= builders, while /document/raw?id=, /document/export?id=, and /p/presentation?s= or ?id= remain in src/bible/static/js/doc_view.js, reader.js, syndication_live.js, share.html, and src/bible/slides/hud.py, and presentation_page in server.py and usercontent.py is currently sealed with 410/404. Redesign must also account for the two-stage meta-graph entry with organic cluster contours introduced in e4aa3d10.",
        "A2 must reconcile /silvercord/{token}/raw, /silvercord/{token}/export/{format}, and /silvercord/{token}/presentation with existing route security policies in src/claire/api/security.py and api_endpoints.js without breaking API clients or U13.",
        "A3 delivered ActivityPub object Update backfill must use FNU3 portable Compatible Identifier URLs (/.well-known/apgateway/{did}{path}) via src/claire/federation/portable.py rather than assuming classic /ap/objects/{public_id} IRIs only.",
        "A3 must coordinate Update backfill with FNU6 coalesced Update scheduling using federation_outbox.lease_until in src/claire/store/federation.py and client outbox update_note tasks in src/claire/api/accounts_routes/federation_notes.py so bulk backfill does not flood remote inboxes.",
        "A3 must enforce FNU7 visibility rules: only public and unlisted notes receive a Silvercord permalink token (federation_notes.py), while followers, direct, and kb notes have no Silvercord permalink and must be excluded from public url Update backfill.",
        "A3 must handle document rendition sub-paths (/silvercord/{token}/renditions/{template} in server.py::permalink_rendition_route) and rendition object updates alongside parent Article objects, gated on Mastodon edited-badge verification.",
    ),
)


@dataclass(frozen=True, slots=True)
class CanonicalLinkTarget:
    """Target specification for a canonical permalink or entity address."""

    kind: Literal["document", "note", "entity"]
    token: str
    surface: CanonicalSurface
    rendition_template: str | None = None
    export_format: str | None = None
    origin: str = ""


@dataclass(frozen=True, slots=True)
class PermalinkBackfillCandidate:
    """One delivered ActivityPub object considered for an A3 url Update backfill."""

    object_public_id: int
    account_id: int
    kind: Literal["document", "note"]
    object_iri: str
    portable_did: str | None
    portable_path: str | None
    canonical_permalink_url: str
    visibility: NoteVisibility
    rendition_template: str | None = None


class LegacyLinkMigrationPlanner:
    """Sealed planner for A2 legacy URL builder inventory and canonical link generation."""

    def inventory_legacy_builders(
        self,
        *,
        search_roots: Sequence[str] = (),
        include_kinds: Sequence[LegacyLinkKind] = (),
    ) -> NoReturn:
        """Return an inventory of remaining legacy URL builders across Python, template, and static files."""
        require_unsealed(SEALED_SPEC, "LegacyLinkMigrationPlanner.inventory_legacy_builders")

    def build_canonical_href(
        self,
        target: CanonicalLinkTarget,
    ) -> NoReturn:
        """Build a canonical /silvercord/ or /entity/ href for a document, note, entity, or representation sub-path."""
        require_unsealed(SEALED_SPEC, "LegacyLinkMigrationPlanner.build_canonical_href")


class DeliveredObjectUrlUpdater:
    """Sealed coordinator for A3 delivered ActivityPub object url Update backfill."""

    def plan_url_update_backfill(
        self,
        *,
        account_id: int | None = None,
        include_renditions: bool = True,
        limit: int = 500,
    ) -> NoReturn:
        """Select delivered public or unlisted objects whose remote url requires an ActivityPub Update."""
        require_unsealed(SEALED_SPEC, "DeliveredObjectUrlUpdater.plan_url_update_backfill")

    def enqueue_url_update(
        self,
        candidate: PermalinkBackfillCandidate,
        *,
        coalesce_window_seconds: float = 300.0,
        lease_seconds: float = 60.0,
    ) -> NoReturn:
        """Schedule a coalesced ActivityPub Update task respecting federation_outbox.lease_until and FNU7 visibility rules."""
        require_unsealed(SEALED_SPEC, "DeliveredObjectUrlUpdater.enqueue_url_update")

    def record_mastodon_verification(
        self,
        *,
        mastodon_version: str,
        url_updated: bool,
        edited_mark_shown: bool,
        notes: str = "",
        evidence: dict[str, Any] | None = None,
    ) -> NoReturn:
        """Record the Mastodon compatibility measurement that gates A3 Update backfill."""
        require_unsealed(SEALED_SPEC, "DeliveredObjectUrlUpdater.record_mastodon_verification")


__all__ = [
    "CanonicalLinkTarget",
    "CanonicalSurface",
    "DeliveredObjectUrlUpdater",
    "LegacyLinkKind",
    "LegacyLinkMigrationPlanner",
    "NoteVisibility",
    "PermalinkBackfillCandidate",
    "SEALED_SPEC",
]
