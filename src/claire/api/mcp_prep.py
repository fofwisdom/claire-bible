"""Sealed preparation scaffold for Agent Client and MCP items CL9, CL10, MP1 remainder, and MP3 (Item 2).

This module is a sealed preparatory scaffold only. It is not an active implementation, registers no MCP tool or HTTP route, writes no database row, and issues no upload link. A full redesign against HEAD ``e4aa3d10`` (``claire.db`` v96, ``auth.db`` v12) is required before any symbol in this module can be unsealed.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final, Literal, NoReturn

from ..core.sealed_prep import BASELINE_COMMIT, SealedFeatureSpec, require_unsealed

UploadLinkStatus = Literal["issued", "consumed", "expired", "revoked"]

CoworkSurface = Literal["cowork_desktop", "claude_ai_web", "claude_ai_mobile"]

RateLimitBucket = Literal["mcp_read", "mcp_write", "mcp_upload_link", "extract_stage", "extract_submit"]

DEFAULT_UPLOAD_LINK_TTL_SECONDS: Final[int] = 600
DEFAULT_MAX_UPLOAD_BYTES: Final[int] = 20 * 1024 * 1024

SEALED_SPEC: Final[SealedFeatureSpec] = SealedFeatureSpec(
    feature_id="PREP-2-AGENT-MCP-CL9-CL10-MP1-MP3",
    item_number=2,
    title="Agent Client CL9 upload links, CL10 Cowork/claude.ai adapter, MP1 OAuth last_used_at, and MP3 rate limits",
    baseline_commit=BASELINE_COMMIT,
    design_docs=(
        "docs/design/CLAUDE_AGENT_CLIENT_DESIGN.md",
        "docs/design/MCP_SUPPORT.md",
        "docs/design/AGENT_CLIENT_COMMON_SPEC.md",
        "docs/design/BUILTIN_MCP_OAUTH21_AND_RAUTHY_RETIREMENT_DESIGN.md",
    ),
    current_code_anchors=(
        "src/claire/api/mcp_tools.py",
        "src/claire/api/oauth.py",
        "src/claire/api/extraction_rate_limit.py",
        "src/claire/api/server.py",
        "src/claire/api/v1/_context.py",
        "src/claire/ingest/client_extraction.py",
        "src/claire/ingest/fetchers/textfile.py",
        "src/claire/store/db.py",
        "src/claire/store/auth_db.py",
        "src/claire/store/telemetry.py",
    ),
    redesign_required_reasons=(
        "CL9 one-time upload URLs (10-min TTL, 20 MiB MAX_STAGE_FILE_BYTES limit, personal KB bound, URL-hash-only logging) must be reconciled with commit 43dee408, which blocks OAuth 2.1 agent client tokens with 403 agent_client_provider_refused on server HTTP ingest routes via server.py::_refuse_server_api_for_agent_client and v1/_context.py::refuse_server_api_for_agent_client, and with the 19-tool single-source staging contract from commit bc0b7376.",
        "MP1 OAuth last_used_at handling must be reconciled against HEAD e4aa3d10 (built-in OAuth 2.1 BO1-BO9, claire.db v96, auth.db v12, oauth_tokens with sha256: opaque tokens): MCP_SUPPORT.md still lists last_used_at as open, whereas src/claire/store/db.py::read_oauth_access_token and _update_oauth_last_used already perform synchronous SQLite writes throttled to 1.0 s, creating write amplification under concurrent MCP traffic. Redesign should align any telemetry buffering with the volatile ingest cockpit telemetry added in e4aa3d10.",
        "MP3 per-credential rate limits (429 with Retry-After) must be designed for multi-worker processes without SQLite lock contention and must reconcile with existing extraction-only limits in src/claire/api/extraction_rate_limit.py::check_extraction_rate and mcp_tools.py::mcp_extraction_rate_error.",
        "CL10 (Cowork and claude.ai plugin support) has no design yet and must be designed from scratch against AGENT_CLIENT_COMMON_SPEC.md v0.0.26 (evolved from v0.4.0) after verifying the open desktop and connector observations in CLAUDE_AGENT_CLIENT_DESIGN.md Section 10.1 (T17, T20-T26).",
    ),
)


@dataclass(frozen=True, slots=True)
class UploadLinkSpec:
    """Contract parameters for one single-use CL9 staging upload URL."""

    account_id: int
    personal_kb_id: int
    token_sha256: str
    expires_at: float
    max_bytes: int = DEFAULT_MAX_UPLOAD_BYTES
    ttl_seconds: int = DEFAULT_UPLOAD_LINK_TTL_SECONDS
    filename_hint: str | None = None
    status: UploadLinkStatus = "issued"


@dataclass(frozen=True, slots=True)
class CoworkAdapterProfile:
    """Declarative capability profile for a Cowork or claude.ai surface (CL10)."""

    surface: CoworkSurface
    supports_plugin_skills: bool
    supports_isolated_subagent: bool
    supports_pre_tool_use_hook: bool
    supports_user_config_mcp: bool
    allowed_oauth_scopes: tuple[str, ...]
    expected_tool_prefix: str = ""


@dataclass(frozen=True, slots=True)
class McpRateLimitDecision:
    """Decision record returned by a per-credential MP3 rate limiter."""

    allowed: bool
    bucket: RateLimitBucket
    limit: int
    remaining: int
    retry_after_seconds: int | None = None
    credential_key_hash: str = ""


class UploadLinkIssuer:
    """Sealed issuer and consumer for CL9 one-time file staging upload URLs."""

    def issue_upload_link(
        self,
        *,
        account_id: int,
        personal_kb_id: int,
        credential_token_hash: str,
        ttl_seconds: int = DEFAULT_UPLOAD_LINK_TTL_SECONDS,
        max_bytes: int = DEFAULT_MAX_UPLOAD_BYTES,
        filename_hint: str | None = None,
    ) -> NoReturn:
        """Issue a single-use upload URL bound to one account and personal KB, logging only the URL hash."""
        require_unsealed(SEALED_SPEC, "UploadLinkIssuer.issue_upload_link")

    def consume_upload_link(
        self,
        *,
        raw_upload_token: str,
        payload_bytes: bytes,
        filename: str,
        content_type: str | None = None,
    ) -> NoReturn:
        """Atomically consume a one-time upload URL and stage bytes through the client extraction path."""
        require_unsealed(SEALED_SPEC, "UploadLinkIssuer.consume_upload_link")


class CoworkAdapterContract:
    """Sealed contract resolver for CL10 Cowork and claude.ai plugin adapters."""

    def resolve_adapter_capabilities(
        self,
        *,
        surface: CoworkSurface,
        observed_tool_prefixes: Sequence[str] = (),
        hook_input_keys: Sequence[str] = (),
    ) -> NoReturn:
        """Resolve allowed OAuth scopes, packaging mode, and Layer 1 guard posture for a Cowork or claude.ai surface."""
        require_unsealed(SEALED_SPEC, "CoworkAdapterContract.resolve_adapter_capabilities")


class OAuthLastUsedTracker:
    """Sealed tracker to eliminate synchronous last_used_at write amplification on oauth_tokens."""

    def record_token_use(
        self,
        *,
        token_hash: str,
        client_id: str,
        account_id: int,
        used_at: float,
        tool_name: str | None = None,
    ) -> NoReturn:
        """Buffer and coalesce last_used_at updates for a sha256: OAuth access token."""
        require_unsealed(SEALED_SPEC, "OAuthLastUsedTracker.record_token_use")


class McpCredentialRateLimiter:
    """Sealed multi-worker per-credential rate limiter for MCP HTTP and tool calls (MP3)."""

    def evaluate_request(
        self,
        *,
        credential_token_hash: str,
        account_id: int,
        client_id: str,
        bucket: RateLimitBucket,
        cost: int = 1,
        now: float | None = None,
    ) -> NoReturn:
        """Evaluate whether a credential can perform an MCP operation or must receive 429 with Retry-After."""
        require_unsealed(SEALED_SPEC, "McpCredentialRateLimiter.evaluate_request")


__all__ = [
    "CoworkAdapterContract",
    "CoworkAdapterProfile",
    "CoworkSurface",
    "DEFAULT_MAX_UPLOAD_BYTES",
    "DEFAULT_UPLOAD_LINK_TTL_SECONDS",
    "McpCredentialRateLimiter",
    "McpRateLimitDecision",
    "OAuthLastUsedTracker",
    "RateLimitBucket",
    "SEALED_SPEC",
    "UploadLinkIssuer",
    "UploadLinkSpec",
    "UploadLinkStatus",
]
