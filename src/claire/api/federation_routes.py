"""Route table of the internal federation API (Fedify sidecar design Section 6.2, unit FP1-3).

Paths are under ``federation_internal.INTERNAL_PREFIX``. ``SignedRequestMiddleware`` checks each request before a handler runs. The handlers do not read a ``Principal`` credential.

Phase FP1 has these endpoints: ``config``, ``heartbeat``, ``actors/by-username``, ``actors/{public_id}``, and ``actors/{public_id}/keys``. Unit FP2-2 adds ``inbox-events`` (Section 6.3), ``actors/{public_id}/followers``, and the list of the blocked domains (since contract 1.29: ``server-rules``). Unit FP3-2 adds ``outbox-tasks``, ``outbox-tasks/{id}/ack``, ``objects/{object_public_id}``, and ``actors/{public_id}/outbox`` (Section 9.3). Unit FP4-3 adds ``client-tasks``, ``client-tasks/{id}/ack``, and ``actors/{public_id}/following``. Unit FP4-4 adds ``timeline-events`` and ``timeline-interest`` (FEDERATION_REMOTE_READING_DESIGN.md Section 6). Unit FP4-8 (contract 1.4) adds the inbound interactions with the account: mentions, reactions to own objects, and the automatic notice for a non-public message (Sections 6.2 rule 4 and 6.6). Unit FP4-9Q (contract 1.7) adds quotes (FEP-044f): ``quote`` in the normal form of an object, ``quote_policy`` in the object record, and the routes of ``federation_quote_routes``.

Actor rule (FEDERATION_GO_LIVE_DESIGN.md decisions GD4, GD5, GD7, and GD8): each account with the status ``active`` and a USERNAME is an actor, in each server mode. ``profile_public`` controls only directory listing, ActivityPub ``discoverable``, and search indexing; published KB objects follow knowledge base ``is_public``. All other account states give the same 404. An actor record has no field from ``auth.db``.

Contract 1.29 (FEDERATED_SERVER_MANAGEMENT_DESIGN.md Sections 6, 7, and 14.3) adds the management of the other servers: ``server-rules`` (in place of ``domain-blocks``) with ``server_rules_etag`` in ``config``, the reports of the sidecar ``server-contacts``, ``delivery-results``, and ``delivery-gone``, the record of a contact with each server that sends a verified activity (``inbound_peer_refusal``), and the last check of the availability of the server of a client task.

Request and response models are sealed (``extra="forbid"``, ``strict=True``). The JSON fixtures in ``tests/fixtures/federation_contract/`` are the contract that the Python tests and the sidecar tests share.
"""

from __future__ import annotations

import importlib.metadata
import hashlib
import json
import logging
import os
import re
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Annotated, Any, Literal, cast
from urllib.parse import urlsplit

import html as _html

import nh3
from pydantic import BaseModel, ConfigDict, Field, SerializerFunctionWrapHandler, ValidationError, model_serializer
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import BaseRoute, Route

from ..store import accounts as accounts_store
from ..store import actor_keys
from ..store import auth_db
from ..store import permalinks
from ..core import ids
from ..store import db as dbm
from ..store import document_renditions as renditions_store
from ..store import plus_ones as plus_ones_store
from ..extract.rendition_templates import PRIMARY_RENDITION_TEMPLATE
from ..federation import known_servers
from ..federation import media_proxy
from ..federation import moderation
from ..federation import notes as notes_text
from ..federation import opinions as opinions_mod
from ..federation import portable
from ..federation import private_network
from ..store import client_db
from ..store import federation as federation_store
from ..store import federation_actors as actors_store
from ..store import federation_blocks as blocks_store
from ..store import federation_client as client_store
from ..store import federation_fills as fills_store
from ..store import federation_media as media_records
from ..store import federation_media_uploads as uploads_store
from ..store import federation_profile_media as profile_media_store
from ..store import federation_reports as reports_store
from ..store import federation_notes as notes_store
from ..store import federation_opinions as opinions_store
from ..store import federation_polls as polls_store
from ..store import federation_quotes as quotes_store
from ..store import kb_cases
from ..store import kb_collab
from ..store import translations as translations_store
from ..store.media import MediaStoreError, RangeParseError, get_media_store
from ..store.secrets import get_secret_service
from ..translation import published as published_translations
from ..translation import scripts as translation_scripts
from ..translation.detect import detect_language, normalize_bcp47
from ..i18n import catalog as i18n_catalog
from ..i18n.resolver import resolve_bot_locale
from ..i18n.locales import LocaleCode
from ..notifications import events as notification_events
from . import usercontent
from .collections import parse_collection_query

__all__ = [
    "CONTRACT_VERSION",
    "HEARTBEAT_FILE",
    "INBOX_BODY_LIMIT_BYTES",
    "OUTBOX_LEASE_SECONDS",
    "ActorFeaturedResponse",
    "ActorFeaturedTagsResponse",
    "ActorOutboxResponse",
    "AgentActorRecord",
    "AuthorizeObjectRequest",
    "AuthorizeObjectResponse",
    "FeaturedItem",
    "FeaturedTagItem",
    "KbInboxEventRequest",
    "KbInboxEventResponse",
    "ObjectRecord",
    "OutboxAckRequest",
    "OutboxAckResponse",
    "OutboxTasksResponse",
    "SCRIPTORIUM_ACTOR_ID",
    "ScribeDeliveryRecipient",
    "ScribeDeliveryResponse",
    "ScribeInboundCheckRequest",
    "ScribeInboundCheckResponse",
    "ActorKeysResponse",
    "ActorRecord",
    "ConfigResponse",
    "CONTACT_RECORD_INTERVAL_SECONDS",
    "DeliveryGoneRequest",
    "DeliveryGoneResponse",
    "DeliveryResultsRequest",
    "DeliveryResultsResponse",
    "FollowersResponse",
    "FollowingItem",
    "FollowingResponse",
    "HeartbeatLoops",
    "HeartbeatRequest",
    "HeartbeatResponse",
    "InboxEventRequest",
    "InboxEventResponse",
    "KnowledgeSelfCheck",
    "LoopState",
    "PollData",
    "PollOption",
    "PRIVATE_BLOCKED_REPORT_MAX",
    "PrivateAllowlistRule",
    "PrivateBlockedItem",
    "PrivateBlockedRequest",
    "PrivateBlockedResponse",
    "PublishedTranslation",
    "REPORT_ITEMS_MAX",
    "ReceivedTranslation",
    "SERVER_UNAVAILABLE",
    "ServerContactsRequest",
    "ServerContactsResponse",
    "ServerRulesResponse",
    "SignedSelfCheck",
    "TimelineEventRequest",
    "TimelineEventResponse",
    "TimelineInterestResponse",
    "federation_internal_routes",
    "inbound_peer_refusal",
    "read_heartbeat",
    "software_version",
]

# ``major.minor``. Claire refuses a sidecar that has a different major version.
CONTRACT_VERSION = "1.42"
SOFTWARE_NAME = "claire-bible"
HEARTBEAT_FILE = Path("run") / "federation_heartbeat.json"
SERVER_ACTOR_ID = "server"
SCRIPTORIUM_ACTOR_ID = "scriptorium"
# The largest body of a public inbox request that the sidecar reads (design Section 11 item 4). The sidecar gets the value from ``config``.
INBOX_BODY_LIMIT_BYTES = 1024 * 1024
_MAX_IRI_LENGTH = 2048
# A task that the sidecar took and did not acknowledge is ready again after this time (design Section 9.3 item 4).
OUTBOX_LEASE_SECONDS = 300.0
OUTBOX_TASKS_DEFAULT = 20
OUTBOX_TASKS_MAX = 50
# The largest number of actors of this server that one object can mention in an event (unit FP4-8). The sidecar keeps the first ones.
MENTIONED_MAX = 16
# The mention rate limit counts the items of one remote domain and account in this time (Section 6.6 rule 6).
MENTION_RATE_WINDOW_SECONDS = 3600.0
# The fragment of the ID of an automatic notice: ``{actor}#auto-replies/{digest}``. A reply to such an ID gets no notice (Section 6.2 rule 4).
AUTO_REPLY_FRAGMENT = "#auto-replies/"
# Thread fetch (contract 1.5, unit FP4-6): the number of tasks that one ``context-tasks`` call gives by default, and the largest number of objects in one ``context-objects`` request (the highest ``context_max_items``).
CONTEXT_TASKS_DEFAULT = 2
CONTEXT_OBJECTS_MAX = 1000
# The largest number of items in one report of the sidecar about other servers (contract 1.29: ``server-contacts``, ``delivery-results``).
REPORT_ITEMS_MAX = 200
# The largest number of items in one blocked-subdomain report from the sidecar (contract 1.39).
PRIVATE_BLOCKED_REPORT_MAX = 50
# The largest number of actors in one ``delivery-gone`` report.
GONE_ACTORS_MAX = 10000
# The error code of a task for a server that gets no delivery (FEDERATED_SERVER_MANAGEMENT_DESIGN.md Section 7.3 item 3, decision A8).
SERVER_UNAVAILABLE = "server_unavailable"
# The time of the last contact of a known server has this precision: a verified inbound activity of a server whose last recorded contact is newer makes no write in ``claire.db``. A server that is not known, not verified, or ``unavailable`` is always recorded.
CONTACT_RECORD_INTERVAL_SECONDS = 60.0

_log = logging.getLogger("claire.federation.routes")

_NO_STORE = {"Cache-Control": "no-store"}


class _Sealed(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class SoftwareInfo(_Sealed):
    name: str
    version: str


class Limits(_Sealed):
    inbox_body_bytes: int


class ConfigResponse(_Sealed):
    contract_version: str
    canonical_origin: str
    handle_host: str
    mode: Literal["single", "network"]
    software: SoftwareInfo
    trusted_proxies: list[str]
    # Number of federation actors. NodeInfo shows this number only (design Section 5.1 rule 6). It is 0 when federation is not active.
    federated_actors: int
    # Total published public documents and top-level notes across active federation actors (contract 1.30).
    local_posts: int
    # Total non-deleted reply notes across active federation actors (contract 1.30).
    local_comments: int
    limits: Limits
    # Entity tag of the ``server-rules`` response (contract 1.29). The sidecar reads the lists again when this value changes.
    server_rules_etag: str
    # Development only: the sidecar can read documents of remote servers at private addresses (a test server on the same host or network). True only when the environment is ``development`` and ``CLAIRE_ALLOW_PRIVATE_NETWORKS`` is on; always false in production.
    allow_private_addresses: bool


AnswerParty = Literal["sidecar", "sidecar_other", "claire", "cdn_challenge", "cdn_block", "cdn_error", "intermediary", "none"]
AnswerError = Literal["dns", "tls", "connect", "timeout", "other"]
ProbeProblem = Literal["not_routed", "path_changed", "host_changed", "answer_not_live", "signature_invalid"]
_HeaderText = Annotated[str, Field(min_length=1, max_length=64)]
_ProbePath = Annotated[str, Field(min_length=1, max_length=256)]


class ProbeAnswer(_Sealed):
    """One failed self-check request of the sidecar: what went wrong and which party answered (FEDERATION_GO_LIVE_DESIGN.md Section 5, contract 1.13)."""

    path: _ProbePath
    problem: ProbeProblem
    party: AnswerParty
    status: Annotated[int, Field(ge=100, le=599)] | None
    error: AnswerError | None
    via_cdn: Literal["cloudflare"] | None
    server: _HeaderText | None
    media_type: _HeaderText | None
    mitigation: Annotated[str, Field(min_length=1, max_length=32)] | None
    # The path with the query (problem ``path_changed``) or the Host (problem ``host_changed``) that the sidecar got.
    received: _ProbePath | None


class SelfCheck(_Sealed):
    """Result of the public self-check of the sidecar (design Section 12, GF6). ``ok`` is ``None`` before the first check."""

    ok: bool | None
    checked_at: float | None
    answer: ProbeAnswer | None


class SignedSelfCheck(_Sealed):
    """Result of one signed POST self-check of the sidecar (KNOWLEDGE_FEDERATION_DESIGN.md Section 14.1.4, GF9)."""

    result: Literal["ok", "failed"] | None
    answer: ProbeAnswer | None


class SignedSelfChecks(_Sealed):
    """One signed POST for each signature form of a delivery (FEDERATION_GO_LIVE_DESIGN.md Section 6)."""

    draft_cavage: SignedSelfCheck
    rfc9421: SignedSelfCheck


class KnowledgeSelfCheck(_Sealed):
    """Result of the knowledge federation self-check of the sidecar (KNOWLEDGE_FEDERATION_DESIGN.md Section 14.1.4, GF8 and GF9)."""

    checked_at: float | None
    failed_paths: Annotated[list[Annotated[str, Field(min_length=1, max_length=128)]], Field(max_length=16)] | None
    answers: Annotated[list[ProbeAnswer], Field(max_length=8)]
    signed: SignedSelfChecks


class PublicHostAddress(_Sealed):
    address: Annotated[str, Field(min_length=2, max_length=64)]
    # The JSON name is ``class``.
    address_class: Literal["loopback", "private", "global"] = Field(alias="class")


class PublicHost(_Sealed):
    """The addresses that the host of the public origin has for the sidecar process (FEDERATION_GO_LIVE_DESIGN.md Section 7.1, GF18)."""

    host: Annotated[str, Field(max_length=255)]
    addresses: Annotated[list[PublicHostAddress], Field(max_length=16)]
    error: Literal["dns"] | None


class TrafficInboundVerified(_Sealed):
    count: int = Field(ge=0)
    hosts: int = Field(ge=0)
    last_at: float | None


class TrafficInboundRejected(_Sealed):
    count: int = Field(ge=0)
    last_at: float | None


class TrafficDeliveryFailures(_Sealed):
    dns: int = Field(ge=0)
    tls: int = Field(ge=0)
    timeout: int = Field(ge=0)
    http_4xx: int = Field(ge=0)
    http_5xx: int = Field(ge=0)
    other: int = Field(ge=0)


class TrafficDeliveries(_Sealed):
    succeeded: int = Field(ge=0)
    failed: TrafficDeliveryFailures
    last_success_at: float | None


class Traffic(_Sealed):
    """Requests of other servers and deliveries to them, from the memory of the sidecar process (FEDERATION_GO_LIVE_DESIGN.md Section 9.1, GF19 and GF20)."""

    window_seconds: int = Field(ge=1)
    inbound_verified: TrafficInboundVerified
    inbound_rejected: TrafficInboundRejected
    deliveries: TrafficDeliveries


class LoopState(_Sealed):
    """Progress and last error of one background loop of the sidecar (KNOWLEDGE_FEDERATION_DESIGN.md Section 14.1.4, GF11)."""

    running: bool
    progress_at: float | None
    error: Annotated[str, Field(pattern=r"^[a-z0-9_]{1,64}$")] | None
    error_at: float | None


class HeartbeatLoops(_Sealed):
    """State of the two knowledge federation loops of the sidecar (GF11)."""

    knowledge_reads: LoopState
    knowledge_exchange: LoopState


_DiagHost = Annotated[str, Field(min_length=1, max_length=255)]
_DiagType = Annotated[str, Field(min_length=1, max_length=64)]
_DiagAddress = Annotated[str, Field(min_length=1, max_length=512)]
_DiagReason = Annotated[str, Field(pattern=r"^[a-z0-9_:]{1,64}$")]
InboxKind = Literal["shared", "personal", "kb"]
SignatureForm = Literal["draft-cavage", "rfc9421"]


class DeliveryRecord(_Sealed):
    """One outbound inbox POST of the sidecar: one knock of one attempt (contract 1.26). ``status`` is the HTTP status, or ``None`` with ``error`` when no answer came. The addresses are of this server only."""

    at: float
    host: _DiagHost | None
    inbox: Literal["shared", "personal"]
    kind: Literal["account", "knowledge"]
    type: _DiagType | None
    activity_id: _DiagAddress | None
    actor: _DiagAddress | None
    object_id: _DiagAddress | None
    signature: SignatureForm | None
    status: Annotated[int, Field(ge=100, le=599)] | None
    error: Literal["timeout", "dns", "tls", "connect", "not_permitted", "other"] | None
    knock: Literal[1, 2]
    attempt: int = Field(ge=1)


class InboundRejection(_Sealed):
    """One inbound request that failed the signature check of the sidecar (contract 1.26). ``inbox`` is ``None`` for a signed read."""

    at: float
    host: _DiagHost | None
    inbox: InboxKind | None
    type: _DiagType | None
    reason: _DiagReason
    signature: SignatureForm | None


class InboundRejectionCount(_Sealed):
    host: _DiagHost | None
    reason: _DiagReason
    type: _DiagType | None
    count: int = Field(ge=1)
    last_at: float


class InboundDecisionRecord(_Sealed):
    """One verified inbound activity that the sidecar dropped or blocked, or that Claire did not accept (contract 1.26). ``object_id`` is an address of this server only."""

    at: float
    host: _DiagHost | None
    inbox: InboxKind | None
    type: _DiagType | None
    decision: Literal["dropped", "blocked", "rejected", "ignored", "refused", "failed"]
    reason: _DiagReason | None
    recipient: Annotated[str, Field(pattern=r"^[1-9][0-9]{0,18}$")] | None
    object_id: _DiagAddress | None


class Diagnostics(_Sealed):
    """The delivery journal and the inbound records of the sidecar for the last ``window_seconds`` seconds, newest first, from the memory of the sidecar process (contract 1.26)."""

    window_seconds: int = Field(ge=1)
    deliveries: Annotated[list[DeliveryRecord], Field(max_length=500)]
    inbound_rejections: Annotated[list[InboundRejection], Field(max_length=200)]
    inbound_rejected_by: Annotated[list[InboundRejectionCount], Field(max_length=200)]
    inbound_decisions: Annotated[list[InboundDecisionRecord], Field(max_length=200)]


class HeartbeatRequest(_Sealed):
    contract_version: str = Field(pattern=r"^[0-9]{1,4}\.[0-9]{1,4}$")
    sidecar_version: str = Field(min_length=1, max_length=64)
    queue_depth: int = Field(ge=0)
    # The random value of the sidecar process. Each answer of the sidecar has it in the header ``X-Claire-Fedify-Server``.
    marker: str = Field(pattern=r"^[A-Za-z0-9_-]{8,64}$")
    public_host: PublicHost
    self_check: SelfCheck
    knowledge_self_check: KnowledgeSelfCheck
    loops: HeartbeatLoops
    traffic: Traffic
    diagnostics: Diagnostics


class HeartbeatResponse(_Sealed):
    contract_version: str


class ActorMedia(_Sealed):
    """Profile avatar or header image record for Fedify Person emission (contract 1.37)."""

    url: str = Field(min_length=1, max_length=_MAX_IRI_LENGTH)
    media_type: str = Field(min_length=1, max_length=128)
    width: int | None = Field(ge=0)
    height: int | None = Field(ge=0)
    blurhash: str | None = Field(max_length=256)
    digest_multibase: str | None = Field(default=None, max_length=128)


class ActorProfileField(_Sealed):
    """One PropertyValue metadata entry on a local ActorRecord (contract 1.33)."""

    name: str = Field(min_length=1, max_length=128)
    value: str = Field(max_length=512)


class ActorRecord(_Sealed):
    public_id: str
    username: str
    display_name: str
    activated_at: float | None
    updated_at: float
    profile_url: str
    discoverable: bool
    summary: str | None = None
    icon: ActorMedia | None = None
    image: ActorMedia | None = None
    fields: list[ActorProfileField] = Field(default_factory=list, max_length=4)
    indexable: bool = True
    portable_did: str | None = None
    portable_actor_path: str | None = None
    gateways: list[str] = Field(default_factory=list)
    aliases: list[str] = Field(default_factory=list)
    moved_to: str | None = None
    hide_collections: bool = False


class AgentActorRecord(_Sealed):
    """Canonical ActivityPub Service metadata for a registered LLM agent identity."""

    public_id: str
    handle_local: str
    display_name: str
    owner_public_id: str
    owner_username: str
    model_name: str
    client_kind: str
    persona_summary: str
    status: Literal["active", "paused"]
    created_at: float
    updated_at: float
    fields: list[ActorProfileField] = Field(default_factory=list, max_length=6)


class ActorKey(_Sealed):
    alg: Literal["rsa2048", "ed25519", "portable_ed25519"]
    public_jwk: dict[str, str]
    private_jwk: dict[str, str]


class ActorKeysResponse(_Sealed):
    public_id: str
    keys: list[ActorKey]


class InboxActorProfile(_Sealed):
    """Optional actor metadata captured by the sidecar alongside an inbox activity."""

    handle: str | None = Field(default=None, max_length=512)
    name: str | None = Field(default=None, max_length=512)
    actor_type: Literal["Person", "Group", "Service", "Application", "Organization"] | None = None
    url: str | None = Field(default=None, min_length=1, max_length=_MAX_IRI_LENGTH)
    icon: str | None = Field(default=None, min_length=1, max_length=_MAX_IRI_LENGTH)
    image: str | None = Field(default=None, min_length=1, max_length=_MAX_IRI_LENGTH)
    locked: bool | None = None
    indexable: bool | None = None
    gateways: list[str] = Field(default_factory=list, max_length=16)


class InboxActor(_Sealed):
    iri: str = Field(min_length=1, max_length=_MAX_IRI_LENGTH)
    inbox: str = Field(min_length=1, max_length=_MAX_IRI_LENGTH)
    shared_inbox: str | None = Field(min_length=1, max_length=_MAX_IRI_LENGTH)
    profile: InboxActorProfile | None = None


class InboxEventRequest(_Sealed):
    """One inbound activity that the sidecar verified (design Section 6.3).

    ``type`` is the type of the activity. ``object_iri`` is the ID of its object. For an ``Undo``, ``object_type`` is the type of the activity that is undone and ``object_iri`` is the object of that activity. ``recipient_public_id`` is the actor of the inbox that got the activity, or ``None`` for the shared inbox.
    """

    event_id: str = Field(min_length=1, max_length=_MAX_IRI_LENGTH)
    type: str = Field(min_length=1, max_length=64)
    object_type: str | None = Field(min_length=1, max_length=64)
    recipient_public_id: str | None = Field(pattern=r"^(?:[1-9][0-9]{0,18}|scriptorium)$")
    actor: InboxActor
    object_iri: str | None = Field(min_length=1, max_length=_MAX_IRI_LENGTH)
    target_iri: str | None = Field(min_length=1, max_length=_MAX_IRI_LENGTH)
    object_iris: list[Annotated[str, Field(min_length=1, max_length=_MAX_IRI_LENGTH)]] = Field(max_length=32)
    report_content: str | None = Field(max_length=4096)
    vote_option: str | None = Field(default=None, max_length=512)
    verified_by: Literal["http-signature", "ld-signature", "object-integrity-proof"]


class InboxEventResponse(_Sealed):
    decision: Literal["accepted", "rejected", "ignored"]
    # ``accept``: the sidecar sends ``Accept(Follow)``.
    reply: Literal["accept"] | None
    # A code for the log and the telemetry of the sidecar. ``None`` for ``accepted``.
    # ``no_object``: a ``Like``, an ``Announce``, or their ``Undo`` refers to an object path of this server that is not a public object now (unit FP4-8).
    # ``reports_rejected`` (contract 1.29): a ``Flag`` of a domain with the option "reject reports" (FEDERATED_SERVER_MANAGEMENT_DESIGN.md Section 8.4).
    reason: Literal["invalid_actor", "blocked_domain", "not_an_actor", "recipient_mismatch", "unsupported_type", "no_object", "reports_rejected", "scribe_external_disabled", "scribe_terminated"] | None


class FollowerItem(_Sealed):
    id: str
    actor_iri: str
    inbox_iri: str
    shared_inbox_iri: str | None


class FollowersResponse(_Sealed):
    public_id: str
    total: int
    # Newest first.
    items: list[FollowerItem]
    # The ``max_id`` of the next page, or ``None`` when this page is not full.
    next_max_id: str | None


class PurgedServer(_Sealed):
    host: str
    at: float


class PrivateAllowlistRule(_Sealed):
    """One private-network FQDN allowlist rule in ``server-rules`` (contract 1.39)."""

    host: str
    include_subdomains: bool


class ServerRulesResponse(_Sealed):
    """The rules for other servers (contract 1.29, extended in contract 1.39): the answer of ``federation_store.server_rules``. Each list is lowercase ASCII, in the order of the domain. Its entity tag is ``server_rules_etag`` of ``config``; the answer has none."""

    # The domains of the rules with ``suspend``. A rule of a domain also applies to its subdomains.
    suspended: list[str]
    # The hosts that get no delivery (exact hosts).
    unavailable: list[str]
    # The domains of the other rules with the option "reject media files". A rule of a domain also applies to its subdomains.
    reject_media: list[str]
    # The hosts that the admin purged, with the time of the purge (exact hosts).
    purged: list[PurgedServer]
    # Admin-configured private network FQDN allowlist entries (contract 1.39).
    private_allowlist: list[PrivateAllowlistRule]


_ReportHost = Annotated[str, Field(min_length=1, max_length=255)]
# A time of a report, Unix seconds. The limits stop a value that is not a time (the year 2100 is the upper limit).
_ReportTime = Annotated[float, Field(ge=0, le=4102444800.0)]


class PrivateBlockedItem(_Sealed):
    """One deduplicated blocked-subdomain event reported by the sidecar (contract 1.39)."""

    host: _ReportHost
    parent_host: _ReportHost
    context: Literal["fetch", "delivery", "webfinger", "key_fetch"]
    count: int = Field(ge=1, le=100000)
    last_at: _ReportTime


class PrivateBlockedRequest(_Sealed):
    events: Annotated[list[PrivateBlockedItem], Field(min_length=1, max_length=PRIVATE_BLOCKED_REPORT_MAX)]


class PrivateBlockedResponse(_Sealed):
    stored: int
    skipped: int


class ServerContactItem(_Sealed):
    """The sum of the inbound requests of one host that the sidecar refused for one reason (design Section 6.2). ``verified`` true: the signature was valid and a rule refused the request (``blocked_domain``). ``verified`` false: the signature check failed."""

    host: _ReportHost
    reason: _DiagReason
    verified: bool
    count: int = Field(ge=1)
    last_at: _ReportTime


class ServerContactsRequest(_Sealed):
    contacts: Annotated[list[ServerContactItem], Field(min_length=1, max_length=REPORT_ITEMS_MAX)]


class ServerContactsResponse(_Sealed):
    # The number of items that Claire stored.
    stored: int
    # The number of items that Claire did not store: the limit of new servers that are not verified (decision A4), the host of this server, or a host that is not a valid name.
    skipped: int


class DeliveryResultItem(_Sealed):
    """The sum of the delivery attempts to one host since the last report (design Section 7.2). ``last_error`` is the HTTP status as text, or an error class."""

    host: _ReportHost
    succeeded: int = Field(ge=0)
    failed: int = Field(ge=0)
    last_success_at: _ReportTime | None
    last_failure_at: _ReportTime | None
    last_error: Annotated[str, Field(pattern=r"^([1-5][0-9]{2}|dns|tls|timeout|connect|other)$")] | None


class DeliveryResultsRequest(_Sealed):
    results: Annotated[list[DeliveryResultItem], Field(min_length=1, max_length=REPORT_ITEMS_MAX)]


class DeliveryResultsResponse(_Sealed):
    # The number of items that Claire applied. The host of this server and a host that is not a valid name are not applied.
    recorded: int
    # The hosts that this report made ``unavailable``, in the order of the host. The sidecar makes no delivery to them from this moment.
    unavailable: list[str]


class DeliveryGoneRequest(_Sealed):
    """One inbox that Fedify gave up (design Section 7.4). ``reason`` ``http``: the inbox answered with ``status`` (404 or 410). ``circuit-breaker-ttl``: Fedify dropped a held activity after seven days; ``status`` is ``None``."""

    inbox: str = Field(min_length=1, max_length=_MAX_IRI_LENGTH)
    status: Annotated[int, Field(ge=100, le=599)] | None
    reason: Literal["http", "circuit-breaker-ttl"]
    actor_ids: Annotated[list[Annotated[str, Field(min_length=1, max_length=_MAX_IRI_LENGTH)]], Field(max_length=GONE_ACTORS_MAX)]


class DeliveryGoneResponse(_Sealed):
    # The number of follower rows that Claire deleted (``federation_followers`` and ``kf_kb_followers``).
    removed_followers: int


class OutboxTaskItem(_Sealed):
    id: int
    kind: Literal["create", "update", "delete", "update_actor", "delete_actor", "move"]
    # The actor that sends the activity.
    actor_public_id: str
    object_public_id: str | None
    created_at: float
    lease_until: float


class OutboxTasksResponse(_Sealed):
    # Oldest first. Each task has a lease until ``lease_until``.
    tasks: list[OutboxTaskItem]


class OutboxAckRequest(_Sealed):
    # ``handed_off``: the Fedify queue has the activity. ``rejected``: the sidecar cannot make the activity, and a new attempt has no use.
    result: Literal["handed_off", "rejected"]
    error_code: str | None = Field(pattern=r"^[a-z0-9_]{1,64}$")


class OutboxAckResponse(_Sealed):
    id: int
    status: Literal["pending", "handed_off", "rejected"]


class ClientTaskItem(_Sealed):
    """One task of the client outbox (contract 1.35, FEDERATION_REMOTE_READING_DESIGN.md Section 5.2, unit FP4-3 / FNU2b / FNU2d).

    ``follow``: ``target`` is the handle or IRI that the owner gave; the sidecar resolves it and sends ``Follow`` with the ID ``{actor}#follows/{following_id}``. ``undo_follow``: ``target`` is the actor IRI; the sidecar sends ``Undo`` of that ``Follow``. ``reject_follow``: ``target`` is the actor IRI of a removed follower; the sidecar sends ``Reject(Follow)``. ``block``/``unblock``: ``following_id`` carries the block ID for ``#blocks/{following_id}``. ``flag``: ``actor_public_id`` is ``server`` for minimal disclosure, ``object_iris`` carries reported IRIs, and ``content`` carries the optional note. ``vote``: ``actor_public_id`` is the voter, ``target`` is the poll author IRI, ``object_iris`` carries ``[poll_object_iri]``, and ``content`` is the option title.
    """

    id: int
    kind: Literal["follow", "undo_follow", "reject_follow", "block", "unblock", "flag", "vote"]
    actor_public_id: str
    target: str
    following_id: str | None
    object_iris: list[Annotated[str, Field(min_length=1, max_length=_MAX_IRI_LENGTH)]] = Field(max_length=32)
    content: str | None = Field(max_length=4096)
    created_at: float
    lease_until: float


class ClientTasksResponse(_Sealed):
    tasks: list[ClientTaskItem]


class ResolvedActor(_Sealed):
    iri: str = Field(min_length=1, max_length=_MAX_IRI_LENGTH)
    type: Literal["Person", "Group", "Service", "Application", "Organization"]
    inbox: str = Field(min_length=1, max_length=_MAX_IRI_LENGTH)
    shared_inbox: str | None = Field(min_length=1, max_length=_MAX_IRI_LENGTH)
    name: str | None = Field(max_length=512)
    handle: str | None = Field(default=None, max_length=512)
    url: str | None = Field(default=None, min_length=1, max_length=_MAX_IRI_LENGTH)
    icon: str | None = Field(default=None, min_length=1, max_length=_MAX_IRI_LENGTH)
    image: str | None = Field(default=None, min_length=1, max_length=_MAX_IRI_LENGTH)
    locked: bool | None = None
    indexable: bool | None = None
    gateways: list[str] = Field(default_factory=list, max_length=16)


class ClientAckRequest(_Sealed):
    result: Literal["handed_off", "rejected"]
    error_code: str | None = Field(pattern=r"^[a-z0-9_]{1,64}$")
    # The actor of a ``follow`` task that the sidecar resolved. ``None`` for other kinds and for a rejected follow.
    actor: ResolvedActor | None


class FollowingItem(_Sealed):
    id: str
    actor_iri: str


class FollowingResponse(_Sealed):
    public_id: str
    # Accepted follows only.
    total: int
    items: list[FollowingItem]
    next_max_id: str | None


class TimelineActor(_Sealed):
    """The author or the announcer of a remote object. ``handle`` is ``@name@host`` from the actor document, without a WebFinger check."""

    iri: str = Field(min_length=1, max_length=_MAX_IRI_LENGTH)
    name: str | None = Field(max_length=512)
    handle: str | None = Field(max_length=512)
    icon: str | None = Field(default=None, min_length=1, max_length=_MAX_IRI_LENGTH)
    url: str | None = Field(default=None, min_length=1, max_length=_MAX_IRI_LENGTH)
    type: Literal["Person", "Group", "Service", "Application", "Organization"] | None = None
    locked: bool | None = None
    gateways: list[str] = Field(default_factory=list, max_length=16)

    @model_serializer(mode="wrap")
    def _serialize_compact(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        data: dict[str, Any] = handler(self)
        for opt in ("icon", "url", "type", "locked"):
            if data.get(opt) is None:
                data.pop(opt, None)
        return data


class PollOption(_Sealed):
    title: str = Field(min_length=1, max_length=512)
    votes_count: int = Field(ge=0)


class PollData(_Sealed):
    multiple: bool
    options: list[PollOption] = Field(min_length=1, max_length=32)
    voters_count: int | None = Field(default=None, ge=0)
    closed_at: float | None = None
    closed: bool = False


class TimelineAttachment(_Sealed):
    url: str = Field(min_length=1, max_length=_MAX_IRI_LENGTH)
    kind: Literal["image", "video", "audio"] | None = None
    media_type: str | None = Field(max_length=128)
    name: str | None = Field(max_length=4096)
    width: int | None = Field(ge=0)
    height: int | None = Field(ge=0)
    blurhash: str | None = Field(max_length=256)
    poster_url: str | None = Field(default=None, max_length=_MAX_IRI_LENGTH)
    duration: float | None = Field(default=None, ge=0.0)


class PublishedTranslation(_Sealed):
    """One FEP-22cd translation attached to a public ``NoteRecord`` or ``ObjectRecord`` (contract 1.41)."""

    language: str = Field(min_length=2, max_length=64)
    name: str | None = Field(default=None, max_length=4096)
    summary: str | None = Field(default=None, max_length=16384)
    content_html: str = Field(default="", max_length=2 * 1024 * 1024)
    poll_options: list[str] = Field(default_factory=list, max_length=32)
    attachment_names: list[str | None] = Field(default_factory=list, max_length=64)
    translator_iri: str = Field(min_length=1, max_length=_MAX_IRI_LENGTH)
    source_updated: str = Field(min_length=1, max_length=64)
    url: str | None = Field(default=None, max_length=_MAX_IRI_LENGTH)


class ReceivedTranslation(_Sealed):
    """One inbound FEP-22cd or language-map translation on a ``TimelineObject`` (contract 1.41)."""

    language: str = Field(min_length=2, max_length=64)
    origin: Literal["fep22cd", "langmap"]
    translator_iri: str | None = Field(default=None, max_length=_MAX_IRI_LENGTH)
    source_updated: str | None = Field(default=None, max_length=64)
    name: str | None = Field(default=None, max_length=4096)
    summary: str | None = Field(default=None, max_length=16384)
    content_html: str = Field(default="", max_length=2 * 1024 * 1024)
    poll_options: list[str] = Field(default_factory=list, max_length=32)
    attachment_names: list[str | None] = Field(default_factory=list, max_length=64)


class TimelineObject(_Sealed):
    """The normal form of one remote object (FEDERATION_REMOTE_READING_DESIGN.md Section 6.3). The times are Unix seconds, as in the other shapes of this contract. ``content_html`` is the raw HTML of the remote server."""

    object_iri: str = Field(min_length=1, max_length=_MAX_IRI_LENGTH)
    url: str | None = Field(min_length=1, max_length=_MAX_IRI_LENGTH)
    type: Literal["Note", "Article", "Page", "Question"]
    author: TimelineActor
    name: str | None = Field(max_length=4096)
    summary: str | None = Field(max_length=16384)
    sensitive: bool
    # The limit of Section 6.3 is in bytes and gives ``too_large``. This length only stops a body that no inbox request can have.
    content_html: str = Field(max_length=2 * 1024 * 1024)
    language: str | None = Field(max_length=64)
    published_at: float | None
    updated_at: float | None
    attachments: list[TimelineAttachment] = Field(max_length=64)
    context: str | None = Field(min_length=1, max_length=_MAX_IRI_LENGTH)
    in_reply_to: str | None = Field(min_length=1, max_length=_MAX_IRI_LENGTH)
    # Contract 1.7 (unit FP4-9Q): the object that this object quotes (FEP-044f ``quote``, else ``quoteUrl`` with its other keys), or ``None``.
    quote: str | None = Field(min_length=1, max_length=_MAX_IRI_LENGTH)
    # Contract 1.31 (unit FNU2a): remote ``QuoteAuthorization`` verification outcome when ``quote`` is set, else ``None``.
    quote_authorized: bool | None
    # Contract 1.35 (unit FNU2d): Question poll data, or ``None`` for non-poll objects.
    poll: PollData | None = None
    # Contract 1.42: audience visibility (including ``unlisted``) and inbound FEP-22cd / langmap translations.
    visibility: Literal["public", "unlisted", "followers", "direct", "kb"] = "public"
    target_kb_iri: str | None = Field(default=None, max_length=_MAX_IRI_LENGTH)
    direct_recipients: list[Annotated[str, Field(min_length=1, max_length=_MAX_IRI_LENGTH)]] = Field(default_factory=list, max_length=64)
    translations: list[ReceivedTranslation] = Field(default_factory=list, max_length=16)


class TimelineEventRequest(_Sealed):
    """One inbound activity for the timelines of the accounts (Sections 6.1 to 6.5, unit FP4-4).

    ``Create`` and ``Update``: ``object`` is the object of the activity, and its author is ``actor``. ``Announce``: ``object`` is the object that the sidecar fetched, and ``announced_by`` is the profile of ``actor``. ``Delete``: ``object_iri`` is the deleted object. ``Undo``: an ``Undo(Announce)``, and ``object_iri`` is the object of the ``Announce``.

    ``public`` is ``False`` for an object without the public collection in ``to`` or ``cc``. ``public`` is ``None`` for ``Delete`` and ``Undo``. ``parents`` is the reply chain of ``object``, nearest parent first (Section 6.5 rule 2).

    Contract 1.4 (unit FP4-8): ``actor_type`` is the type of ``actor`` (``None`` for a type outside the list). ``mentioned`` has the actors of this server that the object of a ``Create`` mentions (a ``Mention`` tag) or addresses (``to``, ``cc``). ``in_reply_to`` is the reply target of the object; it is also given when ``object`` is ``None``.
    """

    event_id: str = Field(min_length=1, max_length=_MAX_IRI_LENGTH)
    type: Literal["Create", "Update", "Delete", "Announce", "Undo"]
    recipient_public_id: str | None = Field(pattern=r"^(?:[1-9][0-9]{0,18}|scriptorium)$")
    actor: InboxActor
    announced_by: TimelineActor | None
    object_iri: str = Field(min_length=1, max_length=_MAX_IRI_LENGTH)
    public: bool | None
    object: TimelineObject | None
    parents: list[TimelineObject] = Field(max_length=20)
    actor_type: Literal["Person", "Group", "Service", "Application", "Organization"] | None
    mentioned: list[Annotated[str, Field(min_length=1, max_length=_MAX_IRI_LENGTH)]] = Field(max_length=MENTIONED_MAX)
    in_reply_to: str | None = Field(min_length=1, max_length=_MAX_IRI_LENGTH)
    relayed_by_kb_iri: str | None = Field(default=None, min_length=1, max_length=_MAX_IRI_LENGTH)
    verified_by: Literal["http-signature", "ld-signature", "object-integrity-proof"]


class AuthorizeObjectRequest(_Sealed):
    """Authorization check for an ActivityPub object or note GET (contract 1.41)."""

    object_public_id: str = Field(pattern=r"^[1-9][0-9]{0,18}$")
    signer_actor_iri: str | None = Field(default=None, min_length=1, max_length=_MAX_IRI_LENGTH)


class AuthorizeObjectResponse(_Sealed):
    allowed: bool
    public: bool


class ScribeDeliveryRecipient(_Sealed):
    actor_iri: str = Field(min_length=1, max_length=_MAX_IRI_LENGTH)
    inbox_iri: str = Field(min_length=1, max_length=_MAX_IRI_LENGTH)
    shared_inbox_iri: str | None = Field(default=None, min_length=1, max_length=_MAX_IRI_LENGTH)


class ScribeDeliveryResponse(_Sealed):
    kind: Literal["scriptorium_post", "scribe_entry", "not_scribe"]
    federation_scope: Literal["local_only", "external_allowed"]
    scribe_state: Literal["disabled", "active", "terminated", "none"]
    visibility: Literal["public", "unlisted", "followers", "kb"]
    kb_number: str | None = None
    kb_actor_iri: str | None = None
    followers: list[ScribeDeliveryRecipient] = Field(default_factory=list)


class ScribeInboundCheckRequest(_Sealed):
    target_kind: Literal["scriptorium", "agent", "kb", "object"]
    target_id: str = Field(min_length=1, max_length=_MAX_IRI_LENGTH)
    signer_actor_iri: str = Field(min_length=1, max_length=_MAX_IRI_LENGTH)
    activity_type: str = Field(default="Create", min_length=1, max_length=64)


class ScribeInboundCheckResponse(_Sealed):
    allowed: bool
    reason: Literal["scribe_external_disabled", "scribe_terminated", "scribe_disabled", "not_found", "blocked_domain"] | None = None


class KbInboxEventRequest(_Sealed):
    """One non-KF note activity delivered to a local shared KB actor inbox (Decision 2B, contract 1.41)."""

    kb_number: str = Field(pattern=r"^[1-9][0-9]{0,18}$")
    activity_type: Literal["Create", "Update", "Delete"]
    activity_id: str = Field(min_length=1, max_length=_MAX_IRI_LENGTH)
    signer_actor_iri: str = Field(min_length=1, max_length=_MAX_IRI_LENGTH)
    object: TimelineObject | None = None
    deleted_iri: str | None = Field(default=None, min_length=1, max_length=_MAX_IRI_LENGTH)
    verified_oip: bool = False


class KbInboxEventResponse(_Sealed):
    accepted: bool
    reason: Literal["kb_not_found", "invalid_actor", "blocked_domain", "not_member", "invalid_object", "too_large", "scribe_external_disabled", "scribe_terminated"] | None = None
    relay_recipients: list[str] = Field(default_factory=list)


class TimelineNotice(_Sealed):
    """One automatic notice for a non-public message (Section 6.2 rule 4, unit FP4-8). The sidecar sends a ``Note`` of the actor ``actor_public_id`` to the sender of the event only, with ``inReplyTo`` = the object of the event and a ``Mention`` of the sender. ``content`` is HTML that Claire made from a fixed text in ``language`` (the locale of the account)."""

    actor_public_id: str
    content: str
    language: Literal["en", "ko"]


class TimelineEventResponse(_Sealed):
    decision: Literal["accepted", "rejected", "ignored"]
    reason: Literal["invalid_actor", "blocked_domain", "invalid_object", "too_large", "not_public", "not_followed", "no_item", "rate_limited", "scribe_external_disabled", "scribe_terminated"] | None
    # The number of items that the event made, changed, or deleted, for all accounts. The parents are not in this number.
    items: int
    # The automatic notices that the sidecar sends now. Empty for all events except a non-public ``Create`` that mentions or addresses an account.
    notices: list[TimelineNotice]
    # Contract 1.31 (unit FNU2a): local actor public IDs that should forward a reply ``Create`` to followers via ``InboxContext.forwardActivity``.
    forward_actor_public_ids: list[Annotated[str, Field(pattern=r"^[1-9][0-9]{0,18}$")]]


class TimelineInterestResponse(_Sealed):
    """The answer to "does an account that is an actor follow this remote actor". The sidecar asks before it fetches the object of an ``Announce`` or the parents of a reply (RS2, RS4)."""

    followed: bool
    context_fetch: Literal["on", "off"]
    context_depth: int


class ObjectRecord(_Sealed):
    """The canonical form of one published object (design Section 9.1). The sidecar makes the ``Article`` from it."""

    public_id: str
    actor_public_id: str
    type: Literal["Article"]
    # Contract 1.25 (PUBLISH_VIEW_AND_PREVIEW_DESIGN.md PV5): the title of the rendition body, else the title of the document. A withdrawn object (PV7) has the title of a withdrawn publication, a mask in ``summary`` and ``content``, and no ``body_hash`` and no source key; the shape does not change.
    name: str
    # Contract 1.25 (PV2): the abstract as HTML, or ``None`` when the document has no summary: each paragraph with ``&``, ``<``, and ``>`` escaped in ``<p>…</p>``, a single line break as ``<br>`` (``published_abstract_html``). Mastodon shows it under the title of an ``Article``; it does not read ``content`` of an ``Article``.
    summary: str | None
    # HTML after the ``nh3`` allowlist sanitizer.
    content: str
    # Contract 1.27 (FD8 keeps Articles without hashtags): BCP 47 language tags for ``name`` and ``summary``/``content`` (``None`` when unknown).
    name_language: str | None = Field(max_length=64)
    content_language: str | None = Field(max_length=64)
    # The public page of the document, or ``None`` when the document has no share page.
    url: str | None
    published_at: float
    updated_at: float
    # Contract 1.19 (phase E6): the numbers of ``Like`` and ``Announce`` that the object got. The sidecar writes them as ``totalItems`` of ``likes`` and ``shares``.
    likes: int = Field(ge=0)
    shares: int = Field(ge=0)
    # Contract 1.20 (DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md Section 5.5, phase E4b). A document object is also its 대표 정리본; a rendition object has ``rendition_of``, the number of its document object. ``template`` and ``template_version`` are ``None`` for a body without a rendition row; ``body_hash`` is the SHA-256 of the AsciiDoc body; the source key is ``None`` for a document without a source identifier.
    rendition_of: str | None
    template: Literal["standard", "concise", "academic"] | None
    template_version: str | None
    body_hash: str | None = Field(pattern=r"^[0-9a-f]{64}$")
    source_key: str | None = Field(pattern=r"^[0-9a-f]{64}$")
    source_id_version: int | None = Field(ge=1)
    # Contract 1.22 (Section 5.12, phase E9a): the +1 counts of the rendition. The sidecar writes them in ``claire:plusOnes``.
    plus_ones: int = Field(ge=0)
    plus_one_servers: int = Field(ge=0)
    plus_one_score: int = Field(ge=0)
    portable_did: str | None = None
    portable_path: str | None = None
    translations: list[PublishedTranslation] = Field(default_factory=list)


class PortableResolveResponse(_Sealed):
    """Resolution of a FEP-ef61 ``(did, path)`` pair for the sidecar."""

    kind: Literal["actor", "note", "object"]
    public_id: str
    actor_public_id: str


class OutboxItem(_Sealed):
    id: str
    published_at: float
    updated_at: float


class ActorOutboxResponse(_Sealed):
    public_id: str
    total: int
    # Newest first.
    items: list[OutboxItem]
    next_max_id: str | None


class FeaturedItem(_Sealed):
    kind: Literal["object", "note"]
    id: str


class ActorFeaturedResponse(_Sealed):
    """Featured public items of one actor for Fedify ``setFeaturedDispatcher`` (contract 1.30)."""

    public_id: str
    total: int
    items: list[FeaturedItem]


class FeaturedTagItem(_Sealed):
    name: str
    href: str


class ActorFeaturedTagsResponse(_Sealed):
    """Featured hashtags of one actor for Fedify ``setFeaturedTagsDispatcher`` (contract 1.30)."""

    public_id: str
    total: int
    items: list[FeaturedTagItem]


class ContextTaskItem(_Sealed):
    """One thread fetch task (contract 1.5, FEDERATION_REMOTE_READING_DESIGN.md Section 6.5 rule 4, unit FP4-6). The sidecar reads the ``context`` collection of ``object_iri``, or its ``replies`` collections, with requests that the actor ``actor_public_id`` signs. ``max_items`` and ``max_depth`` are ``context_max_items`` and ``context_depth``."""

    id: int
    actor_public_id: str
    object_iri: str
    max_items: int
    max_depth: int
    created_at: float
    lease_until: float


class ContextTasksResponse(_Sealed):
    tasks: list[ContextTaskItem]


class ContextObjectsRequest(_Sealed):
    """Fetched objects of one thread fetch task (Section 6.5 rule 5). Each object is public; the sidecar gives no other object. One task can have more than one request: the body limit of the internal API applies to each one."""

    task_id: int = Field(ge=1)
    objects: list[TimelineObject] = Field(max_length=CONTEXT_OBJECTS_MAX)


class ContextObjectsResponse(_Sealed):
    decision: Literal["accepted", "rejected"]
    reason: Literal["not_an_actor", "context_fetch_off"] | None
    # The number of new items of the account. An object that the account has already is not in this number.
    stored: int
    # The number of objects that Claire did not take: above ``context_max_items``, not permitted (Section 6.2), or without a link to the thread.
    refused: int


def _same_origin(first: str, second: str) -> bool:
    """Return True when both IRIs parse to a non-empty, equal scheme and authority."""
    try:
        a, b = urlsplit(first), urlsplit(second)
    except ValueError:
        return False
    return bool(a.netloc) and (a.scheme.lower(), a.netloc.lower()) == (b.scheme.lower(), b.netloc.lower())


def _remote_host(iri: str, origin: str) -> str | None:
    """Return the normalized host of the address of a remote server, or ``None`` when the address is not permitted.

    The scheme must be ``https``. ``http`` is permitted only when the canonical origin of this server uses ``http`` (development). An address with credentials, or on the origin of this server, is not permitted.
    """
    try:
        parts = urlsplit(iri)
        credentials = parts.username is not None or parts.password is not None
    except ValueError:
        return None
    if parts.scheme != "https" and not (parts.scheme == "http" and origin.startswith("http://")):
        return None
    if credentials or f"{parts.scheme}://{parts.netloc}".lower() == origin.lower():
        return None
    return federation_store.iri_host(iri)


def _event_kind(event: InboxEventRequest) -> Literal["follow", "undo_follow", "delete_actor", "update_actor"] | None:
    """Return the v1 operation of an event, or ``None`` for a type outside the v1 set (design Section 6.3)."""
    if event.type == "Follow":
        return "follow"
    if event.type == "Undo" and event.object_type == "Follow":
        return "undo_follow"
    if event.type == "Delete" and event.object_iri == event.actor.iri:
        return "delete_actor"
    if event.type == "Update" and event.object_iri == event.actor.iri:
        return "update_actor"
    return None


def _reaction_kind(event: InboxEventRequest) -> tuple[Literal["like", "announce"], bool] | None:
    """Return the reaction kind of an event and ``True`` for its ``Undo``, or ``None`` (Section 6.6 rule 3)."""
    kinds: dict[str | None, Literal["like", "announce"]] = {"Like": "like", "Announce": "announce"}
    if event.type in kinds:
        return kinds[event.type], False
    if event.type == "Undo" and event.object_type in kinds:
        return kinds[event.object_type], True
    return None


_SHARED_INBOX = "shared"


def _own_actor_address(conn: Any, iri: str, origin: str) -> str | None:
    """RD30 (FEDERATION_REMOTE_READING_DESIGN.md Section 6.7): the actor of this server that owns the address ``iri`` (the actor address itself or its inbox) when the actor is active, ``"shared"`` for the shared inbox of this server, else ``None``."""
    base = origin.rstrip("/")
    if iri == f"{base}/ap/inbox":
        return _SHARED_INBOX
    if iri in (f"{base}/ap/actors/{SCRIPTORIUM_ACTOR_ID}", f"{base}/ap/actors/{SCRIPTORIUM_ACTOR_ID}/inbox"):
        return f"{base}/ap/actors/{SCRIPTORIUM_ACTOR_ID}"
    if iri.startswith(f"{base}/ap/kb/"):
        tail = iri[len(f"{base}/ap/kb/") :]
        kb_raw = tail[:-6] if tail.endswith("/inbox") else tail
        if kb_raw.isascii() and kb_raw.isdigit() and kb_raw[0] != "0" and len(kb_raw) <= 19:
            kb_row = conn.execute("SELECT 1 FROM knowledge_bases WHERE number=? AND is_personal=0", (int(kb_raw),)).fetchone()
            if kb_row is not None:
                return f"{base}/ap/kb/{kb_raw}"
    number = portable.local_actor_public_id(conn, origin, iri, allow_inbox=True)
    if number is None:
        return None
    row = conn.execute("SELECT 1 FROM accounts WHERE public_id=? AND status='active' AND username IS NOT NULL", (int(number),)).fetchone()
    if row is None:
        ag_row = conn.execute(
            "SELECT a.id FROM agent_identities a JOIN accounts acc ON acc.id=a.owner_account_id WHERE a.public_id=? AND a.status='active' AND acc.status='active' AND acc.username IS NOT NULL",
            (int(number),),
        ).fetchone()
        if ag_row is not None and iri.startswith(f"{base}/ap/actors/"):
            return f"{base}/ap/actors/{number}"
        return None
    if iri.startswith(f"{base}/ap/actors/"):
        return f"{base}/ap/actors/{number}"
    parts = portable.parse_portable_uri(iri)
    if parts is not None:
        actor_path = parts.path[:-6] if parts.path.endswith("/inbox") else parts.path
        return portable.compatible_uri(parts.gateway_origin or base, parts.did, actor_path)
    return None


def _peer_host(conn: Any, iri: str, origin: str, *, actor_iri: str | None = None) -> str | None:
    """The host of an address of a peer actor: an address of another server (``_remote_host``), or since RD30 an address of an actor of this server. An address of this server is accepted only when it is the address of ``actor_iri`` (the actor itself or its inbox) or the shared inbox; another server cannot use an address of this server. ``None`` when the address is not permitted."""
    host = _remote_host(iri, origin)
    if host is not None:
        return host
    owner = _own_actor_address(conn, iri, origin)
    if owner is None or (owner != _SHARED_INBOX and actor_iri is not None and owner != actor_iri):
        return None
    if owner == _SHARED_INBOX and actor_iri is not None and _own_actor_address(conn, actor_iri, origin) in (None, _SHARED_INBOX):
        return None
    return federation_store.iri_host(origin)


def _record_inbound_contact(db_file: Any, host: str, *, blocked: bool, now: float) -> None:
    """Write one verified inbound contact of ``host`` to ``claire.db`` in one short transaction of its own connection. ``blocked``: a rule with ``suspend`` refused the activity (owner decision SD2)."""
    conn = dbm.connect_existing(db_file)
    try:
        if blocked:
            known_servers.note_rejected(conn, host, reason="blocked_domain", verified=True, count=1, now=now)
        else:
            known_servers.note_contact(conn, host, source="remote_activity", now=now, verified=True, inbound=True)
        conn.commit()
    finally:
        conn.close()


def inbound_peer_refusal(conn: Any, db_file: Any, origin: str, actor: InboxActor, *, now: float) -> Literal["invalid_actor", "blocked_domain"] | None:
    """Check the sender of one inbound activity that the sidecar verified, and record the contact with its server. Return the reason of a refusal, or ``None``. This is the one point of the inbox events, the timeline events, and the quote events (FEDERATED_SERVER_MANAGEMENT_DESIGN.md Section 6.1).

    - ``conn`` is a connection of ``claire.db`` that has no open write transaction; a read-only connection is sufficient. ``db_file`` is the path of ``claire.db``.
    - ``invalid_actor``: an address of the actor is not permitted (``_peer_host``). No contact is recorded: the activity names no server.
    - ``blocked_domain``: a rule with ``suspend`` applies to the host of the actor, of its inbox, or of its shared inbox. Claire makes the final check of the rules (Fedify sidecar design Section 11 item 1). The server of the actor becomes a known server with the refusal (source ``remote_rejected``, owner decision SD2).
    - Each other activity is a verified contact: the server of the actor becomes a known server (source ``remote_activity``), the time of its last contact changes, and its state ``unavailable`` ends (Section 7.1 item 4). The later decision for the activity does not change this: the request came from that server with a valid signature.
    - The server is the host of the actor address. This server is not a known server of itself: an actor of this server (RD30) makes no contact.
    - The record is one short transaction of its own connection, and not a part of the transaction of the decision: the timeline events and the quote events change ``client.db`` and only read ``claire.db``, and the write lock of ``claire.db`` must not stay while an activity is processed. ``CONTACT_RECORD_INTERVAL_SECONDS`` gives the precision of the time of the last contact.
    """
    hosts = [_peer_host(conn, address, origin, actor_iri=actor.iri) for address in (actor.iri, actor.inbox, actor.shared_inbox) if address is not None]
    if any(host is None for host in hosts):
        return "invalid_actor"
    server_host = hosts[0]
    assert server_host is not None
    blocked = any(federation_store.blocking_domain(conn, host) is not None for host in hosts if host is not None)
    if server_host != federation_store.iri_host(origin):
        known = known_servers.get_server(conn, server_host)
        recent = known is not None and known.verified_at is not None and known.delivery_unavailable_at is None and known.last_contact_at is not None and now - known.last_contact_at < CONTACT_RECORD_INTERVAL_SECONDS
        if blocked or not recent:
            _record_inbound_contact(db_file, server_host, blocked=blocked, now=now)
    return "blocked_domain" if blocked else None


def _local_object_public_id(origin: str, iri: str | None, *, conn: Any = None, client_conn: Any = None) -> int | None:
    """Return the public ID in a classic or portable object ID of this server, or ``None``."""
    return portable.local_object_public_id(conn, origin, iri, client_conn=client_conn)


def object_too_large(obj: "TimelineObject") -> bool:
    return len(obj.content_html.encode("utf-8")) > client_store.TIMELINE_CONTENT_MAX_BYTES or len(obj.attachments) > client_store.TIMELINE_MAX_ATTACHMENTS


def own_object_author(conn: Any, origin: str, iri: str, *, note_owner: Callable[[int | None], int | None]) -> str | None:
    """The actor of the account of an object of this server (a published document object, a rendition object, a note that is not deleted, or a Scribe/Scriptorium object), or ``None``. ``note_owner`` gives the account of an own note that is not deleted."""
    public_id = _local_object_public_id(origin, iri, conn=conn)
    if public_id is None:
        return None
    owning = federation_store.owning_object(conn, public_id)
    account_id = int(owning[0].account_id) if owning is not None else note_owner(public_id)
    if account_id is None:
        entry = kb_cases.get_timeline_entry_by_public_id(conn, public_id)
        if entry is not None and entry["deleted_at"] is None:
            if entry["author_kind"] == "scriptorium":
                return f"{origin.rstrip('/')}/ap/actors/{SCRIPTORIUM_ACTOR_ID}"
            if entry["author_kind"] == "agent" and entry["author_agent_id"] is not None:
                ag = kb_cases.get_agent_identity(conn, int(entry["author_agent_id"]))
                if ag is not None and ag["status"] in ("active", "paused"):
                    owner = conn.execute("SELECT 1 FROM accounts WHERE id=? AND status='active' AND username IS NOT NULL", (int(ag["owner_account_id"]),)).fetchone()
                    if owner is not None:
                        return f"{origin.rstrip('/')}/ap/actors/{ag['agent_id']}"
                return None
            if entry["author_kind"] == "account" and entry["author_account_id"] is not None:
                account_id = int(entry["author_account_id"])
        else:
            post = kb_cases.get_scriptorium_post_by_object_public_id(conn, public_id)
            if post is not None:
                return f"{origin.rstrip('/')}/ap/actors/{SCRIPTORIUM_ACTOR_ID}"
            return None
    if account_id is None:
        return None
    row = conn.execute("SELECT public_id, portable_did, portable_actor_path FROM accounts WHERE id=? AND status='active' AND username IS NOT NULL", (account_id,)).fetchone()
    if row is None:
        return None
    parts = portable.parse_portable_uri(iri)
    if parts is not None and parts.did != row[1]:
        return None
    if row[1]:
        actor_path = str(row[2]) if row[2] else portable.default_portable_actor_path(int(row[0]))
        return portable.compatible_uri(origin, str(row[1]), actor_path)
    return f"{origin}/ap/actors/{ids.format_public_id(int(row[0]))}"


def object_refusal(conn: Any, origin: str, obj: "TimelineObject", *, note_owner: Callable[[int | None], int | None]) -> Literal["invalid_object", "blocked_domain", "too_large"] | None:
    """The reason why an object cannot be an item, or ``None``. The domain block applies to the author and to the host of the object IRI (Section 6.2 rule 3). Since RD30 an object of this server can be an item, as an object of another server, when it exists here and its author is the author that the object names: no other server can give an object of this server."""
    if obj.object_iri.startswith(f"{origin}/"):
        expected = own_object_author(conn, origin, obj.object_iri, note_owner=note_owner)
        if expected is None:
            return "invalid_object"
        if obj.author.iri != expected:
            parts = portable.parse_portable_uri(expected)
            if parts is None:
                return "invalid_object"
            pid = _local_actor_public_id(origin, expected, conn=conn)
            if pid is None:
                return "invalid_object"
            aliases = portable.actor_iri_aliases(origin, int(pid), portable_did=parts.did, portable_actor_path=parts.path)
            if obj.author.iri not in aliases:
                return "invalid_object"
        return "too_large" if object_too_large(obj) else None
    hosts = [_remote_host(obj.object_iri, origin), _remote_host(obj.author.iri, origin)]
    if any(host is None for host in hosts):
        return "invalid_object"
    if any(federation_store.blocking_domain(conn, host) is not None for host in hosts if host is not None):
        return "blocked_domain"
    return "too_large" if object_too_large(obj) else None


def _unavailable(conn: Any, host: str | None) -> bool:
    """True when ``host`` is a known server that gets no delivery (FEDERATED_SERVER_MANAGEMENT_DESIGN.md Section 7.3). ``unavailable`` is a state of an exact host: a subdomain is a different server. ``host`` is a normalized host, or ``None`` for an address without one."""
    server = None if host is None else known_servers.get_server(conn, host)
    return server is not None and known_servers.availability(server) == "unavailable"


_HANDLE_RE = re.compile(r"(?:acct:)?@?[^@\s/]+@([^@\s/]+)", re.IGNORECASE)


def _actor_address_host(target: str) -> str | None:
    """Return the normalized host of the address of an actor: an IRI, or a handle (``@name@host``, ``name@host``, ``acct:name@host``). ``None`` when the text is not one of them. The sidecar has the same rule (``actorAddressHost``)."""
    handle = _HANDLE_RE.fullmatch(target)
    return federation_store.iri_host(target if handle is None else f"https://{handle.group(1)}")


def _local_follow(origin: str, iri: str | None, *, conn: Any = None) -> tuple[str, int] | None:
    """Return the actor public ID and the follow number of a follow ID of this server (``{origin}/ap/actors/{public_id}#follows/{n}``), or ``None``. An ``Accept`` or a ``Reject`` refers to the follow by this ID (RT1)."""
    if iri is None or "#follows/" not in iri:
        return None
    actor_part, _, number = iri.partition("#follows/")
    public_id = _local_actor_public_id(origin, actor_part, conn=conn)
    if public_id is None or not (number.isascii() and number.isdigit() and number[0] != "0" and len(number) <= 18):
        return None
    return public_id, int(number)


def _local_actor_public_id(origin: str, iri: str | None, *, conn: Any = None) -> str | None:
    """Return the public ID in a classic or portable actor ID of this server, or ``None``."""
    pid = portable.local_actor_public_id(conn, origin, iri)
    return None if pid is None else ids.format_public_id(pid)


def software_version() -> str:
    try:
        return importlib.metadata.version(SOFTWARE_NAME)
    except importlib.metadata.PackageNotFoundError:
        return "unknown"


def read_heartbeat(data_dir: Path | str) -> dict[str, Any] | None:
    """Return the last heartbeat record, or ``None`` when there is no valid record. The readiness check GF2 reads this."""
    try:
        record = json.loads((Path(data_dir) / HEARTBEAT_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return record if isinstance(record, dict) else None


ARTICLE_SUMMARY_MAX_CHARS = 500


def rendition_body_text(document: Any, rendition: Any) -> str:
    """The AsciiDoc body of a rendition: ``documents.detail`` for the 대표 정리본, else the body of its row. Empty when there is none."""
    if rendition is None or rendition.primary:
        return str(document["detail"] or "").strip()
    return str(rendition.detail or "").strip()


def published_abstract_paragraphs(summary: str | None) -> list[str]:
    """The abstract of a published object as a list of plain-text paragraphs: the paragraphs of the summary (``federation_store.summary_paragraphs``: a blank line separates paragraphs, a single line break stays as ``\n``). Empty when there is no summary.

    The visible characters of all paragraphs together are not more than ``ARTICLE_SUMMARY_MAX_CHARS``. A line break in a paragraph counts as one character; a paragraph break counts as none. In the paragraph where the limit falls, the text is cut at the end of a word and gets "…"; the later paragraphs are not in the list.
    """
    paragraphs = federation_store.summary_paragraphs(summary)
    kept: list[str] = []
    remaining = ARTICLE_SUMMARY_MAX_CHARS
    for index, paragraph in enumerate(paragraphs):
        if len(paragraph) <= remaining:
            kept.append(paragraph)
            remaining -= len(paragraph)
            if remaining == 0 and index + 1 < len(paragraphs):
                kept[-1] += "…"
                break
            continue
        cut = paragraph[:remaining]
        end = max(cut.rfind(" "), cut.rfind("\n"))
        kept.append((cut[:end] if end > len(cut) // 2 else cut).rstrip() + "…")
        break
    return kept


def published_abstract_html(paragraphs: list[str]) -> str:
    """HTML of abstract paragraphs (``published_abstract_paragraphs``): each paragraph with ``&``, ``<``, and ``>`` escaped in ``<p>…</p>``, and each single line break as ``<br>``. Empty for an empty list."""
    return "".join("<p>" + "<br>".join(_html.escape(line, quote=False) for line in paragraph.split("\n")) + "</p>" for paragraph in paragraphs)


def _published_object_content(abstract: list[str], title: str, share_url: str | None) -> str:
    """Content of the object of a published document (RD21, FEDERATION_REMOTE_READING_DESIGN.md Section 5.5): the abstract paragraphs (``published_abstract_html``) and then the link to the share page as one paragraph. The body of the document is never in the object.

    A document without a summary gives ``title`` (the ``name`` of the object) as one paragraph. A title longer than ``ARTICLE_SUMMARY_MAX_CHARS`` is cut in the same way as a summary.
    """
    parts = [published_abstract_html(abstract or published_abstract_paragraphs(title))]
    if share_url:
        link = _html.escape(share_url)
        parts.append(f'<p><a href="{link}">{link}</a></p>')
    return "".join(parts)


# The text of a withdrawn object (PUBLISH_VIEW_AND_PREVIEW_DESIGN.md PV7): one paragraph of characters that look like a masked text. It has no part of the document.
WITHDRAWN_MASK_HTML = "<p>▒▒▒▒▒▒▒▒▒▒▒▒ ▒▒▒▒▒▒▒ ▒▒▒▒▒▒▒▒▒▒<br>▒▒▒▒▒ ▒▒▒▒▒▒▒▒ ▒▒▒▒▒▒</p>"


def _withdrawn_locale(conn: Any, obj: Any, *, settings_lang: str | None) -> LocaleCode:
    """Return the resolved locale (``ko`` or ``en``) for a withdrawn object."""
    try:
        owner_locale = accounts_store.AccountStore(conn).get(obj.account_id).locale
    except accounts_store.AccountNotFound:
        owner_locale = None
    return resolve_bot_locale(owner_locale=owner_locale, language_code=None, settings_lang=settings_lang)


def withdrawn_object_text(conn: Any, obj: Any, *, share_url: str | None, settings_lang: str | None) -> tuple[str, str, str]:
    """``name``, ``summary``, and ``content`` of a withdrawn object (PV7). ``name`` is the catalog key ``federation.withdrawn.name`` in the locale of the account, else the server locale (``settings_lang``), else English: the rule of the automatic notice (FEDERATION.md Section 22.5 rule 4). ``summary`` is the mask, and ``content`` is the mask and then the link to the permalink, which stays."""
    name = i18n_catalog.t("federation.withdrawn.name", locale=_withdrawn_locale(conn, obj, settings_lang=settings_lang))
    content = WITHDRAWN_MASK_HTML
    if share_url:
        link = _html.escape(share_url)
        content += f'<p><a href="{link}">{link}</a></p>'
    return name, WITHDRAWN_MASK_HTML, content


def _document_language(document: Any) -> str | None:
    """Return a valid BCP 47 language tag from ``documents.lang`` or ``documents.meta['lang']``, or ``None``."""
    if document is None:
        return None
    keys = document.keys()
    raw = document["lang"] if "lang" in keys else None
    if isinstance(raw, str) and raw.strip():
        normalized = notes_text.normalize_language(raw)
        if normalized is not None:
            return normalized
    raw_meta = document["meta"] if "meta" in keys else None
    if isinstance(raw_meta, str) and raw_meta.strip():
        try:
            parsed = json.loads(raw_meta)
        except ValueError:
            parsed = None
        if isinstance(parsed, dict) and isinstance(parsed.get("lang"), str) and parsed["lang"].strip():
            return notes_text.normalize_language(parsed["lang"])
    return None


def resolve_inbound_ap_language(item: dict[str, Any]) -> dict[str, Any]:
    """Run deterministic language detection only when an inbound AP object omits language (or uses ``und``)."""
    raw_lang = item.get("language")
    if isinstance(raw_lang, str) and raw_lang.strip() and raw_lang.strip().lower() != "und":
        return item
    text_source = str(item.get("content_html") or "") or str(item.get("summary") or "")
    detected = detect_language(text_source, format="html")
    if detected is None:
        return {**item, "language": None} if raw_lang else item
    return {**item, "language": detected}


def _row_lang(document: Any, column: str) -> str | None:
    if document is None or column not in document.keys():
        return None
    raw = document[column]
    return normalize_bcp47(raw) if isinstance(raw, str) and raw.strip() else None


def _verified_text_language(text: str | None, doc_lang: str | None) -> str | None:
    """Verify ``doc_lang`` (or Korean cross-lingual fallback when ``doc_lang`` is already non-empty) against ``text``; return ``None`` when ``doc_lang`` is empty or uncertain."""
    if not doc_lang:
        return None
    plain = re.sub(r"<[^>]+>", " ", text or "").strip()
    if not plain or not translation_scripts.has_letters(plain):
        return doc_lang
    return translation_scripts.first_possible(plain, [doc_lang, "ko"])


def published_text_languages(document: Any, *, body: str | None, summary: str | None, rendition_language: str | None = None) -> tuple[str | None, str | None]:
    """Return ``(name_language, content_language)`` for the text of a published object that is not withdrawn (contract 1.27). ``body`` is the rendition body that gives the title, and ``summary`` is the summary of the object, or ``None`` when the document has none. The function has no I/O: the cards of User Home call it with the document row that they have."""
    doc_lang = _document_language(document)
    summary_lang = _row_lang(document, "summary_lang")
    detail_lang = _row_lang(document, "detail_lang")
    rend_lang = normalize_bcp47(rendition_language) if isinstance(rendition_language, str) and rendition_language.strip() else None
    body_lang = rend_lang or detail_lang
    body_title = renditions_store.body_title(body)
    name_language = body_lang or (_verified_text_language(body_title, doc_lang) if body_title else doc_lang)
    content_language = (summary_lang or _verified_text_language(summary, doc_lang)) if summary is not None else name_language
    return name_language, content_language


def _published_object_languages(conn: Any, obj: Any, *, document: Any, body: str, summary: str | None, settings_lang: str | None, rendition_language: str | None = None) -> tuple[str | None, str | None]:
    """Return ``(name_language, content_language)`` for a published or withdrawn object (contract 1.27)."""
    if obj.withdrawn_at is not None:
        return _withdrawn_locale(conn, obj, settings_lang=settings_lang), None
    return published_text_languages(document, body=body, summary=summary, rendition_language=rendition_language)


def published_object_content_language(conn: Any, obj: Any, *, template: str, summary: str | None, settings_lang: str | None) -> str | None:
    """The language of ``summary`` and ``content`` of ``published_object_text`` for the same object and ``template``: ``content_language`` of ``_published_object_languages``. ``summary`` is the summary that ``published_object_text`` gave. The local timeline items and the opinions view use it for the ``language`` of an item, so that they agree with the object path. ``None`` for a withdrawn object: its mask has no language."""
    document = dbm.get_document_row(conn, obj.document_id, kb_id=obj.kb_id)
    rendition = renditions_store.get_rendition(conn, obj.document_id, obj.kb_id, template)
    body = "" if document is None else rendition_body_text(document, rendition)
    rend_lang = rendition.language if rendition is not None else None
    return _published_object_languages(conn, obj, document=document, body=body, summary=summary, settings_lang=settings_lang, rendition_language=rend_lang)[1]


def published_object_text(conn: Any, obj: Any, *, template: str, share_url: str | None, settings_lang: str | None) -> tuple[str, str | None, str]:
    """``name``, ``summary``, and ``content`` of a published object (PUBLISH_VIEW_AND_PREVIEW_DESIGN.md PV2 and PV5). ``template`` selects the rendition body that gives the title. ``summary`` is the HTML of the abstract paragraphs (``published_abstract_html``), or ``None`` when the document has no summary. The object path, the local timeline items, and the opinions view use this one function, so that they agree with the delivery. A withdrawn object gives the text of ``withdrawn_object_text``; ``settings_lang`` is the server locale (``CLAIRE_LANG``) for its title."""
    if obj.withdrawn_at is not None:
        return withdrawn_object_text(conn, obj, share_url=share_url, settings_lang=settings_lang)
    document = dbm.get_document_row(conn, obj.document_id, kb_id=obj.kb_id)
    rendition = renditions_store.get_rendition(conn, obj.document_id, obj.kb_id, template)
    body = "" if document is None else rendition_body_text(document, rendition)
    name = renditions_store.published_title(None if document is None else document["title"], body)
    abstract = published_abstract_paragraphs(dbm.latest_extraction_summary(conn, obj.document_id, kb_id=obj.kb_id))
    return name, (published_abstract_html(abstract) or None), _published_object_content(abstract, name, share_url)


def _json(model: BaseModel, status: int = 200) -> JSONResponse:
    return JSONResponse(model.model_dump(mode="json"), status_code=status, headers=_NO_STORE)


def _error(status: int, code: str) -> JSONResponse:
    return JSONResponse({"error": code}, status_code=status, headers=_NO_STORE)


def _not_found() -> JSONResponse:
    return _error(404, "not_found")


def allow_private_addresses(settings: Any) -> bool:
    """The value of ``allow_private_addresses`` of the config: the two conditions of the development switch."""
    return str(getattr(settings, "environment", "") or "").strip().lower() == "development" and bool(getattr(settings, "allow_private_networks", False))


def federation_internal_routes(settings: Any, *, now: Callable[[], float] = time.time) -> list[BaseRoute]:
    """Make the route table for ``create_internal_federation_app``."""
    from .federation_collection_routes import StructuredObjectCollectionResponse, collection_internal_routes
    from .federation_fill_routes import fill_internal_routes
    from .federation_opinion_routes import opinion_internal_routes
    from .federation_note_routes import NoteAttachment, NoteMention, NoteRecord, NoteTag, note_internal_routes
    from .federation_quote_routes import quote_internal_routes
    from .knowledge_federation_internal import knowledge_internal_routes
    from .security import WebRuntimeConfig

    data_dir = Path(settings.data_dir)

    def _runtime() -> WebRuntimeConfig:
        return WebRuntimeConfig.from_settings(settings)

    def _open_store() -> accounts_store.AccountStore:
        return accounts_store.AccountStore(dbm.connect_existing(settings.db_file, readonly=True))

    # Federation has no switch and the mode is not a condition: the server actor, the federation of shared knowledge, and the account actors work in each server (FEDERATION_GO_LIVE_DESIGN.md decision GD4; KNOWLEDGE_FEDERATION_DESIGN.md Section 15 rule 5, KD2). ``_is_actor`` is the same rule in the two modes.

    def _is_actor(account: accounts_store.Account | None) -> bool:
        return account is not None and account.status == "active" and bool(account.username)

    def _actor_media(origin: str, item: profile_media_store.ProfileMedia | None) -> ActorMedia | None:
        if item is None:
            return None
        return ActorMedia(url=f"{origin}/media/federation/{item.media_id}", media_type=item.media_type, width=item.width, height=item.height, blurhash=item.blurhash, digest_multibase=item.digest_multibase)

    def _ensure_portable_identity(account: accounts_store.Account) -> accounts_store.Account:
        wconn = dbm.connect_existing(settings.db_file, readonly=True)
        try:
            return portable.ensure_account_portable_identity(wconn, account, data_dir=data_dir, origin=_runtime().public_origin, now=now())
        finally:
            wconn.close()

    def _record(account: accounts_store.Account, media_map: dict[profile_media_store.ProfileSlot, profile_media_store.ProfileMedia] | None = None) -> ActorRecord:
        account = _ensure_portable_identity(account)
        origin = _runtime().public_origin
        norm_origin = origin.rstrip("/")
        gateways = [gw.rstrip("/") for gw in account.portable_gateways if isinstance(gw, str) and gw.strip()]
        if account.portable_did and norm_origin and norm_origin not in gateways:
            gateways = [norm_origin, *gateways]
        resolved = media_map or {}
        return ActorRecord(
            public_id=str(account.public_id),
            username=str(account.username),
            display_name=account.display_name,
            activated_at=account.activated_at,
            updated_at=account.updated_at,
            profile_url=f"{origin}/@{account.username}/",
            discoverable=bool(account.profile_public),
            summary=account.summary or None,
            icon=_actor_media(origin, resolved.get("avatar")),
            image=_actor_media(origin, resolved.get("header")),
            fields=[ActorProfileField(name=f["name"], value=f["value"]) for f in account.profile_fields[:4]],
            indexable=bool(account.indexable),
            portable_did=account.portable_did,
            portable_actor_path=(account.portable_actor_path or portable.default_portable_actor_path(account.public_id)) if account.portable_did else None,
            gateways=gateways,
            aliases=list(account.aliases),
            moved_to=account.moved_to_iri,
            hide_collections=bool(getattr(account, "hide_collections", False)),
        )

    def _own_host() -> str | None:
        """The host of this server. It is not a known server of itself."""
        return federation_store.iri_host(_runtime().public_origin)

    def _find_actor(store: accounts_store.AccountStore, *, username: str | None = None, public_id: str | None = None) -> accounts_store.Account | None:
        if username is not None:
            account = store.find_by_username(username)
        else:
            # A public ID is a positive decimal number without a sign, a space, or a leading zero.
            if not (public_id and public_id.isascii() and public_id.isdigit() and public_id[0] != "0" and len(public_id) <= 19):
                return None
            account = store.find_by_public_id(int(public_id))
        return account if _is_actor(account) else None

    def _parse_actor_id(public_id: str) -> int | None:
        return int(public_id) if public_id and public_id.isascii() and public_id.isdigit() and public_id[0] != "0" and len(public_id) <= 19 else None

    def _find_departing(store: accounts_store.AccountStore, public_id: str) -> accounts_store.Account | None:
        """Return a purged account whose ``delete_actor`` task waits for the sidecar, or ``None``. The sidecar needs the keys and the followers of this account for that one task (design Section 8.1)."""
        number = _parse_actor_id(public_id)
        if number is None:
            return None
        account = store.find_by_public_id(number)
        if account is None or account.status != "purged" or not federation_store.has_pending_delete_actor(store.conn, account.id):
            return None
        return account

    def config(_request: Request) -> Response:
        runtime = _runtime()
        store = _open_store()
        try:
            mode = store.server_mode()
            rules_etag = federation_store.server_rules_etag(store.conn)
            actor_ids = _actor_account_ids(store)
            federated_actors = len(actor_ids)
            local_posts = sum(federation_store.count_objects(store.conn, aid, public_themes_only=True) for aid in actor_ids)
        finally:
            store.conn.close()
        local_comments = 0
        if actor_ids and client_db.client_db_path(settings.db_file).is_file():
            client = _client()
            try:
                placeholders = ",".join("?" * len(actor_ids))
                top_notes = client.execute(f"SELECT COUNT(*) FROM federation_notes WHERE account_id IN ({placeholders}) AND deleted_at IS NULL AND visibility='public' AND in_reply_to_iri IS NULL", tuple(actor_ids)).fetchone()[0]
                reply_notes = client.execute(f"SELECT COUNT(*) FROM federation_notes WHERE account_id IN ({placeholders}) AND deleted_at IS NULL AND visibility='public' AND in_reply_to_iri IS NOT NULL", tuple(actor_ids)).fetchone()[0]
                local_posts += int(top_notes)
                local_comments = int(reply_notes)
            finally:
                client.close()
        return _json(
            ConfigResponse(
                contract_version=CONTRACT_VERSION,
                canonical_origin=runtime.public_origin,
                handle_host=runtime.handle_host,
                mode=mode,
                software=SoftwareInfo(name=SOFTWARE_NAME, version=software_version()),
                trusted_proxies=[str(network) for network in runtime.trusted_proxies],
                federated_actors=federated_actors,
                local_posts=local_posts,
                local_comments=local_comments,
                limits=Limits(inbox_body_bytes=INBOX_BODY_LIMIT_BYTES),
                server_rules_etag=rules_etag,
                allow_private_addresses=allow_private_addresses(settings),
            )
        )

    async def heartbeat(request: Request) -> Response:
        try:
            body = HeartbeatRequest.model_validate_json(await request.body())
        except ValidationError:
            return _error(400, "invalid_request")
        if body.contract_version.split(".")[0] != CONTRACT_VERSION.split(".")[0]:
            return _error(409, "contract_version_mismatch")
        record = {"received_at": now(), **body.model_dump(mode="json", by_alias=True)}
        path = data_dir / HEARTBEAT_FILE
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(path.name + ".tmp")
        temporary.write_text(json.dumps(record), encoding="utf-8")
        os.replace(temporary, path)
        return _json(HeartbeatResponse(contract_version=CONTRACT_VERSION))

    def actor_by_username(request: Request) -> Response:
        store = _open_store()
        try:
            account = _find_actor(store, username=request.path_params["username"])
            media_map = None if account is None else profile_media_store.list_account_profile_media(store.conn, account.id)
        finally:
            store.conn.close()
        return _not_found() if account is None else _json(_record(account, media_map))

    def actor(request: Request) -> Response:
        store = _open_store()
        try:
            # A purged actor is gone (design Section 8.1). This check comes first, the same as for a deleted object.
            number = _parse_actor_id(request.path_params["public_id"])
            tombstone = None if number is None else federation_store.get_tombstone(store.conn, number)
            if tombstone is not None and tombstone.kind == "actor":
                return JSONResponse({"error": "gone", "gone_at": tombstone.gone_at}, status_code=410, headers=_NO_STORE)
            account = _find_actor(store, public_id=request.path_params["public_id"])
            media_map = None if account is None else profile_media_store.list_account_profile_media(store.conn, account.id)
        finally:
            store.conn.close()
        return _not_found() if account is None else _json(_record(account, media_map))

    def _has_scribe_tables(conn: Any) -> bool:
        return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='agent_identities'").fetchone() is not None

    def _parse_kb_actor_target(raw_id: str) -> int | None:
        if not raw_id.startswith("kb:"):
            return None
        return _parse_actor_id(raw_id[3:])

    def _find_agent_actor(
        conn: Any,
        *,
        public_id: str | None = None,
        handle_local: str | None = None,
        include_paused: bool = False,
    ) -> tuple[dict[str, Any], accounts_store.Account] | None:
        if not _has_scribe_tables(conn):
            return None
        ag: dict[str, Any] | None = None
        if handle_local is not None:
            norm = handle_local.strip().lower()
            if norm:
                ag = kb_cases.get_agent_by_handle_local(conn, norm)
        elif public_id is not None:
            num = _parse_actor_id(public_id)
            if num is not None:
                ag = kb_cases.get_agent_by_public_id(conn, num)
        if ag is None:
            return None
        allowed_statuses = ("active", "paused") if include_paused else ("active",)
        if ag["status"] not in allowed_statuses:
            return None
        try:
            owner = accounts_store.AccountStore(conn).get(int(ag["owner_account_id"]))
        except accounts_store.AccountNotFound:
            return None
        if owner.status != "active" or not owner.username:
            return None
        return ag, owner

    def _agent_record(ag: dict[str, Any], owner: accounts_store.Account) -> AgentActorRecord:
        assert owner.username is not None
        fields = [ActorProfileField(name="Owner", value=f"@{owner.username}")]
        if ag["model_name"]:
            fields.append(ActorProfileField(name="Model", value=str(ag["model_name"])))
        if ag["client_kind"]:
            fields.append(ActorProfileField(name="Client", value=str(ag["client_kind"])))
        if ag["persona_summary"]:
            fields.append(ActorProfileField(name="Persona", value=str(ag["persona_summary"])[:512]))
        return AgentActorRecord(
            public_id=str(ag["agent_id"]),
            handle_local=str(ag["handle_local"]),
            display_name=str(ag["display_name"]),
            owner_public_id=str(owner.public_id),
            owner_username=owner.username,
            model_name=str(ag["model_name"]),
            client_kind=str(ag["client_kind"]),
            persona_summary=str(ag["persona_summary"]),
            status="paused" if ag["status"] == "paused" else "active",
            created_at=float(ag["created_at"]),
            updated_at=float(ag["updated_at"]),
            fields=fields,
        )

    def agent_actor(request: Request) -> Response:
        store = _open_store()
        try:
            found = _find_agent_actor(store.conn, public_id=request.path_params["public_id"])
        finally:
            store.conn.close()
        return _not_found() if found is None else _json(_agent_record(*found))

    def agent_actor_by_handle(request: Request) -> Response:
        store = _open_store()
        try:
            found = _find_agent_actor(store.conn, handle_local=request.path_params["handle"])
        finally:
            store.conn.close()
        return _not_found() if found is None else _json(_agent_record(*found))

    def keys(request: Request) -> Response:
        raw_id = request.path_params["public_id"]
        store = _open_store()
        account = None
        agent_key_slot: int | None = None
        try:
            departing = None
            if raw_id == SERVER_ACTOR_ID:
                key_owner: int | None = actor_keys.SERVER_ACTOR_ACCOUNT_ID
            elif raw_id == SCRIPTORIUM_ACTOR_ID:
                key_owner = actor_keys.SCRIPTORIUM_ACTOR_ACCOUNT_ID
            else:
                account = _find_actor(store, public_id=raw_id)
                departing = _find_departing(store, raw_id) if account is None else None
                key_owner = departing.id if departing is not None else None if account is None else account.id
                if key_owner is None:
                    agent_found = _find_agent_actor(store.conn, public_id=raw_id, include_paused=True)
                    if agent_found is not None:
                        agent_key_slot = int(agent_found[0]["key_slot"])
                        key_owner = agent_key_slot
        finally:
            store.conn.close()
        if key_owner is None:
            return _not_found()
        # The first request for an actor generates its keys (design Section 7 item 1). A later request returns the same keys.
        secret_service = get_secret_service(data_dir / "auth" / "master.key")
        auth = auth_db.connect_auth_db(auth_db.auth_db_path(data_dir))
        try:
            if raw_id == SCRIPTORIUM_ACTOR_ID:
                actor_keys.ensure_scriptorium_actor_keys(auth, secret_service, now=now())
                pairs = actor_keys.load_scriptorium_actor_keys(auth, secret_service)
            elif agent_key_slot is not None:
                actor_keys.ensure_agent_actor_keys(auth, agent_key_slot, secret_service, now=now())
                pairs = actor_keys.load_agent_actor_keys(auth, agent_key_slot, secret_service)
            else:
                if departing is None:
                    actor_keys.ensure_actor_keys(auth, key_owner, secret_service, now=now())
                    if key_owner >= 1:
                        did, _created = actor_keys.ensure_portable_key(auth, key_owner, secret_service, now=now())
                        if account is not None and (account.portable_did is None or account.portable_actor_path is None or (bool(_runtime().public_origin) and not account.portable_gateways)):
                            norm_origin = _runtime().public_origin.rstrip("/")
                            wstore = accounts_store.AccountStore(dbm.connect_existing(settings.db_file))
                            try:
                                wstore.set_portable_identity(
                                    account.id,
                                    portable_did=account.portable_did or did,
                                    portable_actor_path=account.portable_actor_path or portable.default_portable_actor_path(account.public_id),
                                    gateways=list(account.portable_gateways) if account.portable_gateways else ([norm_origin] if norm_origin else []),
                                )
                            finally:
                                wstore.conn.close()
                pairs = actor_keys.load_actor_keys(auth, key_owner, secret_service)
        finally:
            auth.close()
        return _json(ActorKeysResponse(public_id=raw_id, keys=[ActorKey(alg=p.alg, public_jwk=p.public_jwk, private_jwk=p.private_jwk) for p in pairs]))

    def _decide(store: accounts_store.AccountStore, origin: str, event: InboxEventRequest) -> InboxEventResponse:
        """Apply one event and return the decision (design Section 6.3). The caller commits."""

        def rejected(reason: Any) -> InboxEventResponse:
            return InboxEventResponse(decision="rejected", reply=None, reason=reason)

        conn = store.conn
        # RD30: an actor of this server is a peer as an actor of another server. The check records the contact with the server of the actor.
        refusal = inbound_peer_refusal(conn, settings.db_file, origin, event.actor, now=now())
        if refusal is not None:
            return rejected(refusal)
        if event.type in ("Accept", "Reject"):
            return _follow_response(store, origin, event)
        if event.type == "Move":
            return _move_event(store, origin, event)
        reaction = _reaction_kind(event)
        if reaction is not None and _local_object_public_id(origin, event.object_iri, conn=store.conn) is not None:
            return _reaction(store, origin, event, *reaction)
        if event.type == "Create" and event.vote_option is not None:
            return _vote_event(store, origin, event)
        if event.type in ("Add", "Remove"):
            if event.object_iri is None:
                return InboxEventResponse(decision="ignored", reply=None, reason="no_object")
            if event.target_iri and _same_origin(event.target_iri, event.actor.iri):
                object_host = _remote_host(event.object_iri, origin)
                if object_host is not None and federation_store.blocking_domain(conn, object_host) is not None:
                    return rejected("blocked_domain")
                return InboxEventResponse(decision="accepted", reply=None, reason=None)
            return InboxEventResponse(decision="ignored", reply=None, reason="unsupported_type")
        kind = _event_kind(event)
        if kind is None:
            if event.type == "Flag":
                actor_host = _peer_host(conn, event.actor.iri, origin)
                if actor_host is not None and federation_store.rejects_reports(conn, actor_host):
                    return rejected("reports_rejected")
                return _flag_event(store, origin, event, actor_host or "")
            return InboxEventResponse(decision="ignored", reply=None, reason="unsupported_type")
        if kind == "delete_actor":
            federation_store.remove_followers_of_actor(conn, event.actor.iri)
            if _has_scribe_tables(conn):
                conn.execute("DELETE FROM scribe_followers WHERE actor_iri=?", (event.actor.iri,))
            # The federation of shared knowledge (KNOWLEDGE_FEDERATION_DESIGN.md Section 12.1 rule 4, CT7, CT19): the contributions of the account stay with the credit "deleted account", its pending contributions go, its offers without an answer are closed, and its grants end.
            from ..collaboration import contributions
            from ..federation.knowledge import grants as kf_grants
            from ..federation.knowledge import offers as kf_offers

            contributions.remote_actor_deleted(conn, event.actor.iri)
            kf_offers.actor_deleted(conn, event.actor.iri, now=now())
            kf_grants.actor_deleted(conn, event.actor.iri, now=now())
            return InboxEventResponse(decision="accepted", reply=None, reason=None)
        if kind == "update_actor":
            federation_store.update_follower_inboxes(conn, event.actor.iri, inbox_iri=event.actor.inbox, shared_inbox_iri=event.actor.shared_inbox, now=now())
            if _has_scribe_tables(conn):
                conn.execute("UPDATE scribe_followers SET inbox_iri=?, shared_inbox_iri=?, updated_at=? WHERE actor_iri=?", (event.actor.inbox, event.actor.shared_inbox, now(), event.actor.iri))
            return InboxEventResponse(decision="accepted", reply=None, reason=None)

        base_origin = origin.rstrip("/")
        if event.object_iri is not None and _has_scribe_tables(conn):
            clean_obj_iri = event.object_iri.rstrip("/")
            if clean_obj_iri == f"{base_origin}/ap/actors/{SCRIPTORIUM_ACTOR_ID}":
                if event.recipient_public_id is not None and event.recipient_public_id != SCRIPTORIUM_ACTOR_ID:
                    return rejected("recipient_mismatch")
                if kind == "follow":
                    kb_cases.upsert_scribe_follower(conn, target_kind="scriptorium", target_id=0, actor_iri=event.actor.iri, inbox_iri=event.actor.inbox, shared_inbox_iri=event.actor.shared_inbox, follow_iri=event.event_id, now=now())
                    return InboxEventResponse(decision="accepted", reply="accept", reason=None)
                kb_cases.remove_scribe_follower(conn, target_kind="scriptorium", target_id=0, actor_iri=event.actor.iri)
                return InboxEventResponse(decision="accepted", reply=None, reason=None)
            if clean_obj_iri.startswith(f"{base_origin}/ap/kb/"):
                kb_raw = clean_obj_iri[len(f"{base_origin}/ap/kb/") :]
                kb_num = _parse_actor_id(kb_raw)
                kb_row = None if kb_num is None else conn.execute("SELECT id, state, scribe_federation_state, scribe_federation_scope FROM knowledge_bases WHERE number=? AND is_personal=0", (kb_num,)).fetchone()
                if kb_row is None:
                    return rejected("not_an_actor")
                if kind == "undo_follow":
                    kb_cases.remove_scribe_follower(conn, target_kind="kb", target_id=int(kb_row["id"]), actor_iri=event.actor.iri)
                    return InboxEventResponse(decision="accepted", reply=None, reason=None)
                s_state = str(kb_row["scribe_federation_state"] or "disabled")
                if s_state == "terminated":
                    return rejected("scribe_terminated")
                if s_state != "active" or str(kb_row["state"] or "active") == "archived":
                    return rejected("not_an_actor")
                if str(kb_row["scribe_federation_scope"] or "local_only") == "local_only" and not _same_origin(event.actor.iri, origin):
                    return rejected("scribe_external_disabled")
                kb_cases.upsert_scribe_follower(conn, target_kind="kb", target_id=int(kb_row["id"]), actor_iri=event.actor.iri, inbox_iri=event.actor.inbox, shared_inbox_iri=event.actor.shared_inbox, follow_iri=event.event_id, now=now())
                return InboxEventResponse(decision="accepted", reply="accept", reason=None)

        target = _local_actor_public_id(origin, event.object_iri, conn=store.conn)
        if target is None:
            return rejected("not_an_actor")
        if event.recipient_public_id is not None and event.recipient_public_id != target:
            return rejected("recipient_mismatch")
        agent_match = _find_agent_actor(conn, public_id=target, include_paused=(kind == "undo_follow"))
        if agent_match is not None:
            ag_row, ag_owner = agent_match
            if kind == "undo_follow":
                kb_cases.remove_scribe_follower(conn, target_kind="agent", target_id=int(ag_row["id"]), actor_iri=event.actor.iri)
                return InboxEventResponse(decision="accepted", reply=None, reason=None)
            if client_db.client_db_path(settings.db_file).exists():
                client = client_db.connect_client_existing(client_db.client_db_path(settings.db_file), readonly=True)
                try:
                    if blocks_store.is_actor_blocked(client, ag_owner.id, event.actor.iri):
                        return InboxEventResponse(decision="ignored", reply=None, reason="not_an_actor")
                finally:
                    client.close()
            allowed_kbs = ag_row.get("allowed_kb_numbers")
            if allowed_kbs is not None and not _same_origin(event.actor.iri, origin):
                ext_allowed = False
                for kb_num_str in allowed_kbs:
                    kb_num_val = _parse_actor_id(str(kb_num_str))
                    if kb_num_val is not None:
                        krow = conn.execute("SELECT scribe_federation_state, scribe_federation_scope FROM knowledge_bases WHERE number=? AND is_personal=0", (kb_num_val,)).fetchone()
                        if krow is not None and str(krow["scribe_federation_state"] or "disabled") == "active" and str(krow["scribe_federation_scope"] or "local_only") == "external_allowed":
                            ext_allowed = True
                            break
                if not ext_allowed:
                    return rejected("scribe_external_disabled")
            kb_cases.upsert_scribe_follower(conn, target_kind="agent", target_id=int(ag_row["id"]), actor_iri=event.actor.iri, inbox_iri=event.actor.inbox, shared_inbox_iri=event.actor.shared_inbox, follow_iri=event.event_id, now=now())
            return InboxEventResponse(decision="accepted", reply="accept", reason=None)
        if kind == "follow":
            account = _find_actor(store, public_id=target)
            if account is None:
                return rejected("not_an_actor")
            if client_db.client_db_path(settings.db_file).exists():
                client = client_db.connect_client_existing(client_db.client_db_path(settings.db_file), readonly=True)
                try:
                    if blocks_store.is_actor_blocked(client, account.id, event.actor.iri):
                        return InboxEventResponse(decision="ignored", reply=None, reason="not_an_actor")
                finally:
                    client.close()
            # The follower key is (account_id, actor_iri). A repeated ``Follow`` keeps the row and gives the same decision.
            _follower, new_follower = federation_store.upsert_follower(conn, account_id=account.id, actor_iri=event.actor.iri, inbox_iri=event.actor.inbox, shared_inbox_iri=event.actor.shared_inbox, salt=store.id_salt(), now=now())
            if new_follower:
                notification_events.ap_follower(settings.db_file, account_id=account.id, actor_iri=event.actor.iri)
            return InboxEventResponse(decision="accepted", reply="accept", reason=None)
        # ``Undo(Follow)``: a paused account also loses the follower. Pause keeps followers, but it must not keep one that left.
        account = store.find_by_public_id(int(target))
        if account is None:
            return rejected("not_an_actor")
        federation_store.remove_follower(conn, account.id, event.actor.iri)
        return InboxEventResponse(decision="accepted", reply=None, reason=None)

    def _move_event(store: accounts_store.AccountStore, origin: str, event: InboxEventRequest) -> InboxEventResponse:
        """Apply a verified inbound ActivityPub Move to local followers and followings."""
        if event.object_iri is None or event.target_iri is None:
            return InboxEventResponse(decision="ignored", reply=None, reason="no_object")
        conn = store.conn
        if portable.local_actor_public_id(conn, origin, event.target_iri) is None:
            target_host = _remote_host(event.target_iri, origin)
            if target_host is None:
                return InboxEventResponse(decision="rejected", reply=None, reason="invalid_actor")
            if federation_store.blocking_domain(conn, target_host) is not None:
                return InboxEventResponse(decision="rejected", reply=None, reason="blocked_domain")
        when = now()
        federation_store.migrate_follower_actor(conn, old_actor_iri=event.object_iri, new_actor_iri=event.target_iri, now=when)
        if client_db.client_db_path(settings.db_file).is_file():
            actor_ids = _actor_account_ids(store)
            client = client_db.connect_client_existing(client_db.client_db_path(settings.db_file))
            try:
                client_store.migrate_following_actor(
                    client,
                    old_actor_iri=event.object_iri,
                    new_actor_iri=event.target_iri,
                    actor_account_ids=actor_ids,
                    is_blocked=lambda aid, iri: blocks_store.is_actor_blocked(client, aid, iri),
                    now=when,
                )
                if _has_remote_actors_table(client):
                    actors_store.delete_remote_actor(client, event.object_iri)
                    if event.actor.iri != event.object_iri and event.actor.iri == event.target_iri:
                        _upsert_inbox_actor(client, event.actor, now_ts=when)
                client.commit()
            finally:
                client.close()
        return InboxEventResponse(decision="accepted", reply=None, reason=None)

    def _vote_event(store: accounts_store.AccountStore, origin: str, event: InboxEventRequest) -> InboxEventResponse:
        """Record an inbound poll vote on a local Question note and trigger a coalesced update broadcast."""
        target_iri = event.target_iri or event.object_iri
        public_id = _local_object_public_id(origin, target_iri, conn=store.conn)
        if public_id is None and target_iri is not None and client_db.client_db_path(settings.db_file).exists():
            vote_client = _client()
            try:
                public_id = _local_object_public_id(origin, target_iri, conn=store.conn, client_conn=vote_client)
            finally:
                vote_client.close()
        if public_id is None or target_iri is None or event.vote_option is None or not client_db.client_db_path(settings.db_file).exists():
            return InboxEventResponse(decision="ignored", reply=None, reason="no_object")
        client = client_db.connect_client_existing(client_db.client_db_path(settings.db_file))
        try:
            note = notes_store.get_note(client, public_id)
            if note is None or note.deleted_at is not None or note.poll is None or note.account_id not in _actor_account_ids(store):
                return InboxEventResponse(decision="ignored", reply=None, reason="no_object")
            if blocks_store.is_actor_blocked(client, note.account_id, event.actor.iri):
                return InboxEventResponse(decision="ignored", reply=None, reason="not_an_actor")
            outcome = polls_store.record_inbound_poll_vote(client, note=note, object_iri=target_iri, voter_iri=event.actor.iri, option_title=event.vote_option, activity_iri=event.object_iri, now=now())
            if outcome in ("closed", "invalid_option"):
                return InboxEventResponse(decision="ignored", reply=None, reason="no_object")
            client.commit()
        finally:
            client.close()
        return InboxEventResponse(decision="accepted", reply=None, reason=None)

    def _flag_event(store: accounts_store.AccountStore, origin: str, event: InboxEventRequest, actor_host: str) -> InboxEventResponse:
        """Persist an inbound ActivityPub ``Flag`` moderation report in ``claire.db``."""
        conn = store.conn
        raw_iris = list(dict.fromkeys([*(event.object_iris or []), *([event.object_iri] if event.object_iri else [])]))[:32]
        if not raw_iris:
            return InboxEventResponse(decision="ignored", reply=None, reason="no_object")
        for iri in raw_iris:
            host = _remote_host(iri, origin)
            if host is not None and federation_store.blocking_domain(conn, host) is not None:
                return InboxEventResponse(decision="rejected", reply=None, reason="blocked_domain")
        target_actor_iri: str | None = None
        for iri in raw_iris:
            actor_pid = _local_actor_public_id(origin, iri, conn=conn)
            if actor_pid is not None:
                found_actor = store.find_by_public_id(int(actor_pid))
                target_actor_iri = iri if found_actor is None else portable.account_portable_actor_iri(found_actor, origin)
                break
            obj_pid = _local_object_public_id(origin, iri, conn=conn)
            if obj_pid is None and client_db.client_db_path(settings.db_file).exists():
                flag_client = _client()
                try:
                    obj_pid = _local_object_public_id(origin, iri, conn=conn, client_conn=flag_client)
                finally:
                    flag_client.close()
            if obj_pid is None:
                continue
            owning = federation_store.owning_object(conn, obj_pid)
            owner_id = owning[0].account_id if owning is not None else _note_owner(obj_pid)
            if owner_id is not None:
                try:
                    target_actor_iri = portable.account_portable_actor_iri(store.get(owner_id), origin)
                    break
                except accounts_store.AccountNotFound:
                    pass
        if target_actor_iri is None:
            local_iri = next((iri for iri in raw_iris if iri.startswith(f"{origin}/")), None)
            if local_iri is None:
                return InboxEventResponse(decision="ignored", reply=None, reason="no_object")
            target_actor_iri = f"{origin}/ap/actors/{event.recipient_public_id}" if event.recipient_public_id else local_iri
        cleaned_content = "".join(ch if ch == "\n" or ord(ch) >= 32 else " " for ch in (event.report_content or "")).strip()[:4096]
        reports_store.create_report(conn, reporter_actor_iri=event.actor.iri, reporter_host=actor_host, target_actor_iri=target_actor_iri, object_iris=raw_iris, content=cleaned_content, now=now())
        return InboxEventResponse(decision="accepted", reply=None, reason=None)

    def _follow_response(store: accounts_store.AccountStore, origin: str, event: InboxEventRequest) -> InboxEventResponse:
        """``Accept`` or ``Reject`` of a follow of this server (FP4-3). The follow is found by the ID in ``object_iri`` (RT1: the sidecar does not fetch the object). An answer to another activity is ignored."""
        ignored = InboxEventResponse(decision="ignored", reply=None, reason="unsupported_type")
        local = _local_follow(origin, event.object_iri, conn=store.conn)
        if local is None:
            return ignored
        public_id, following_id = local
        account = store.find_by_public_id(int(public_id))
        if account is None:
            return InboxEventResponse(decision="rejected", reply=None, reason="not_an_actor")
        client = client_db.connect_client_existing(client_db.client_db_path(settings.db_file))
        try:
            found = client_store.following_for_response(client, account.id, following_id, event.actor.iri)
            if found is None:
                return ignored
            answer_state = "accepted" if event.type == "Accept" else "rejected"
            client_store.set_following_state(client, found.id, answer_state, now=now())
            # The fill of recent posts of the actor (DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md Section 5.13 rule 1): one for each follow that becomes accepted.
            if answer_state == "accepted" and found.state != "accepted":
                fills_store.request_fill(client, account.id, event.actor.iri, followed=set(client_store.accepted_following_iris(client, account.id)), retention_days=int(client_store.get_reading_settings(store.conn)["retention_days"]), now=now())
            _upsert_inbox_actor(client, event.actor, now_ts=now())
            client.commit()
            if found.state != answer_state:
                if event.type == "Accept":
                    if event.actor.profile is not None and event.actor.profile.locked is not None:
                        is_locked = bool(event.actor.profile.locked)
                    elif _has_remote_actors_table(client):
                        cached_actor = actors_store.get_remote_actor(client, event.actor.iri)
                        is_locked = bool(cached_actor.locked) if cached_actor is not None else False
                    else:
                        is_locked = False
                    # Only manual-approval accounts notify when they approve a follow request.
                    if is_locked:
                        notification_events.ap_follow_answered(settings.db_file, account_id=account.id, actor_iri=event.actor.iri, accepted=True, approved=True)
                else:
                    notification_events.ap_follow_answered(settings.db_file, account_id=account.id, actor_iri=event.actor.iri, accepted=False)
        finally:
            client.close()
        return InboxEventResponse(decision="accepted", reply=None, reason=None)

    def _reaction(store: accounts_store.AccountStore, origin: str, event: InboxEventRequest, kind: Literal["like", "announce"], undo: bool) -> InboxEventResponse:
        """``Like`` or ``Announce`` of an object of an account, or the ``Undo`` of one (Section 6.6 rule 3, unit FP4-8). Claire stores the actor one time for each object and kind; the counter of the object is the number of rows. No item is made.

        A rendition object (DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md Section 5.6 rule 2) is not a post, but a reaction to it is stored as for each object, with its own number: its document object gives the account and the access rules."""
        missing = InboxEventResponse(decision="ignored", reply=None, reason="no_object")
        public_id = _local_object_public_id(origin, event.object_iri, conn=store.conn)
        owning = None if public_id is None else federation_store.owning_object(store.conn, public_id)
        obj = None if owning is None else owning[0]
        if obj is None and public_id is not None:
            # An own note of an account (unit FP4-9): the same counters, in the same number space (RT7).
            return _note_reaction(store, origin, public_id, event, kind, undo)
        if obj is None or public_id is None:
            return missing
        if not undo:
            # A new reaction needs an object that is public now: its account is an actor, its theme is public, and its document is not hidden. An ``Undo`` removes the row in all states.
            theme = store.conn.execute("SELECT is_public FROM knowledge_bases WHERE id=?", (obj.kb_id,)).fetchone()
            document = dbm.get_document_row(store.conn, obj.document_id, kb_id=obj.kb_id)
            try:
                owner = store.get(obj.account_id)
            except accounts_store.AccountNotFound:
                owner = None
            if not _is_actor(owner) or theme is None or not theme["is_public"] or document is None or document["hidden"]:
                return missing
        client = client_db.connect_client_existing(client_db.client_db_path(settings.db_file))
        try:
            if undo:
                client_store.remove_object_reaction(client, object_public_id=int(public_id), kind=kind, actor_iri=event.actor.iri)
            else:
                client_store.add_object_reaction(client, object_public_id=int(public_id), account_id=obj.account_id, kind=kind, actor_iri=event.actor.iri, activity_iri=event.event_id, now=now())
                _upsert_inbox_actor(client, event.actor, now_ts=now())
            client.commit()
        finally:
            client.close()
        return InboxEventResponse(decision="accepted", reply=None, reason=None)

    def _scribe_signer_authorized(conn: Any, origin: str, *, kb_id: int, kb_num: int | None, kb_scope: str, visibility: str, author_kind: str, author_agent_id: int | None, author_account_id: int | None, author_actor_iri: str, mentions: Sequence[Any], signer: str | None) -> bool:
        if visibility in ("public", "unlisted"):
            return True
        if not signer:
            return False
        same_srv = _same_origin(signer, origin)
        if kb_scope == "local_only" and not same_srv:
            return False
        host = _remote_host(signer, origin)
        if host is not None and federation_store.blocking_domain(conn, host) is not None:
            return False
        base = origin.rstrip("/")
        if portable.same_actor_id(signer, author_actor_iri, conn=conn, origin=origin):
            return True
        if portable.same_actor_id(signer, f"{base}/ap/actors/{SCRIPTORIUM_ACTOR_ID}", conn=conn, origin=origin):
            return True
        if kb_num is not None and portable.same_actor_id(signer, f"{base}/ap/kb/{kb_num}", conn=conn, origin=origin):
            return True
        # Active human members and their active agents can read restricted/kb notes for that KB.
        for (member_aid,) in conn.execute("SELECT account_id FROM kb_memberships WHERE kb_id=? AND state='active'", (kb_id,)).fetchall():
            try:
                m_acc = accounts_store.AccountStore(conn).get(int(member_aid))
            except accounts_store.AccountNotFound:
                continue
            if m_acc.status != "active" or not m_acc.username:
                continue
            aliases = portable.actor_iri_aliases(origin, m_acc.public_id, portable_did=m_acc.portable_did, portable_actor_path=m_acc.portable_actor_path, gateways=m_acc.portable_gateways)
            if any(portable.same_actor_id(signer, alias, conn=conn, origin=origin) for alias in aliases):
                return True
            for ag in kb_cases.list_agent_identities(conn, int(member_aid), include_revoked=False):
                if ag["status"] in ("active", "paused") and portable.same_actor_id(signer, f"{base}/ap/actors/{ag['agent_id']}", conn=conn, origin=origin):
                    return True
        when = now()
        if visibility == "kb":
            if kb_num is not None and kb_scope == "external_allowed":
                for (grant_iri,) in conn.execute("SELECT actor_iri FROM kf_grants WHERE kb_number=? AND revoked_at IS NULL AND published_at<=? AND end_time>?", (kb_num, when, when)).fetchall():
                    if portable.same_actor_id(signer, str(grant_iri), conn=conn, origin=origin):
                        return True
            return False
        if visibility == "followers":
            for follower in kb_cases.list_scribe_followers(conn, target_kind="kb", target_id=kb_id):
                if portable.same_actor_id(signer, str(follower["actor_iri"]), conn=conn, origin=origin):
                    return True
            if author_kind == "scriptorium":
                for follower in kb_cases.list_scribe_followers(conn, target_kind="scriptorium", target_id=0):
                    if portable.same_actor_id(signer, str(follower["actor_iri"]), conn=conn, origin=origin):
                        return True
            elif author_kind == "agent" and author_agent_id is not None:
                for follower in kb_cases.list_scribe_followers(conn, target_kind="agent", target_id=int(author_agent_id)):
                    if portable.same_actor_id(signer, str(follower["actor_iri"]), conn=conn, origin=origin):
                        return True
            elif author_kind == "account" and author_account_id is not None:
                for (follower_iri,) in conn.execute("SELECT actor_iri FROM federation_followers WHERE account_id=?", (int(author_account_id),)).fetchall():
                    if portable.same_actor_id(signer, str(follower_iri), conn=conn, origin=origin):
                        return True
            for m in mentions:
                miri = m.get("iri") if isinstance(m, dict) else None
                if miri and portable.same_actor_id(signer, str(miri), conn=conn, origin=origin):
                    return True
            return False
        return False

    def _scribe_reaction(store: accounts_store.AccountStore, origin: str, public_id: int, event: InboxEventRequest, kind: Literal["like", "announce"], undo: bool) -> InboxEventResponse:
        conn = store.conn
        if not _has_scribe_tables(conn):
            return InboxEventResponse(decision="ignored", reply=None, reason="no_object")
        entry = kb_cases.get_timeline_entry_by_public_id(conn, public_id)
        if entry is None:
            post = kb_cases.get_scriptorium_post_by_object_public_id(conn, public_id)
            if post is not None and post["entry_id"] is not None:
                entry = kb_cases.get_timeline_entry(conn, int(post["entry_id"]))
        if entry is None:
            return InboxEventResponse(decision="ignored", reply=None, reason="no_object")
        kb_row = conn.execute(
            "SELECT id, number, state, scribe_federation_state, scribe_note_visibility, scribe_federation_scope FROM knowledge_bases WHERE id=?",
            (int(entry["kb_id"]),),
        ).fetchone()
        if kb_row is None:
            return InboxEventResponse(decision="ignored", reply=None, reason="no_object")
        s_state = str(kb_row["scribe_federation_state"] or "disabled")
        s_scope = str(kb_row["scribe_federation_scope"] or "local_only")
        if s_state == "terminated":
            return InboxEventResponse(decision="rejected", reply=None, reason="scribe_terminated")
        if s_state != "active" or str(kb_row["state"] or "active") == "archived":
            return InboxEventResponse(decision="rejected", reply=None, reason="scribe_external_disabled")
        if s_scope == "local_only" and not _same_origin(event.actor.iri, origin):
            return InboxEventResponse(decision="rejected", reply=None, reason="scribe_external_disabled")
        if not undo:
            if entry["deleted_at"] is not None:
                return InboxEventResponse(decision="ignored", reply=None, reason="no_object")
            if not _scribe_signer_authorized(
                conn,
                origin,
                kb_id=int(kb_row["id"]),
                kb_num=None if kb_row["number"] is None else int(kb_row["number"]),
                kb_scope=s_scope,
                visibility=str(entry["visibility"]),
                author_kind=str(entry["author_kind"]),
                author_agent_id=None if entry["author_agent_id"] is None else int(entry["author_agent_id"]),
                author_account_id=None if entry["author_account_id"] is None else int(entry["author_account_id"]),
                author_actor_iri=str(entry["author_actor_iri"]),
                mentions=entry.get("mentions") or (),
                signer=event.actor.iri,
            ):
                return InboxEventResponse(decision="ignored", reply=None, reason="no_object")
        handle = (event.actor.profile.handle if event.actor.profile else None) or event.actor.iri
        kb_cases.set_reaction(
            conn,
            entry_id=int(entry["id"]),
            kb_id=int(entry["kb_id"]),
            kind=kind,
            actor_iri=event.actor.iri,
            actor_handle=handle,
            active=not undo,
            now=now(),
        )
        return InboxEventResponse(decision="accepted", reply=None, reason=None)

    def _note_reaction(store: accounts_store.AccountStore, origin: str, public_id: int, event: InboxEventRequest, kind: Literal["like", "announce"], undo: bool) -> InboxEventResponse:
        """``Like`` or ``Announce`` of an own note, or the ``Undo`` of one (Section 6.6 rule 3, unit FP4-9, decision GD7). A new reaction needs a note that is not deleted and whose account is an actor."""
        client = client_db.connect_client_existing(client_db.client_db_path(settings.db_file))
        try:
            note = notes_store.get_note(client, public_id)
            if note is None:
                return _scribe_reaction(store, origin, public_id, event, kind, undo)
            if not undo and (note.deleted_at is not None or note.account_id not in _actor_account_ids(store)):
                return InboxEventResponse(decision="ignored", reply=None, reason="no_object")
            if undo:
                client_store.remove_object_reaction(client, object_public_id=public_id, kind=kind, actor_iri=event.actor.iri)
            else:
                client_store.add_object_reaction(client, object_public_id=public_id, account_id=note.account_id, kind=kind, actor_iri=event.actor.iri, activity_iri=event.event_id, now=now())
                _upsert_inbox_actor(client, event.actor, now_ts=now())
            client.commit()
        finally:
            client.close()
        return InboxEventResponse(decision="accepted", reply=None, reason=None)

    def _note_owner(public_id: int | None) -> int | None:
        """The account of an own note that is not deleted, or ``None`` (unit FP4-9)."""
        if public_id is None:
            return None
        client = client_db.connect_client_existing(client_db.client_db_path(settings.db_file), readonly=True)
        try:
            note = notes_store.get_note(client, public_id)
        finally:
            client.close()
        return None if note is None or note.deleted_at is not None else note.account_id

    def _public_note_owner(public_id: int | None) -> int | None:
        """The account of an own public note that is not deleted, or ``None``."""
        if public_id is None:
            return None
        client = client_db.connect_client_existing(client_db.client_db_path(settings.db_file), readonly=True)
        try:
            note = notes_store.get_note(client, public_id)
        finally:
            client.close()
        return None if note is None or note.deleted_at is not None or note.visibility not in ("public", "unlisted") else note.account_id

    async def inbox_event(request: Request) -> Response:
        try:
            event = InboxEventRequest.model_validate_json(await request.body())
        except ValidationError:
            return _error(400, "invalid_request")
        origin = _runtime().public_origin

        def _apply() -> InboxEventResponse:
            store = accounts_store.AccountStore(dbm.connect_existing(settings.db_file))
            try:
                # The events of the decision make their notifications after the commit (PWA_NOTIFICATION_DESIGN.md PN2 rule 2).
                with notification_events.after_commit():
                    decision = _decide(store, origin, event)
                    store.conn.commit()
            finally:
                store.conn.close()
            if decision.decision == "accepted" and client_db.client_db_path(settings.db_file).is_file():
                event_kind = _event_kind(event)
                if event_kind in ("follow", "update_actor", "delete_actor"):
                    client = _client()
                    try:
                        if event_kind == "delete_actor":
                            if _has_remote_actors_table(client):
                                actors_store.delete_remote_actor(client, event.actor.iri)
                        else:
                            _upsert_inbox_actor(client, event.actor, now_ts=now())
                        client.commit()
                    finally:
                        client.close()
            return decision

        decision = await run_in_threadpool(_apply)
        _log.info("inbox event %s: %s%s", event.type, decision.decision, "" if decision.reason is None else f" ({decision.reason})")
        return _json(decision)

    def _object_refusal(conn: Any, origin: str, obj: TimelineObject) -> Literal["invalid_object", "blocked_domain", "too_large"] | None:
        return object_refusal(conn, origin, obj, note_owner=_note_owner)

    def _own_object(store: accounts_store.AccountStore, origin: str, account_id: int, iri: str) -> bool:
        """True when ``iri`` is a published object of the account (``{origin}/ap/objects/{public_id}``)."""
        public_id = _local_object_public_id(origin, iri, conn=store.conn)
        if public_id is None:
            return False
        owning = federation_store.owning_object(store.conn, public_id)
        if owning is None:
            # An own note of the account (unit FP4-9).
            return _note_owner(public_id) == account_id
        return owning[0].account_id == account_id

    def _mentioned_accounts(store: accounts_store.AccountStore, origin: str, event: TimelineEventRequest, obj: TimelineObject, actor_ids: list[int]) -> set[int]:
        """The accounts that are actors and that the object mentions, addresses, or answers (a reply to a published object of the account)."""
        found: set[int] = set()
        for iri in event.mentioned:
            public_id = _local_actor_public_id(origin, iri, conn=store.conn)
            account = None if public_id is None else store.find_by_public_id(int(public_id))
            if account is not None:
                found.add(account.id)
        parent_id = _local_object_public_id(origin, obj.in_reply_to, conn=store.conn)
        owning = None if parent_id is None else federation_store.owning_object(store.conn, parent_id)
        if owning is not None:
            found.add(owning[0].account_id)
        elif (note_owner := _note_owner(parent_id)) is not None:
            # A reply to an own note of an account (unit FP4-9).
            found.add(note_owner)
        return found & set(actor_ids)

    def _record_delivered_opinions(store: accounts_store.AccountStore, client: Any, origin: str, obj: TimelineObject, item: dict[str, Any], delivered_at: float) -> int:
        """Record a delivered public post immediately in ``federation_opinions`` when it replies to or quotes an own post."""
        if obj.object_iri.startswith(f"{origin}/"):
            return 0
        reply_targets: list[str] = []
        seen_targets: set[str] = set()
        if obj.in_reply_to:
            direct_id = _local_object_public_id(origin, obj.in_reply_to, conn=store.conn, client_conn=client)
            direct_own = None if direct_id is None else opinions_mod.own_post(store.conn, client, direct_id)
            if direct_own is not None and not blocks_store.is_actor_blocked(client, direct_own[1], obj.author.iri):
                reply_targets.append(obj.in_reply_to)
                seen_targets.add(obj.in_reply_to)
            for (root_iri,) in client.execute("SELECT DISTINCT object_iri FROM federation_opinions WHERE opinion_iri=? AND kind='reply'", (obj.in_reply_to,)).fetchall():
                candidate = str(root_iri)
                if candidate in seen_targets:
                    continue
                root_id = _local_object_public_id(origin, candidate, conn=store.conn, client_conn=client)
                root_own = None if root_id is None else opinions_mod.own_post(store.conn, client, root_id)
                if root_own is not None and not blocks_store.is_actor_blocked(client, root_own[1], obj.author.iri):
                    reply_targets.append(candidate)
                    seen_targets.add(candidate)
        added = 0
        for target_iri in reply_targets:
            added += opinions_store.store_objects(client, target_iri, [item], quoting=set(), delivered={obj.object_iri}, now=delivered_at)
        if obj.quote:
            quote_id = _local_object_public_id(origin, obj.quote, conn=store.conn, client_conn=client)
            quote_own = None if quote_id is None else opinions_mod.own_post(store.conn, client, quote_id)
            if quote_own is not None and not blocks_store.is_actor_blocked(client, quote_own[1], obj.author.iri):
                added += opinions_store.store_objects(client, obj.quote, [item], quoting={obj.object_iri}, delivered={obj.object_iri}, now=delivered_at)
        return added

    def _private_notices(store: accounts_store.AccountStore, client: Any, origin: str, event: TimelineEventRequest) -> list[TimelineNotice]:
        """The automatic notices for a non-public ``Create`` that mentions or addresses accounts (Section 6.2 rule 4). Claire stores the sender and the time only.

        Rules that stop a loop of automatic systems: no notice to a ``Service`` or an ``Application`` (or an actor of an unknown type), and no notice for a reply to an automatic notice of this server. A blocked domain does not come here: the caller refused it. One notice at most for each sender and account in ``auto_reply_hours``.
        """
        if not event.mentioned or event.actor_type not in ("Person", "Group", "Organization"):
            return []
        if event.in_reply_to is not None and AUTO_REPLY_FRAGMENT in event.in_reply_to and _local_actor_public_id(origin, event.in_reply_to.partition("#")[0], conn=store.conn) is not None:
            return []
        window = float(client_store.get_reading_settings(store.conn)["auto_reply_hours"]) * 3600.0
        actor_ids = set(_actor_account_ids(store))
        notices: list[TimelineNotice] = []
        told: list[int] = []
        for iri in dict.fromkeys(event.mentioned):
            public_id = _local_actor_public_id(origin, iri, conn=store.conn)
            account = None if public_id is None else store.find_by_public_id(int(public_id))
            if account is None or account.id not in actor_ids or blocks_store.is_actor_blocked(client, account.id, event.actor.iri):
                continue
            if client_store.record_private_message(client, account_id=account.id, sender_iri=event.actor.iri, now=now(), window_seconds=window):
                locale = resolve_bot_locale(owner_locale=account.locale, language_code=None, settings_lang=getattr(settings, "ui_lang", None))
                text = i18n_catalog.t("federation.auto_reply.text", locale=locale)
                notices.append(TimelineNotice(actor_public_id=str(account.public_id), content=f"<p>{_html.escape(text)}</p>", language=locale))
                # The severity ``limit``: no notification for an account that does not follow the sender (FEDERATED_SERVER_MANAGEMENT_DESIGN.md Section 8.3). The sender gets the automatic notice as each other sender.
                if not moderation.limit_hides(store.conn, client, account_id=account.id, author_iri=event.actor.iri):
                    told.append(account.id)
        if told:
            notification_events.ap_private_message(settings.db_file, account_ids=told, actor_iri=event.actor.iri)
        return notices

    def _timeline_reply_forwards(store: accounts_store.AccountStore, client: Any, origin: str, event: TimelineEventRequest, obj: TimelineObject, actor_ids: list[int]) -> list[str]:
        """Return active local actor public IDs that should forward this public reply ``Create`` to followers (FN7c)."""
        if event.type != "Create" or not obj.in_reply_to or obj.visibility not in ("public", "unlisted"):
            return []

        def _public_local_owner(object_iri: str) -> int | None:
            public_id = _local_object_public_id(origin, object_iri, conn=store.conn, client_conn=client)
            if public_id is None:
                return None
            owning = federation_store.owning_object(store.conn, public_id)
            if owning is not None:
                obj_row, _rend = owning
                theme = store.conn.execute("SELECT is_public FROM knowledge_bases WHERE id=?", (obj_row.kb_id,)).fetchone()
                doc = dbm.get_document_row(store.conn, obj_row.document_id, kb_id=obj_row.kb_id)
                return int(obj_row.account_id) if theme is not None and theme["is_public"] and doc is not None and not doc["hidden"] else None
            return _public_note_owner(public_id)

        targets: set[int] = set()
        direct_owner = _public_local_owner(obj.in_reply_to)
        if direct_owner is not None:
            targets.add(direct_owner)
        for (root_iri,) in client.execute("SELECT DISTINCT object_iri FROM federation_opinions WHERE opinion_iri=? AND kind='reply'", (obj.in_reply_to,)).fetchall():
            root_owner = _public_local_owner(str(root_iri))
            if root_owner is not None:
                targets.add(root_owner)
        active = set(actor_ids)
        forwards: list[str] = []
        for account_id in sorted(targets & active):
            if moderation.limit_hides(store.conn, client, account_id=account_id, author_iri=obj.author.iri):
                continue
            if blocks_store.is_actor_blocked(client, account_id, obj.author.iri) or blocks_store.is_actor_blocked(client, account_id, event.actor.iri):
                continue
            try:
                forward_account = store.get(account_id)
                public_id = str(forward_account.public_id)
            except accounts_store.AccountNotFound:
                continue
            if event.recipient_public_id is not None and public_id != event.recipient_public_id:
                continue
            if event.actor.iri in portable.actor_iri_aliases(origin, forward_account.public_id, portable_did=forward_account.portable_did, portable_actor_path=forward_account.portable_actor_path, gateways=forward_account.portable_gateways):
                continue
            forwards.append(public_id)
        return forwards

    def _sanitize_received_translations(translations: list[ReceivedTranslation]) -> list[dict[str, Any]]:
        cleaned: list[dict[str, Any]] = []
        for tr in translations[:16]:
            if len((tr.content_html or "").encode("utf-8")) > 64 * 1024:
                continue
            cleaned.append(
                {
                    "language": tr.language,
                    "origin": tr.origin,
                    "translator_iri": tr.translator_iri,
                    "source_updated": tr.source_updated,
                    "name": tr.name,
                    "summary": tr.summary,
                    "content_html": usercontent.sanitize_remote_html(tr.content_html or ""),
                    "poll_options": list(tr.poll_options),
                    "attachment_names": list(tr.attachment_names),
                }
            )
        return cleaned

    def _resolve_scribe_target(conn: Any, origin: str, event: TimelineEventRequest) -> tuple[dict[str, Any] | None, dict[str, Any] | None, Any | None]:
        """Return ``(existing_entry, parent_entry, kb_row)`` if this timeline event targets a Scribe timeline."""
        if not _has_scribe_tables(conn):
            return None, None, None
        existing = kb_cases.get_timeline_entry_by_object_iri(conn, event.object_iri)
        if existing is not None:
            kb_row = conn.execute("SELECT id, number, state, scribe_federation_state, scribe_note_visibility, scribe_federation_scope FROM knowledge_bases WHERE id=?", (int(existing["kb_id"]),)).fetchone()
            return existing, None, kb_row
        reply_iri = event.object.in_reply_to if event.object is not None and event.object.in_reply_to else event.in_reply_to
        if event.type == "Create" and reply_iri:
            parent = kb_cases.get_timeline_entry_by_object_iri(conn, reply_iri)
            if parent is None:
                pid = _local_object_public_id(origin, reply_iri, conn=conn)
                if pid is not None:
                    parent = kb_cases.get_timeline_entry_by_public_id(conn, pid)
                    if parent is None:
                        post = kb_cases.get_scriptorium_post_by_object_public_id(conn, pid)
                        if post is not None:
                            kb_row = conn.execute("SELECT id, number, state, scribe_federation_state, scribe_note_visibility, scribe_federation_scope FROM knowledge_bases WHERE id=?", (int(post["kb_id"]),)).fetchone()
                            parent = {
                                "id": None,
                                "kb_id": int(post["kb_id"]),
                                "case_id": post["case_id"],
                                "visibility": str(kb_row["scribe_note_visibility"] or "public") if kb_row is not None else "public",
                                "author_kind": "scriptorium",
                                "author_agent_id": None,
                                "author_account_id": None,
                                "author_actor_iri": f"{origin.rstrip('/')}/ap/actors/{SCRIPTORIUM_ACTOR_ID}",
                                "mentions": [],
                                "deleted_at": None,
                            }
                            return None, parent, kb_row
            if parent is not None and parent["deleted_at"] is None:
                kb_row = conn.execute("SELECT id, number, state, scribe_federation_state, scribe_note_visibility, scribe_federation_scope FROM knowledge_bases WHERE id=?", (int(parent["kb_id"]),)).fetchone()
                return None, parent, kb_row
        return None, None, None

    def _decide_scribe_timeline(store: accounts_store.AccountStore, origin: str, event: TimelineEventRequest, answer: Callable[..., TimelineEventResponse]) -> TimelineEventResponse | None:
        conn = store.conn
        existing, parent, kb_row = _resolve_scribe_target(conn, origin, event)
        if kb_row is None:
            return None
        actor_iri = event.actor.iri
        when = now()
        s_state = str(kb_row["scribe_federation_state"] or "disabled")
        s_scope = str(kb_row["scribe_federation_scope"] or "local_only")
        if s_state == "terminated":
            return answer("rejected", "scribe_terminated")
        if s_state != "active" or str(kb_row["state"] or "active") == "archived":
            return answer("rejected", "scribe_external_disabled")
        if s_scope == "local_only" and not _same_origin(actor_iri, origin):
            return answer("rejected", "scribe_external_disabled")
        if event.type == "Delete":
            if existing is None or existing["deleted_at"] is not None:
                return answer("ignored", "no_item")
            if not portable.same_actor_id(str(existing["author_actor_iri"]), actor_iri, conn=conn, origin=origin):
                return answer("ignored", "no_item")
            wconn = dbm.connect_existing(settings.db_file)
            try:
                changed = kb_cases.soft_delete_timeline_entry(wconn, int(existing["id"]), now=when)
                wconn.commit()
            finally:
                wconn.close()
            return answer("accepted", None, 1 if changed else 0)
        obj = event.object
        if obj is None or obj.object_iri != event.object_iri:
            return answer("rejected", "invalid_object")
        if not portable.same_actor_id(obj.author.iri, actor_iri, conn=conn, origin=origin):
            return answer("rejected", "invalid_object")
        refusal = _object_refusal(conn, origin, obj)
        if refusal is not None:
            return answer("rejected", refusal)
        clean_html = usercontent.sanitize_remote_html(obj.content_html or "")
        plain_text = usercontent.remote_item_text(clean_html) or ""
        clean_summary = (usercontent.remote_item_text(usercontent.sanitize_remote_html(obj.summary)) or None) if obj.summary else None
        if event.type == "Update":
            if existing is None or existing["deleted_at"] is not None:
                return answer("ignored", "no_item")
            if not portable.same_actor_id(str(existing["author_actor_iri"]), actor_iri, conn=conn, origin=origin):
                return answer("ignored", "no_item")
            wconn = dbm.connect_existing(settings.db_file)
            try:
                wconn.execute(
                    "UPDATE scribe_timeline_entries SET content_text=?, content_html=?, summary=?, updated_at=? WHERE id=? AND deleted_at IS NULL",
                    (plain_text, clean_html, clean_summary, when, int(existing["id"])),
                )
                wconn.commit()
            finally:
                wconn.close()
            return answer("accepted", None, 1)
        if event.type != "Create" or parent is None:
            return answer("ignored", "no_item")
        kb_num = None if kb_row["number"] is None else int(kb_row["number"])
        parent_vis = str(parent["visibility"] or "public")
        if parent_vis in ("followers", "kb") and not _scribe_signer_authorized(
            conn,
            origin,
            kb_id=int(kb_row["id"]),
            kb_num=kb_num,
            kb_scope=s_scope,
            visibility=parent_vis,
            author_kind=str(parent["author_kind"]),
            author_agent_id=None if parent["author_agent_id"] is None else int(parent["author_agent_id"]),
            author_account_id=None if parent["author_account_id"] is None else int(parent["author_account_id"]),
            author_actor_iri=str(parent["author_actor_iri"]),
            mentions=parent.get("mentions") or (),
            signer=actor_iri,
        ):
            return answer("ignored", "not_public" if parent_vis == "kb" else "not_followed")
        # Determine local vs remote author metadata.
        author_kind = "remote"
        author_account_id: int | None = None
        author_agent_id: int | None = None
        author_model = ""
        author_persona_tag = ""
        if _same_origin(obj.author.iri, origin):
            if obj.author.iri.rstrip("/") == f"{origin.rstrip('/')}/ap/actors/{SCRIPTORIUM_ACTOR_ID}":
                author_kind = "scriptorium"
                author_persona_tag = "scriptorium"
            else:
                local_pid = _local_actor_public_id(origin, obj.author.iri, conn=conn)
                if local_pid is not None:
                    ag_match = _find_agent_actor(conn, public_id=local_pid)
                    if ag_match is not None:
                        author_kind = "agent"
                        author_agent_id = int(ag_match[0]["id"])
                        author_account_id = ag_match[1].id
                        author_model = str(ag_match[0]["model_name"] or "")
                    else:
                        acc = _find_actor(store, public_id=local_pid)
                        if acc is not None:
                            author_kind = "account"
                            author_account_id = acc.id
        wconn = dbm.connect_existing(settings.db_file)
        try:
            dup = kb_cases.get_timeline_entry_by_object_iri(wconn, obj.object_iri)
            if dup is not None:
                return answer("accepted", None, 0)
            kb_cases.create_timeline_entry(
                wconn,
                kb_id=int(kb_row["id"]),
                case_id=None if parent["case_id"] is None else int(parent["case_id"]),
                parent_entry_id=None if parent["id"] is None else int(parent["id"]),
                in_reply_to_iri=obj.in_reply_to,
                author_kind=author_kind,
                author_account_id=author_account_id,
                author_agent_id=author_agent_id,
                author_actor_iri=obj.author.iri,
                author_handle=(obj.author.handle or obj.author.iri),
                author_display_name=(obj.author.name or obj.author.handle or obj.author.iri),
                author_model=author_model,
                author_persona_tag=author_persona_tag,
                entry_kind="feedback",
                visibility=parent_vis,
                content_text=plain_text,
                content_html=clean_html,
                summary=clean_summary,
                origin=origin,
                object_iri=obj.object_iri,
                now=when,
            )
            wconn.commit()
        finally:
            wconn.close()
        return answer("accepted", None, 1)

    def _decide_timeline(store: accounts_store.AccountStore, client: Any, origin: str, event: TimelineEventRequest) -> TimelineEventResponse:
        """Apply one timeline event to ``client.db`` and return the decision (Sections 6.1 to 6.5 and contract 1.41). The caller commits ``client``."""

        def answer(decision: Any, reason: Any, items: int = 0, notices: list[TimelineNotice] | None = None, forwards: list[str] | None = None) -> TimelineEventResponse:
            return TimelineEventResponse(decision=decision, reason=reason, items=items, notices=notices or [], forward_actor_public_ids=forwards or [])

        conn = store.conn
        when = now()
        refusal = inbound_peer_refusal(conn, settings.db_file, origin, event.actor, now=when)
        if refusal is not None:
            return answer("rejected", refusal)
        scribe_decision = _decide_scribe_timeline(store, origin, event, answer)
        if scribe_decision is not None:
            return scribe_decision
        actor_iri = event.actor.iri
        if event.type == "Delete":
            # Fedify verified that the activity comes from ``actor``. Only the author deletes an item.
            removed = client_store.delete_timeline_items(client, event.object_iri, actor_iri)
            if removed == 0 and event.relayed_by_kb_iri:
                rows = client.execute("SELECT id, target_kb_iri FROM federation_timeline_items WHERE object_iri=? AND visibility='kb'", (event.object_iri,)).fetchall()
                relay_row_ids = [int(r[0]) for r in rows if r[1] and portable.same_actor_id(str(r[1]), event.relayed_by_kb_iri, conn=conn, origin=origin) and portable.same_actor_id(actor_iri, event.relayed_by_kb_iri, conn=conn, origin=origin)]
                if relay_row_ids:
                    placeholders = ",".join("?" * len(relay_row_ids))
                    client.execute(f"DELETE FROM federation_timeline_items WHERE id IN ({placeholders})", tuple(relay_row_ids))
                    removed = len(relay_row_ids)
                    if client.execute("SELECT 1 FROM federation_timeline_items WHERE object_iri=? LIMIT 1", (event.object_iri,)).fetchone() is None:
                        translations_store.delete_remote(client, event.object_iri)
                        translations_store.delete_private_note(client, event.object_iri)
            revoked = quotes_store.revoke_note_quotes(client, event.object_iri, actor_iri, now=when)
            quotes_store.remove_requests_of_object(client, event.object_iri, actor_iri)
            removed += opinions_store.delete_opinion(client, event.object_iri, actor_iri)
            return answer("accepted", None, removed) if removed or revoked else answer("ignored", "no_item")
        if event.type == "Undo":
            removed = client_store.delete_announced_items(client, event.object_iri, actor_iri)
            return answer("accepted", None, removed) if removed else answer("ignored", "no_item")

        obj = event.object
        if event.type == "Announce" and (event.public is not True or (obj is not None and obj.visibility not in ("public", "unlisted"))):
            return answer("ignored", "not_public")
        if obj is None:
            if event.public is not True:
                removed = (client_store.delete_timeline_items(client, event.object_iri, actor_iri) + opinions_store.delete_opinion(client, event.object_iri, actor_iri)) if event.type == "Update" else 0
                return answer("ignored", "not_public", removed)
            return answer("rejected", "invalid_object")
        if obj.object_iri != event.object_iri:
            return answer("rejected", "invalid_object")
        if event.public is True and obj.visibility not in ("public", "unlisted"):
            return answer("rejected", "invalid_object")
        if event.public is False and obj.visibility in ("public", "unlisted"):
            removed = (client_store.delete_timeline_items(client, event.object_iri, actor_iri) + opinions_store.delete_opinion(client, event.object_iri, actor_iri)) if event.type == "Update" else 0
            return answer("ignored", "not_public", removed)

        is_kb_relay = obj.visibility == "kb" and bool(event.relayed_by_kb_iri)
        if is_kb_relay:
            assert event.relayed_by_kb_iri is not None
            if not obj.target_kb_iri or not portable.same_actor_id(obj.target_kb_iri, event.relayed_by_kb_iri, conn=conn, origin=origin) or not portable.same_actor_id(actor_iri, event.relayed_by_kb_iri, conn=conn, origin=origin):
                return answer("rejected", "invalid_object")
        elif event.type != "Announce" and not portable.same_actor_id(obj.author.iri, actor_iri, conn=conn, origin=origin):
            return answer("rejected", "invalid_object")

        refusal = _object_refusal(conn, origin, obj)
        if refusal is not None:
            return answer("rejected", refusal)

        item = resolve_inbound_ap_language(obj.model_dump(mode="json"))
        actor_ids = _actor_account_ids(store)
        blocked_accounts = blocks_store.blocked_account_ids(client, [actor_iri, obj.author.iri], actor_ids)
        is_public = obj.visibility in ("public", "unlisted")

        if is_public:
            eligible_set = set(client_store.accounts_following_actor(client, actor_iri, actor_ids))
            mentioned = _mentioned_accounts(store, origin, event, obj, actor_ids) if event.type == "Create" else set()
            eligible_set |= mentioned
        elif obj.visibility == "followers":
            eligible_set = set(client_store.accounts_following_actor(client, obj.author.iri, actor_ids))
            mentioned = _mentioned_accounts(store, origin, event, obj, actor_ids) if event.type == "Create" else set()
            eligible_set |= mentioned
        elif obj.visibility == "direct":
            mentioned = set()
            eligible_set = set()
            for account_id in actor_ids:
                try:
                    account = store.get(account_id)
                except accounts_store.AccountNotFound:
                    continue
                aliases = portable.actor_iri_aliases(origin, account.public_id, portable_did=account.portable_did, portable_actor_path=account.portable_actor_path, gateways=account.portable_gateways)
                if any(portable.same_actor_id(r, alias, conn=conn, origin=origin) for r in obj.direct_recipients for alias in aliases):
                    eligible_set.add(account_id)
        else:  # obj.visibility == "kb"
            mentioned = set()
            eligible_set = set()
            if obj.target_kb_iri and (is_kb_relay or portable.same_actor_id(obj.author.iri, obj.target_kb_iri, conn=conn, origin=origin)):
                grant_rows = conn.execute("SELECT DISTINCT account_id, kb_iri FROM kf_received_grants WHERE revoked_at IS NULL AND published_at<=? AND end_time>?", (when, when)).fetchall()
                for row in grant_rows:
                    aid = int(row["account_id"])
                    if aid in actor_ids and portable.same_actor_id(str(row["kb_iri"]), obj.target_kb_iri, conn=conn, origin=origin):
                        eligible_set.add(aid)

        accounts = [account_id for account_id in sorted(eligible_set - blocked_accounts) if not moderation.limit_hides(conn, client, account_id=account_id, author_iri=obj.author.iri)]

        sanitized_translations = _sanitize_received_translations(obj.translations)

        if event.type == "Update":
            if not is_public:
                opinions_store.delete_opinion(client, event.object_iri, obj.author.iri)
                translations_store.delete_remote(client, event.object_iri, scope_key="public")
                if not accounts:
                    removed = client_store.delete_timeline_items(client, event.object_iri, obj.author.iri)
                    translations_store.delete_remote(client, event.object_iri)
                    translations_store.delete_private_note(client, event.object_iri)
                    return answer("ignored", "not_public", removed)
                placeholders = ",".join("?" * len(accounts))
                client.execute(f"DELETE FROM federation_timeline_items WHERE object_iri=? AND author_iri=? AND account_id NOT IN ({placeholders})", (event.object_iri, obj.author.iri, *accounts))
                client.execute(f"DELETE FROM private_translations WHERE object_iri=? AND account_id NOT IN ({placeholders})", (event.object_iri, *accounts))
                scope_marks = ",".join("?" * len(accounts))
                client.execute(
                    f"DELETE FROM remote_object_translations WHERE object_iri=? AND scope_key LIKE 'account:%' AND scope_key NOT IN ({scope_marks})",
                    (event.object_iri, *(translations_store.scope_key_for(is_public=False, account_id=aid) for aid in accounts)),
                )
            timeline_changed = client_store.update_timeline_items(client, item=item, now=when)
            opinion_changed = opinions_store.update_opinion(client, item=item, now=when) if is_public else 0
            changed = timeline_changed or opinion_changed
            if changed:
                _upsert_timeline_actor(client, obj.author, now_ts=when)
                _register_hashlink_gateways(client, _object_hashlink_urls(obj), obj.author.gateways, now_ts=when)
                if is_public:
                    translations_store.put_remote_batch(client, "public", obj.object_iri, sanitized_translations, now=when, prune=True)
                else:
                    for aid in accounts:
                        translations_store.put_remote_batch(
                            client,
                            translations_store.scope_key_for(is_public=False, account_id=aid),
                            obj.object_iri,
                            sanitized_translations,
                            now=when,
                            prune=True,
                        )
            return answer("accepted", None, timeline_changed or (1 if opinion_changed else 0)) if changed else answer("ignored", "no_item")

        delivered_opinions = _record_delivered_opinions(store, client, origin, obj, item, when) if (is_public and event.type == "Create") else 0
        if not accounts:
            if delivered_opinions:
                _upsert_timeline_actor(client, obj.author, now_ts=when)
                _register_hashlink_gateways(client, _object_hashlink_urls(obj), obj.author.gateways, now_ts=when)
                translations_store.put_remote_batch(client, "public", obj.object_iri, sanitized_translations, now=when, prune=True)
                return answer("accepted", None, delivered_opinions, forwards=_timeline_reply_forwards(store, client, origin, event, obj, actor_ids))
            return answer("ignored", "not_followed" if obj.visibility in ("public", "unlisted", "followers") else "not_public")
        rate = int(client_store.get_reading_settings(conn)["mention_rate_per_hour"])
        author_host = _peer_host(conn, obj.author.iri, origin)
        announced_by = None
        if event.type == "Announce":
            announced_by = (event.announced_by or TimelineActor(iri=actor_iri, name=None, handle=None)).model_dump(mode="json")
            announced_by["iri"] = actor_iri
        # The parent chain stops at the first parent that cannot be an item: a later parent has no link to the thread that the owner can read.
        parents: list[TimelineObject] = []
        expected = obj.in_reply_to
        for parent in event.parents:
            if parent.object_iri != expected or _object_refusal(conn, origin, parent) is not None:
                break
            if parent.visibility not in ("public", "unlisted") and not (obj.visibility == "kb" and parent.visibility == "kb" and parent.target_kb_iri and obj.target_kb_iri and portable.same_actor_id(parent.target_kb_iri, obj.target_kb_iri, conn=conn, origin=origin)):
                break
            parents.append(parent)
            expected = parent.in_reply_to
        followers = set(client_store.accounts_following_actor(client, obj.author.iri, actor_ids))
        made = 0
        limited = 0
        new_mentions: list[int] = []
        new_directs: list[int] = []
        stored_accounts: list[int] = []
        for account_id in accounts:
            mention = account_id in mentioned or obj.visibility == "direct"
            if mention and obj.visibility in ("public", "unlisted", "followers") and account_id not in followers:
                # Section 6.6 rule 6: the limit applies to the items that only the mention brings, for each remote domain and account.
                recent = client_store.recent_mention_authors(client, account_id, since=when - MENTION_RATE_WINDOW_SECONDS)
                if sum(1 for author in recent if _peer_host(conn, author, origin) == author_host) >= rate:
                    limited += 1
                    continue
            in_timeline = True
            if obj.in_reply_to is not None and not mention and obj.visibility != "kb":
                # Timeline rule (Section 6.5 rule 3): the parent author is the author, the account itself, or a followed actor.
                parent_author = parents[0].author.iri if parents else client_store.timeline_item_author(client, account_id, obj.in_reply_to)
                own_account = store.get(account_id)
                own_aliases = portable.actor_iri_aliases(origin, own_account.public_id, portable_did=own_account.portable_did, portable_actor_path=own_account.portable_actor_path, gateways=own_account.portable_gateways)
                in_timeline = _own_object(store, origin, account_id, obj.in_reply_to) or (parent_author is not None and (parent_author == obj.author.iri or parent_author in own_aliases or client_store.is_following(client, account_id, parent_author)))
            new_item = client_store.upsert_timeline_item(client, account_id=account_id, item=item, announced_by=announced_by, in_timeline=in_timeline, now=when, mention=mention)
            stored_accounts.append(account_id)
            made += new_item
            if new_item:
                if obj.visibility == "direct":
                    new_directs.append(account_id)
                elif account_id in mentioned:
                    new_mentions.append(account_id)
            for parent in parents:
                # The chain of this account stops at the first parent that the severity ``limit`` or a personal block hides from it.
                if moderation.limit_hides(conn, client, account_id=account_id, author_iri=parent.author.iri) or blocks_store.is_actor_blocked(client, account_id, parent.author.iri):
                    break
                client_store.upsert_timeline_item(client, account_id=account_id, item=resolve_inbound_ap_language(parent.model_dump(mode="json")), announced_by=None, in_timeline=False, now=when)
                _upsert_timeline_actor(client, parent.author, now_ts=when)
                _register_hashlink_gateways(client, _object_hashlink_urls(parent), parent.author.gateways, now_ts=when)
                if parent.translations:
                    p_scope = translations_store.scope_key_for(is_public=(parent.visibility in ("public", "unlisted")), account_id=account_id)
                    translations_store.put_remote_batch(client, p_scope, parent.object_iri, _sanitize_received_translations(parent.translations), now=when, prune=True)
        if stored_accounts or delivered_opinions:
            if is_public:
                translations_store.put_remote_batch(client, "public", obj.object_iri, sanitized_translations, now=when, prune=True)
            else:
                for aid in stored_accounts:
                    translations_store.put_remote_batch(
                        client,
                        translations_store.scope_key_for(is_public=False, account_id=aid),
                        obj.object_iri,
                        sanitized_translations,
                        now=when,
                        prune=True,
                    )
        if made or delivered_opinions:
            _upsert_timeline_actor(client, obj.author, now_ts=when)
            _register_hashlink_gateways(client, _object_hashlink_urls(obj), obj.author.gateways, now_ts=when)
            if event.announced_by is not None:
                _upsert_timeline_actor(client, event.announced_by, now_ts=when)
        if new_mentions:
            # The label is the handle of the author when the object gives it: an actor of this server (RD30) has a number in its address, not a name.
            notification_events.ap_mention(settings.db_file, account_ids=new_mentions, actor_iri=obj.author.iri, actor_label=(obj.author.handle or "").lstrip("@") or None)
        if new_directs:
            notification_events.ap_private_message(settings.db_file, account_ids=new_directs, actor_iri=obj.author.iri)
        if limited == len(accounts):
            if delivered_opinions:
                return answer("accepted", None, delivered_opinions, forwards=_timeline_reply_forwards(store, client, origin, event, obj, actor_ids))
            return answer("ignored", "rate_limited")
        forwards = _timeline_reply_forwards(store, client, origin, event, obj, actor_ids) if is_public else []
        return answer("accepted", None, made or delivered_opinions, forwards=forwards)

    async def timeline_event(request: Request) -> Response:
        try:
            event = TimelineEventRequest.model_validate_json(await request.body())
        except ValidationError:
            return _error(400, "invalid_request")
        origin = _runtime().public_origin

        def _apply() -> TimelineEventResponse:
            store = _open_store()
            client = _client()
            try:
                with notification_events.after_commit():
                    decision = _decide_timeline(store, client, origin, event)
                    client.commit()
                return decision
            finally:
                client.close()
                store.conn.close()

        decision = await run_in_threadpool(_apply)
        _log.info("timeline event %s: %s%s, %d item(s), %d notice(s)", event.type, decision.decision, "" if decision.reason is None else f" ({decision.reason})", decision.items, len(decision.notices))
        if decision.items and (event.type in ("Delete", "Undo") or decision.reason == "not_public"):
            # Section 9.1 rule 6: a deleted item removes its media entries when no other item refers to the URL.
            try:
                removed = await media_proxy.cleanup_proxy(settings).remove_orphans()
                if removed:
                    _log.info("timeline event %s: %d media entry(ies) removed", event.type, removed)
            except Exception as exc:  # noqa: BLE001
                _log.warning("media cleanup after a timeline event failed: %s", type(exc).__name__)
        return _json(decision)

    def timeline_interest(request: Request) -> Response:
        actor_iri = request.query_params.get("actor", "")
        if not actor_iri or len(actor_iri) > _MAX_IRI_LENGTH:
            return _error(400, "invalid_request")
        store = _open_store()
        try:
            actor_ids = _actor_account_ids(store)
            reading = client_store.get_reading_settings(store.conn)
        finally:
            store.conn.close()
        client = _client()
        try:
            followed = bool(client_store.accounts_following_actor(client, actor_iri, actor_ids))
        finally:
            client.close()
        return _json(TimelineInterestResponse(followed=followed, context_fetch=reading["context_fetch"], context_depth=int(reading["context_depth"])))

    def _scribe_follower_rows(conn: Any, *, target_kind: str, target_id: int, query: Any) -> list[dict[str, Any]]:
        rows = conn.execute(
            "SELECT rowid AS id, actor_iri, inbox_iri, shared_inbox_iri FROM scribe_followers WHERE target_kind=? AND target_id=?",
            (target_kind, int(target_id)),
        ).fetchall()
        tuples = [(int(r[0]), str(r[1]), str(r[2]), None if r[3] is None else str(r[3])) for r in rows]
        if query.max_id is not None:
            tuples = [t for t in tuples if t[0] < query.max_id]
        if query.min_id is not None:
            tuples = [t for t in tuples if t[0] > query.min_id]
        if query.since_id is not None:
            tuples = [t for t in tuples if t[0] > query.since_id]
        if query.min_id is not None:
            tuples = sorted(tuples, key=lambda t: t[0])[: query.limit]
            tuples.reverse()
        else:
            tuples = sorted(tuples, key=lambda t: t[0], reverse=True)[: query.limit]
        return [{"id": t[0], "actor_iri": t[1], "inbox_iri": t[2], "shared_inbox_iri": t[3]} for t in tuples]

    def followers(request: Request) -> Response:
        try:
            query = parse_collection_query(request.query_params)
        except HTTPException:
            return _error(400, "invalid_request")
        raw_id = request.path_params["public_id"]
        store = _open_store()
        try:
            if raw_id == SCRIPTORIUM_ACTOR_ID:
                if not _has_scribe_tables(store.conn):
                    return _json(FollowersResponse(public_id=SCRIPTORIUM_ACTOR_ID, total=0, items=[], next_max_id=None))
                total = kb_cases.count_scribe_followers(store.conn, target_kind="scriptorium", target_id=0)
                rows_dict = _scribe_follower_rows(store.conn, target_kind="scriptorium", target_id=0, query=query)
                return _json(
                    FollowersResponse(
                        public_id=SCRIPTORIUM_ACTOR_ID,
                        total=total,
                        items=[FollowerItem(id=str(r["id"]), actor_iri=str(r["actor_iri"]), inbox_iri=str(r["inbox_iri"]), shared_inbox_iri=r["shared_inbox_iri"]) for r in rows_dict],
                        next_max_id=str(rows_dict[-1]["id"]) if len(rows_dict) == query.limit else None,
                    )
                )
            kb_num = _parse_kb_actor_target(raw_id)
            if kb_num is not None:
                kb_row = store.conn.execute("SELECT id FROM knowledge_bases WHERE number=? AND is_personal=0", (kb_num,)).fetchone()
                if kb_row is None or not _has_scribe_tables(store.conn):
                    return _not_found()
                kb_id = int(kb_row["id"])
                total = kb_cases.count_scribe_followers(store.conn, target_kind="kb", target_id=kb_id)
                rows_dict = _scribe_follower_rows(store.conn, target_kind="kb", target_id=kb_id, query=query)
                return _json(
                    FollowersResponse(
                        public_id=raw_id,
                        total=total,
                        items=[FollowerItem(id=str(r["id"]), actor_iri=str(r["actor_iri"]), inbox_iri=str(r["inbox_iri"]), shared_inbox_iri=r["shared_inbox_iri"]) for r in rows_dict],
                        next_max_id=str(rows_dict[-1]["id"]) if len(rows_dict) == query.limit else None,
                    )
                )
            account = _find_actor(store, public_id=raw_id) or _find_departing(store, raw_id)
            if account is None:
                ag_match = _find_agent_actor(store.conn, public_id=raw_id)
                if ag_match is None:
                    return _not_found()
                ag_row = ag_match[0]
                total = kb_cases.count_scribe_followers(store.conn, target_kind="agent", target_id=int(ag_row["id"]))
                rows_dict = _scribe_follower_rows(store.conn, target_kind="agent", target_id=int(ag_row["id"]), query=query)
                return _json(
                    FollowersResponse(
                        public_id=str(ag_row["agent_id"]),
                        total=total,
                        items=[FollowerItem(id=str(r["id"]), actor_iri=str(r["actor_iri"]), inbox_iri=str(r["inbox_iri"]), shared_inbox_iri=r["shared_inbox_iri"]) for r in rows_dict],
                        next_max_id=str(rows_dict[-1]["id"]) if len(rows_dict) == query.limit else None,
                    )
                )
            total = federation_store.count_followers(store.conn, account.id)
            rows = federation_store.list_followers(store.conn, account.id, limit=query.limit, max_id=query.max_id, min_id=query.min_id, since_id=query.since_id)
        finally:
            store.conn.close()
        return _json(
            FollowersResponse(
                public_id=str(account.public_id),
                total=total,
                items=[FollowerItem(id=str(row.public_id), actor_iri=row.actor_iri, inbox_iri=row.inbox_iri, shared_inbox_iri=row.shared_inbox_iri) for row in rows],
                next_max_id=str(rows[-1].public_id) if len(rows) == query.limit else None,
            )
        )

    def _actor_account_ids(store: accounts_store.AccountStore) -> list[int]:
        return [int(row[0]) for row in store.conn.execute("SELECT id FROM accounts WHERE status='active' AND username IS NOT NULL")]

    def outbox_tasks(request: Request) -> Response:
        raw_limit = request.query_params.get("limit", str(OUTBOX_TASKS_DEFAULT))
        if not (raw_limit.isascii() and raw_limit.isdigit() and 1 <= int(raw_limit) <= OUTBOX_TASKS_MAX):
            return _error(400, "invalid_request")
        store = accounts_store.AccountStore(dbm.connect_existing(settings.db_file))
        try:
            actor_ids = _actor_account_ids(store)
            scribe_slots: list[int] = [actor_keys.SCRIPTORIUM_ACTOR_ACCOUNT_ID]
            agent_slot_to_pid: dict[int, str] = {}
            kb_slot_to_pid: dict[int, str] = {}
            if _has_scribe_tables(store.conn):
                for row in store.conn.execute(
                    "SELECT a.key_slot, a.public_id FROM agent_identities a JOIN accounts acc ON acc.id=a.owner_account_id "
                    "WHERE a.status='active' AND acc.status='active' AND acc.username IS NOT NULL",
                ).fetchall():
                    slot = int(row[0])
                    scribe_slots.append(slot)
                    agent_slot_to_pid[slot] = ids.format_public_id(int(row[1]))
                for row in store.conn.execute("SELECT number FROM knowledge_bases WHERE is_personal=0 AND number IS NOT NULL").fetchall():
                    kb_num = int(row[0])
                    if kb_num >= actor_keys.MIN_KB_ACTOR_NUMBER:
                        kb_slot = -kb_num
                        kb_slot_to_pid[kb_slot] = f"kb:{kb_num}"
            all_account_ids = [*actor_ids, *scribe_slots]
            all_actor_only_ids = [*actor_ids, *kb_slot_to_pid.keys()]
            leased = federation_store.lease_outbox_tasks(store.conn, account_ids=all_account_ids, actor_account_ids=all_actor_only_ids, now=now(), lease_seconds=OUTBOX_LEASE_SECONDS, limit=int(raw_limit), include_delete_actor=True)
            items = []
            for task in leased:
                if task.account_id == actor_keys.SCRIPTORIUM_ACTOR_ACCOUNT_ID:
                    actor_public_id = SCRIPTORIUM_ACTOR_ID
                elif task.account_id in agent_slot_to_pid:
                    actor_public_id = agent_slot_to_pid[task.account_id]
                elif task.account_id in kb_slot_to_pid:
                    actor_public_id = kb_slot_to_pid[task.account_id]
                else:
                    try:
                        actor_public_id = str(store.get(task.account_id).public_id)
                    except accounts_store.AccountNotFound:
                        # The account row is gone (the USERNAME of a purged account was released). No actor can send this task.
                        federation_store.ack_outbox_task(store.conn, task.id, result="rejected", error_code="account_missing", now=now())
                        continue
                items.append(OutboxTaskItem(id=task.id, kind=task.kind, actor_public_id=actor_public_id, object_public_id=None if task.object_public_id is None else str(task.object_public_id), created_at=task.created_at, lease_until=float(task.lease_until or 0.0)))
            store.conn.commit()
        finally:
            store.conn.close()
        return _json(OutboxTasksResponse(tasks=items))

    async def outbox_task_ack(request: Request) -> Response:
        raw_id = request.path_params["task_id"]
        try:
            body = OutboxAckRequest.model_validate_json(await request.body())
        except ValidationError:
            return _error(400, "invalid_request")
        if not (raw_id.isascii() and raw_id.isdigit() and raw_id[0] != "0" and len(raw_id) <= 18):
            return _not_found()

        def _apply() -> federation_store.OutboxTask | None:
            conn = dbm.connect_existing(settings.db_file)
            try:
                task = federation_store.ack_outbox_task(conn, int(raw_id), result=body.result, error_code=body.error_code, now=now())
                finished = task is not None and task.kind == "delete_actor" and task.status != "pending"
                if finished:
                    # The last task of a purged actor has a result: its followers go now (design Section 8.1).
                    federation_store.finish_delete_actor(conn, task.account_id)
                conn.commit()
            finally:
                conn.close()
            if finished:
                # The queue of the sidecar has the signed deliveries. Claire needs the keys no more.
                auth = auth_db.connect_auth_db(auth_db.auth_db_path(data_dir))
                try:
                    actor_keys.delete_actor_keys(auth, task.account_id)
                finally:
                    auth.close()
            return task

        task = await run_in_threadpool(_apply)
        if task is None:
            return _not_found()
        _log.info("outbox task %s (%s): %s%s", task.id, task.kind, task.status, "" if task.error_code is None else f" ({task.error_code})")
        return _json(OutboxAckResponse(id=task.id, status=task.status))

    def _has_remote_actors_table(client: Any) -> bool:
        return client.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='federation_remote_actors'").fetchone() is not None

    def _has_media_cache_table(client: Any) -> bool:
        return client.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='federation_media_cache'").fetchone() is not None

    def _register_hashlink_gateways(client: Any, urls: Sequence[str | None], gateways: Sequence[str], *, now_ts: float) -> None:
        if not gateways or not _has_media_cache_table(client):
            return
        hl_urls = list(dict.fromkeys(u for u in urls if isinstance(u, str) and portable.extract_hashlink_digest(u) is not None))
        if not hl_urls:
            return
        media_records.register_urls(client, hl_urls, now=now_ts, fallback_gateways_by_url={u: gateways for u in hl_urls})

    def _object_hashlink_urls(obj: TimelineObject) -> list[str]:
        urls: list[str] = []
        if obj.author.icon:
            urls.append(obj.author.icon)
        for att in obj.attachments:
            if att.url:
                urls.append(att.url)
            if att.poster_url:
                urls.append(att.poster_url)
        urls.extend(media_records.content_image_urls(obj.content_html))
        return [u for u in dict.fromkeys(urls) if portable.extract_hashlink_digest(u) is not None]

    def _upsert_inbox_actor(client: Any, actor: InboxActor, *, now_ts: float) -> None:
        if not _has_remote_actors_table(client):
            return
        prof = actor.profile
        gateways = prof.gateways if prof is not None else None
        actors_store.upsert_remote_actor(
            client,
            actor.iri,
            handle=prof.handle if prof is not None else None,
            name=prof.name if prof is not None else None,
            actor_type=prof.actor_type if prof is not None else None,
            url=prof.url if prof is not None else None,
            icon_url=prof.icon if prof is not None else None,
            image_url=prof.image if prof is not None else None,
            locked=prof.locked if prof is not None else None,
            indexable=prof.indexable if prof is not None else None,
            inbox_iri=actor.inbox,
            shared_inbox_iri=actor.shared_inbox,
            gateways=gateways,
            full_fetch=False,
            now=now_ts,
        )
        if prof is not None:
            _register_hashlink_gateways(client, [prof.icon, prof.image], prof.gateways, now_ts=now_ts)

    def _upsert_timeline_actor(client: Any, actor: TimelineActor, *, now_ts: float) -> None:
        if not _has_remote_actors_table(client):
            return
        actors_store.upsert_remote_actor(
            client,
            actor.iri,
            handle=actor.handle,
            name=actor.name,
            actor_type=actor.type,
            url=actor.url,
            icon_url=actor.icon,
            locked=actor.locked,
            gateways=actor.gateways,
            full_fetch=False,
            now=now_ts,
        )
        _register_hashlink_gateways(client, [actor.icon], actor.gateways, now_ts=now_ts)

    def _client() -> Any:
        return client_db.connect_client_existing(client_db.client_db_path(settings.db_file))

    def client_tasks(request: Request) -> Response:
        raw_limit = request.query_params.get("limit", str(OUTBOX_TASKS_DEFAULT))
        if not (raw_limit.isascii() and raw_limit.isdigit() and 1 <= int(raw_limit) <= OUTBOX_TASKS_MAX):
            return _error(400, "invalid_request")
        store = _open_store()
        client = _client()
        try:
            actor_ids = _actor_account_ids(store)
            public_ids = {a: str(store.get(a).public_id) for a in actor_ids}
            # Only a task of an account that is an actor now is given (Section 5.1 rule 1). The task of a paused account waits.
            leased = client_store.lease_client_tasks(client, account_ids=actor_ids, now=now(), lease_seconds=OUTBOX_LEASE_SECONDS, limit=int(raw_limit))
            items = []
            for task in leased:
                target = task.target_iri
                if task.kind == "follow":
                    following = client_store.get_following(client, task.account_id, task.ref_id) if task.ref_id is not None else None
                    if following is None:
                        # The owner removed the follow before the sidecar took the task.
                        client_store.ack_client_task(client, task.id, result="rejected", error_code="following_removed", now=now())
                        continue
                    target = following.actor_iri or task.target_iri or following.request
                elif task.kind == "block":
                    block = blocks_store.get_block(client, task.account_id, task.ref_id) if task.ref_id is not None else None
                    if block is None:
                        client_store.ack_client_task(client, task.id, result="rejected", error_code="block_removed", now=now())
                        continue
                    target = block.actor_iri or block.request
                if not target:
                    client_store.ack_client_task(client, task.id, result="rejected", error_code="no_target", now=now())
                    continue
                # Claire makes the final check of the availability (FEDERATED_SERVER_MANAGEMENT_DESIGN.md Section 7.3 item 3, decision A8): a task for a server that gets no delivery is not given, and the account sees the reason. A suspended domain keeps its own reason: the acknowledgement of the sidecar gives it.
                target_host = _actor_address_host(target)
                if target_host is not None and task.kind in ("block", "unblock", "flag", "vote") and federation_store.blocking_domain(store.conn, target_host) is not None:
                    client_store.ack_client_task(client, task.id, result="rejected", error_code="blocked_domain", now=now())
                    continue
                if target_host is not None and _unavailable(store.conn, target_host) and federation_store.blocking_domain(store.conn, target_host) is None:
                    client_store.ack_client_task(client, task.id, result="rejected", error_code=SERVER_UNAVAILABLE, now=now())
                    if task.kind == "follow" and task.ref_id is not None:
                        client_store.set_following_state(client, task.ref_id, "rejected", now=now())
                    continue
                object_iris: list[str] = []
                content: str | None = None
                if task.kind in ("flag", "vote") and task.payload_json:
                    try:
                        parsed = json.loads(task.payload_json)
                    except json.JSONDecodeError:
                        parsed = None
                    if isinstance(parsed, dict):
                        raw_list = parsed.get("object_iris")
                        if isinstance(raw_list, list):
                            object_iris = [str(x) for x in raw_list if isinstance(x, str) and x][:32]
                        raw_content = parsed.get("content")
                        if isinstance(raw_content, str):
                            content = raw_content[:4096]
                actor_public_id = SERVER_ACTOR_ID if task.kind == "flag" else public_ids[task.account_id]
                items.append(ClientTaskItem(id=task.id, kind=task.kind, actor_public_id=actor_public_id, target=target, following_id=None if task.ref_id is None else str(task.ref_id), object_iris=object_iris, content=content, created_at=task.created_at, lease_until=float(task.lease_until or 0.0)))
            client.commit()
        finally:
            client.close()
            store.conn.close()
        return _json(ClientTasksResponse(tasks=items))

    async def client_task_ack(request: Request) -> Response:
        raw_id = request.path_params["task_id"]
        try:
            body = ClientAckRequest.model_validate_json(await request.body())
        except ValidationError:
            return _error(400, "invalid_request")
        if not (raw_id.isascii() and raw_id.isdigit() and raw_id[0] != "0" and len(raw_id) <= 18):
            return _not_found()
        origin = _runtime().public_origin

        def _apply() -> Any:
            conn = dbm.connect_existing(settings.db_file, readonly=True)
            try:
                blocked = body.actor is not None and any(
                    (host := _peer_host(conn, address, origin, actor_iri=body.actor.iri)) is None or federation_store.blocking_domain(conn, host) is not None
                    for address in (body.actor.iri, body.actor.inbox, body.actor.shared_inbox) if address is not None
                )
                # The server of an inbox of the resolved actor gets no delivery (design Section 7.3 item 3).
                unavailable = body.actor is not None and any(_unavailable(conn, federation_store.iri_host(address)) for address in (body.actor.inbox, body.actor.shared_inbox) if address is not None)
            finally:
                conn.close()
            followed_host: str | None = None
            block_actor_iri: str | None = None
            client = _client()
            try:
                task = client_store.get_client_task(client, int(raw_id))
                if task is None:
                    return None
                result, code = body.result, body.error_code
                if task.kind == "follow" and task.status == "pending" and task.ref_id is not None:
                    if result == "handed_off" and body.actor is not None and not blocked and not unavailable:
                        a = body.actor
                        if client_store.resolve_following(client, task.ref_id, actor_iri=a.iri, actor_type=a.type, inbox_iri=a.inbox, shared_inbox_iri=a.shared_inbox, display_name=a.name, now=now()):
                            followed_host = federation_store.iri_host(a.iri)
                            if _has_remote_actors_table(client):
                                actors_store.upsert_remote_actor(
                                    client,
                                    a.iri,
                                    handle=a.handle,
                                    name=a.name,
                                    actor_type=a.type,
                                    url=a.url,
                                    icon_url=a.icon,
                                    image_url=a.image,
                                    locked=a.locked,
                                    indexable=a.indexable,
                                    inbox_iri=a.inbox,
                                    shared_inbox_iri=a.shared_inbox,
                                    full_fetch=False,
                                    now=now(),
                                )
                        else:
                            result, code = "rejected", "already_following"
                    elif result == "handed_off":
                        # Claire makes the final check of the domain blocks and of the availability; a follow without a resolved actor is not valid.
                        result, code = "rejected", "blocked_domain" if blocked else SERVER_UNAVAILABLE if unavailable else "no_actor"
                    if result == "rejected":
                        client_store.set_following_state(client, task.ref_id, "rejected", now=now())
                elif task.kind == "block" and task.status == "pending" and task.ref_id is not None and result == "handed_off" and body.actor is not None and not blocked and not unavailable:
                    a = body.actor
                    blocks_store.resolve_block(client, task.ref_id, actor_iri=a.iri, display_name=a.name)
                    blocks_store.cleanup_blocked_following(client, account_id=task.account_id, actor_iri=a.iri, now=now(), enqueue_undo=True)
                    block_actor_iri = a.iri
                    if _has_remote_actors_table(client):
                        actors_store.upsert_remote_actor(
                            client,
                            a.iri,
                            handle=a.handle,
                            name=a.name,
                            actor_type=a.type,
                            url=a.url,
                            icon_url=a.icon,
                            image_url=a.image,
                            locked=a.locked,
                            indexable=a.indexable,
                            inbox_iri=a.inbox,
                            shared_inbox_iri=a.shared_inbox,
                            full_fetch=False,
                            now=now(),
                        )
                task = client_store.ack_client_task(client, task.id, result=result, error_code=code, now=now())
                client.commit()
            finally:
                client.close()
            removed_follower = False
            if (followed_host is not None and followed_host != _own_host()) or (block_actor_iri is not None and task is not None):
                writer = dbm.connect_existing(settings.db_file)
                try:
                    if followed_host is not None and followed_host != _own_host():
                        # A follow of an account makes the server of the followed actor a known server (source ``local_follow``, design Section 6.1). The write is after the commit of ``client.db``, in its own short transaction.
                        known_servers.note_contact(writer, followed_host, source="local_follow", now=now(), verified=True, inbound=False)
                    if block_actor_iri is not None and task is not None:
                        removed_follower = federation_store.remove_follower(writer, task.account_id, block_actor_iri)
                    writer.commit()
                finally:
                    writer.close()
            if removed_follower and block_actor_iri is not None and task is not None:
                client = _client()
                try:
                    client_store.add_client_task(client, account_id=task.account_id, kind="reject_follow", target_iri=block_actor_iri, ref_id=None, now=now())
                    client.commit()
                finally:
                    client.close()
            return task

        task = await run_in_threadpool(_apply)
        if task is None:
            return _not_found()
        _log.info("client task %s (%s): %s%s", task.id, task.kind, task.status, "" if task.error_code is None else f" ({task.error_code})")
        return _json(OutboxAckResponse(id=task.id, status=task.status))

    # --- Thread fetch (contract 1.5, Section 6.5 rules 4 to 6, unit FP4-6) ---

    def context_tasks(request: Request) -> Response:
        raw_limit = request.query_params.get("limit", str(CONTEXT_TASKS_DEFAULT))
        if not (raw_limit.isascii() and raw_limit.isdigit() and 1 <= int(raw_limit) <= OUTBOX_TASKS_MAX):
            return _error(400, "invalid_request")
        store = _open_store()
        try:
            actor_ids = _actor_account_ids(store)
            public_ids = {a: str(store.get(a).public_id) for a in actor_ids}
            reading = client_store.get_reading_settings(store.conn)
        finally:
            store.conn.close()
        max_items, max_depth = int(reading["context_max_items"]), int(reading["context_depth"])
        client = _client()
        try:
            leased = client_store.lease_client_tasks(client, account_ids=actor_ids, now=now(), lease_seconds=OUTBOX_LEASE_SECONDS, limit=int(raw_limit), only_kinds=(client_store.THREAD_FETCH_KIND,))
            items = []
            for task in leased:
                # Rule 6: the admin can set the fetch to off after the owner made the task.
                code = "context_fetch_off" if reading["context_fetch"] != "on" or max_items < 1 else None if task.target_iri else "no_target"
                if code is not None:
                    client_store.ack_client_task(client, task.id, result="rejected", error_code=code, now=now())
                    continue
                items.append(ContextTaskItem(id=task.id, actor_public_id=public_ids[task.account_id], object_iri=str(task.target_iri), max_items=max_items, max_depth=max_depth, created_at=task.created_at, lease_until=float(task.lease_until or 0.0)))
            client.commit()
        finally:
            client.close()
        return _json(ContextTasksResponse(tasks=items))

    async def context_objects(request: Request) -> Response:
        try:
            body = ContextObjectsRequest.model_validate_json(await request.body())
        except ValidationError:
            return _error(400, "invalid_request")
        origin = _runtime().public_origin

        def _apply() -> ContextObjectsResponse | None:
            def refuse(reason: Any) -> ContextObjectsResponse:
                return ContextObjectsResponse(decision="rejected", reason=reason, stored=0, refused=len(body.objects))

            store = _open_store()
            client = _client()
            try:
                task = client_store.get_client_task(client, body.task_id)
                if task is None or task.kind != client_store.THREAD_FETCH_KIND or task.status != "pending" or task.ref_id is None:
                    return None
                if task.account_id not in _actor_account_ids(store):
                    return refuse("not_an_actor")
                reading = client_store.get_reading_settings(store.conn)
                if reading["context_fetch"] != "on":
                    return refuse("context_fetch_off")
                # The same rules as for a ``Create`` (Section 6.2): a permitted remote address, no blocked domain for the author and the object host, and the size limits. The limit of one task applies to each request.
                # The severity ``limit``: a context item of an author that the account does not follow is not stored (FEDERATED_SERVER_MANAGEMENT_DESIGN.md Section 8.3).
                permitted_objs = [obj for obj in body.objects[: int(reading["context_max_items"])] if obj.visibility in ("public", "unlisted") and _object_refusal(store.conn, origin, obj) is None and not moderation.limit_hides(store.conn, client, account_id=task.account_id, author_iri=obj.author.iri)]
                permitted = [obj.model_dump(mode="json") for obj in permitted_objs]
                stored, linked = client_store.store_context_objects(client, account_id=task.account_id, item_id=task.ref_id, objects=permitted, now=now())
                when_ctx = now()
                for obj in permitted_objs:
                    _upsert_timeline_actor(client, obj.author, now_ts=when_ctx)
                    _register_hashlink_gateways(client, _object_hashlink_urls(obj), obj.author.gateways, now_ts=when_ctx)
                client.commit()
                return ContextObjectsResponse(decision="accepted", reason=None, stored=stored, refused=len(body.objects) - linked)
            finally:
                client.close()
                store.conn.close()

        result = await run_in_threadpool(_apply)
        if result is None:
            return _not_found()
        _log.info("context objects of task %s: %s%s, %d stored, %d refused", body.task_id, result.decision, "" if result.reason is None else f" ({result.reason})", result.stored, result.refused)
        return _json(result)

    def following(request: Request) -> Response:
        try:
            query = parse_collection_query(request.query_params)
        except HTTPException:
            return _error(400, "invalid_request")
        store = _open_store()
        try:
            account = _find_actor(store, public_id=request.path_params["public_id"])
        finally:
            store.conn.close()
        if account is None:
            return _not_found()
        client = _client()
        try:
            total = client_store.count_accepted_following(client, account.id)
            rows = client_store.list_following(
                client,
                account.id,
                limit=query.limit + 1,
                max_id=query.max_id,
                state="accepted",
                resolved_only=True,
            )
        finally:
            client.close()
        has_more = len(rows) > query.limit
        page_rows = rows[:query.limit]
        return _json(
            FollowingResponse(
                public_id=str(account.public_id),
                total=total,
                items=[FollowingItem(id=str(row.id), actor_iri=str(row.actor_iri)) for row in page_rows],
                next_max_id=str(page_rows[-1].id) if has_more and page_rows else None,
            )
        )

    def published_object(request: Request) -> Response:
        raw_id = request.path_params["object_public_id"]
        try:
            public_id = ids.parse_public_id(raw_id)
        except ValueError:
            return _not_found()
        origin = _runtime().public_origin
        store = _open_store()
        try:
            conn = store.conn
            tombstone = federation_store.get_tombstone(conn, public_id)
            if tombstone is not None and tombstone.kind == "object":
                return JSONResponse({"error": "gone", "gone_at": tombstone.gone_at}, status_code=410, headers=_NO_STORE)
            owning = federation_store.owning_object(conn, public_id)
            if owning is None:
                return _not_found()
            obj, rendition_object = owning
            account = store.get(obj.account_id)
            # The object is public while its account is an actor, its theme is public, and its document is not hidden (decision GD8). A rendition object is public with its document object.
            theme = conn.execute("SELECT is_public FROM knowledge_bases WHERE id=?", (obj.kb_id,)).fetchone()
            document = dbm.get_document_row(conn, obj.document_id, kb_id=obj.kb_id)
            if not _is_actor(account) or theme is None or not theme["is_public"] or document is None or document["hidden"]:
                return _not_found()
            template = PRIMARY_RENDITION_TEMPLATE if rendition_object is None else rendition_object.template
            rendition = renditions_store.get_rendition(conn, obj.document_id, obj.kb_id, template)
            if rendition_object is not None and rendition is None:
                return _not_found()
            # The ``url`` of the object and the link of its content are the permalink of the document (PERMALINK_UNIFICATION_DESIGN.md U11); a rendition object has the sub-path of its rendition (DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md Section 5.8).
            address_token = permalinks.token_of(conn, "document", obj.document_id)
            share_url = None if address_token is None else permalinks.permalink_url(origin, address_token) + ("" if rendition_object is None else f"/renditions/{template}")
            body = rendition_body_text(document, rendition)
            settings_lang = getattr(settings, "ui_lang", None)
            name, summary, html = published_object_text(conn, obj, template=template, share_url=share_url, settings_lang=settings_lang)
            name_language, content_language = _published_object_languages(conn, obj, document=document, body=body, summary=summary, settings_lang=settings_lang, rendition_language=None if rendition is None else rendition.language)
            account = _ensure_portable_identity(account)
            withdrawn = obj.withdrawn_at is not None
            client = _client()
            try:
                reactions = client_store.count_object_reactions(client, [public_id])[public_id]
                translations = [] if withdrawn else [
                    PublishedTranslation.model_validate(item)
                    for item in published_translations.published_object_translations(conn, client, origin=origin, public_id=public_id, part="post", settings_lang=settings_lang)
                ]
            finally:
                client.close()
            source_key = document["source_key"] if "source_key" in document.keys() else None
            marks = plus_ones_store.counts(conn, public_id)
            record = ObjectRecord(
                public_id=str(public_id),
                actor_public_id=str(account.public_id),
                type="Article",
                name=name,
                summary=summary,
                content=nh3.clean(html),
                name_language=name_language,
                content_language=content_language,
                url=share_url,
                published_at=obj.published_at if rendition_object is None else rendition_object.created_at,
                updated_at=obj.updated_at if rendition_object is None else rendition_object.updated_at,
                likes=reactions["like"],
                shares=reactions["announce"],
                rendition_of=None if rendition_object is None else str(obj.public_id),
                template=None if rendition is None else cast(Literal["standard", "concise", "academic"], rendition.template),
                template_version=None if rendition is None else rendition.template_version,
                # A withdrawn object (PV7) offers no body and is in no source index: another Claire server must not show it as a rendition.
                body_hash=None if not body or withdrawn else hashlib.sha256(body.encode("utf-8")).hexdigest(),
                source_key=None if withdrawn else source_key,
                source_id_version=document["source_id_version"] if source_key and not withdrawn else None,
                plus_ones=marks["total"],
                plus_one_servers=marks["servers"],
                plus_one_score=marks["score"],
                portable_did=account.portable_did,
                portable_path=(obj.portable_path if rendition_object is None else None) or (portable.default_portable_object_path(public_id) if account.portable_did else None),
                translations=translations,
            )
        finally:
            store.conn.close()
        return _json(record)

    def actor_outbox(request: Request) -> Response:
        try:
            query = parse_collection_query(request.query_params)
        except HTTPException:
            return _error(400, "invalid_request")
        raw_id = request.path_params["public_id"]
        store = _open_store()
        try:
            if raw_id == SCRIPTORIUM_ACTOR_ID:
                if not _has_scribe_tables(store.conn):
                    return _json(ActorOutboxResponse(public_id=SCRIPTORIUM_ACTOR_ID, total=0, items=[], next_max_id=None))
                all_posts = store.conn.execute(
                    "SELECT p.object_public_id, p.created_at, e.visibility, e.deleted_at FROM scriptorium_posts p "
                    "LEFT JOIN scribe_timeline_entries e ON e.id = p.entry_id "
                    "ORDER BY p.object_public_id DESC",
                ).fetchall()
                pub_posts = [r for r in all_posts if r["deleted_at"] is None and r["visibility"] in (None, "public", "unlisted")]
                total = len(pub_posts)
                sliced = [r for r in pub_posts if (query.max_id is None or int(r[0]) < query.max_id) and (query.min_id is None or int(r[0]) > query.min_id) and (query.since_id is None or int(r[0]) > query.since_id)]
                if query.min_id is not None:
                    sliced = list(reversed(sliced))[: query.limit]
                    sliced.reverse()
                else:
                    sliced = sliced[: query.limit]
                return _json(
                    ActorOutboxResponse(
                        public_id=SCRIPTORIUM_ACTOR_ID,
                        total=total,
                        items=[OutboxItem(id=str(int(r[0])), published_at=float(r[1]), updated_at=float(r[1])) for r in sliced],
                        next_max_id=str(int(sliced[-1][0])) if len(sliced) == query.limit else None,
                    )
                )
            account = _find_actor(store, public_id=raw_id)
            if account is None:
                ag_match = _find_agent_actor(store.conn, public_id=raw_id)
                if ag_match is None:
                    return _not_found()
                ag_row = ag_match[0]
                all_entries = store.conn.execute(
                    "SELECT public_id, created_at, updated_at FROM scribe_timeline_entries "
                    "WHERE author_kind='agent' AND author_agent_id=? AND deleted_at IS NULL AND visibility IN ('public', 'unlisted') "
                    "ORDER BY public_id DESC",
                    (int(ag_row["id"]),),
                ).fetchall()
                total = len(all_entries)
                sliced = [r for r in all_entries if (query.max_id is None or int(r[0]) < query.max_id) and (query.min_id is None or int(r[0]) > query.min_id) and (query.since_id is None or int(r[0]) > query.since_id)]
                if query.min_id is not None:
                    sliced = list(reversed(sliced))[: query.limit]
                    sliced.reverse()
                else:
                    sliced = sliced[: query.limit]
                return _json(
                    ActorOutboxResponse(
                        public_id=str(ag_row["agent_id"]),
                        total=total,
                        items=[OutboxItem(id=str(int(r[0])), published_at=float(r[1]), updated_at=float(r[2])) for r in sliced],
                        next_max_id=str(int(sliced[-1][0])) if len(sliced) == query.limit else None,
                    )
                )
            total = federation_store.count_objects(store.conn, account.id, public_themes_only=True)
            rows = federation_store.list_objects(store.conn, account.id, limit=query.limit, max_id=query.max_id, min_id=query.min_id, since_id=query.since_id, public_themes_only=True)
        finally:
            store.conn.close()
        # The outbox collection is the union of the published documents and the own notes, in the sequence of the object number (RT7, unit FP4-9).
        client = _client()
        try:
            total += notes_store.count_notes(client, account.id, public_only=True)
            notes = notes_store.list_notes(client, account.id, limit=query.limit, max_id=query.max_id, min_id=query.min_id, since_id=query.since_id, public_only=True)
        finally:
            client.close()
        # With min_id the two pages are the oldest objects above the cursor; if not, they are the newest ones.
        merged = sorted([*rows, *notes], key=lambda row: row.public_id, reverse=True)
        rows = merged[-query.limit :] if query.min_id is not None else merged[: query.limit]
        return _json(
            ActorOutboxResponse(
                public_id=str(account.public_id),
                total=total,
                items=[OutboxItem(id=str(row.public_id), published_at=row.published_at, updated_at=row.updated_at) for row in rows],
                next_max_id=str(rows[-1].public_id) if len(rows) == query.limit else None,
            )
        )

    def actor_featured(request: Request) -> Response:
        if request.query_params:
            return _error(400, "invalid_request")
        store = _open_store()
        try:
            account = _find_actor(store, public_id=request.path_params["public_id"])
            if account is None:
                return _not_found()
            objects = federation_store.list_objects(store.conn, account.id, limit=10, public_themes_only=True)
        finally:
            store.conn.close()
        pinned_notes: list[notes_store.Note] = []
        if client_db.client_db_path(settings.db_file).is_file():
            client = _client()
            try:
                pinned_notes = notes_store.list_pinned_notes(client, account.id)
            finally:
                client.close()
        items = [FeaturedItem(kind="note", id=str(note.public_id)) for note in pinned_notes]
        items.extend(FeaturedItem(kind="object", id=str(row.public_id)) for row in objects)
        return _json(ActorFeaturedResponse(public_id=str(account.public_id), total=len(items), items=items))

    def actor_featured_tags(request: Request) -> Response:
        if request.query_params:
            return _error(400, "invalid_request")
        origin = _runtime().public_origin
        store = _open_store()
        try:
            account = _find_actor(store, public_id=request.path_params["public_id"])
        finally:
            store.conn.close()
        if account is None:
            return _not_found()
        counts: dict[str, int] = {}
        if client_db.client_db_path(settings.db_file).is_file():
            client = _client()
            try:
                rows = client.execute("SELECT tags_json FROM federation_notes WHERE account_id=? AND deleted_at IS NULL AND visibility='public'", (account.id,)).fetchall()
            finally:
                client.close()
            for (raw_tags,) in rows:
                try:
                    parsed_tags = json.loads(raw_tags)
                except ValueError:
                    continue
                if not isinstance(parsed_tags, list):
                    continue
                for tag in parsed_tags:
                    if not isinstance(tag, str):
                        continue
                    norm = notes_text.normalize_hashtag(tag)
                    if norm:
                        counts[norm] = counts.get(norm, 0) + 1
        top = sorted(counts.items(), key=lambda entry: (-entry[1], entry[0]))[:20]
        items = [FeaturedTagItem(name=name, href=notes_text.hashtag_href(origin, name)) for name, _count in top]
        return _json(ActorFeaturedTagsResponse(public_id=str(account.public_id), total=len(items), items=items))

    # --- Other servers (contract 1.29, FEDERATED_SERVER_MANAGEMENT_DESIGN.md Sections 6.2, 7, and 14.3) ---

    def server_rules(_request: Request) -> Response:
        store = _open_store()
        try:
            rules = federation_store.server_rules(store.conn)
        finally:
            store.conn.close()
        # The entity tag of this answer is ``server_rules_etag`` of ``config``: it changes when one of the lists changes.
        return _json(ServerRulesResponse(suspended=rules["suspended"], unavailable=rules["unavailable"], reject_media=rules["reject_media"], purged=[PurgedServer(host=item["host"], at=item["at"]) for item in rules["purged"]], private_allowlist=[PrivateAllowlistRule(host=item["host"], include_subdomains=item["include_subdomains"]) for item in rules["private_allowlist"]]))

    async def private_blocked(request: Request) -> Response:
        try:
            body = PrivateBlockedRequest.model_validate_json(await request.body())
        except ValidationError:
            return _error(400, "invalid_request")

        def _apply() -> PrivateBlockedResponse:
            runtime = _runtime()
            own_hosts = (federation_store.iri_host(runtime.public_origin), runtime.handle_host)
            conn = dbm.connect_existing(settings.db_file, readonly=True)
            try:
                allowlist = private_network.get_private_allowlist(conn)
            finally:
                conn.close()
            when = now()
            valid: list[tuple[str, str, private_network.BlockedSource, private_network.BlockedContext, int, float]] = []
            for item in body.events:
                try:
                    host = private_network.normalize_private_allowlist_host(item.host)
                except private_network.PrivateHostError:
                    continue
                if private_network.is_own_host(host, own_hosts=own_hosts):
                    continue
                parent = private_network.find_blocked_parent(host, allowlist)
                if parent is None:
                    continue
                valid.append((host, parent.host, "sidecar", item.context, item.count, min(item.last_at, when)))
            stored = private_network.record_private_blocked_batch(data_dir, valid, now=when) if valid else 0
            return PrivateBlockedResponse(stored=stored, skipped=len(body.events) - stored)

        return _json(await run_in_threadpool(_apply))

    def _report_host(raw: str) -> str | None:
        """The stored form of the host of one item of a report, or ``None`` for a host that is not a valid name and for the host of this server. Such an item is not applied; the other items of the report are."""
        try:
            host = federation_store.normalize_domain(raw)
        except ValueError:
            return None
        return None if host == _own_host() else host

    async def server_contacts(request: Request) -> Response:
        try:
            body = ServerContactsRequest.model_validate_json(await request.body())
        except ValidationError:
            return _error(400, "invalid_request")

        def _apply() -> ServerContactsResponse:
            conn = dbm.connect_existing(settings.db_file)
            try:
                stored = 0
                when = now()
                for item in body.contacts:
                    host = _report_host(item.host)
                    # ``note_rejected`` gives False when the limit of new servers that are not verified is full (decision A4).
                    if host is not None and known_servers.note_rejected(conn, host, reason=item.reason, verified=item.verified, count=item.count, now=min(item.last_at, when)):
                        stored += 1
                conn.commit()
            finally:
                conn.close()
            return ServerContactsResponse(stored=stored, skipped=len(body.contacts) - stored)

        answer = await run_in_threadpool(_apply)
        if answer.skipped:
            # The line has no host: a request without a valid signature can name each host.
            _log.warning("server contacts: %d refused contact sum(s) stored, %d not stored", answer.stored, answer.skipped)
        return _json(answer)

    async def delivery_results(request: Request) -> Response:
        try:
            body = DeliveryResultsRequest.model_validate_json(await request.body())
        except ValidationError:
            return _error(400, "invalid_request")

        def _apply() -> DeliveryResultsResponse:
            conn = dbm.connect_existing(settings.db_file)
            try:
                recorded = 0
                stopped: list[str] = []
                when = now()
                for item in body.results:
                    host = _report_host(item.host)
                    if host is None:
                        continue
                    before = known_servers.get_server(conn, host)
                    after = known_servers.record_delivery_results(conn, host, succeeded=item.succeeded, failed=item.failed, last_success_at=item.last_success_at, last_failure_at=item.last_failure_at, last_error=item.last_error, now=when)
                    recorded += 1
                    if (before is None or known_servers.availability(before) != "unavailable") and known_servers.availability(after) == "unavailable":
                        stopped.append(host)
                conn.commit()
            finally:
                conn.close()
            return DeliveryResultsResponse(recorded=recorded, unavailable=sorted(stopped))

        answer = await run_in_threadpool(_apply)
        for host in answer.unavailable:
            _log.warning("deliveries to %s stop: the deliveries failed on %d days with no success (the server is unavailable)", host, known_servers.UNAVAILABLE_FAILURE_DAYS)
        return _json(answer)

    async def delivery_gone(request: Request) -> Response:
        try:
            body = DeliveryGoneRequest.model_validate_json(await request.body())
        except ValidationError:
            return _error(400, "invalid_request")
        if (body.reason == "http") != (body.status is not None):
            return _error(400, "invalid_request")

        def _apply() -> int:
            # Only an inbox that answered 404 or 410 is gone (design Section 7.4). The availability state covers ``circuit-breaker-ttl``, and each other status removes nothing.
            if body.status not in (404, 410):
                return 0
            from ..federation.knowledge import actors as kf_actors

            conn = dbm.connect_existing(settings.db_file)
            try:
                removed = 0
                for actor_iri in dict.fromkeys(body.actor_ids):
                    removed += federation_store.remove_followers_of_actor(conn, actor_iri)
                    removed += kf_actors.remove_followers_of_actor(conn, actor_iri)
                conn.commit()
                return removed
            finally:
                conn.close()

        removed = await run_in_threadpool(_apply)
        _log.info("delivery gone (%s, status %s): %d follower(s) removed", body.reason, body.status, removed)
        return _json(DeliveryGoneResponse(removed_followers=removed))

    def portable_resolve(request: Request) -> Response:
        did = (request.query_params.get("did") or "").strip()
        path = (request.query_params.get("path") or "").strip()
        if not did or not path:
            return _not_found()
        store = _open_store()
        client_path = client_db.client_db_path(settings.db_file)
        client = client_db.connect_client_existing(client_path, readonly=True) if client_path.exists() else None
        try:
            resolved = portable.resolve_portable_resource(store.conn, client_conn=client, did=did, path=path)
            if resolved is None:
                return _not_found()
            if resolved[0] == "gone":
                return JSONResponse({"error": "gone", "gone_at": resolved[1]}, status_code=410, headers=_NO_STORE)
            assert len(resolved) == 3
            kind, resource_pid, actor_pid = resolved[0], int(resolved[1]), int(resolved[2])
            if kind == "object":
                owning = federation_store.owning_object(store.conn, resource_pid)
                if owning is None:
                    return _not_found()
                obj_row, rend_row = owning
                theme = store.conn.execute("SELECT is_public FROM knowledge_bases WHERE id=?", (obj_row.kb_id,)).fetchone()
                document = dbm.get_document_row(store.conn, obj_row.document_id, kb_id=obj_row.kb_id)
                if theme is None or not theme["is_public"] or document is None or document["hidden"]:
                    return _not_found()
                if rend_row is not None and renditions_store.get_rendition(store.conn, obj_row.document_id, obj_row.kb_id, rend_row.template) is None:
                    return _not_found()
        finally:
            if client is not None:
                client.close()
            store.conn.close()
        return _json(PortableResolveResponse(kind=cast(Literal["actor", "note", "object"], kind), public_id=ids.format_public_id(resource_pid), actor_public_id=ids.format_public_id(actor_pid)))

    def _locate_hashlink(digest: str) -> tuple[str, str] | None:
        store = _open_store()
        try:
            pm = profile_media_store.find_public_profile_media_by_digest(store.conn, digest)
            if pm is not None:
                return pm.store_key, pm.media_type
            actor_ids = set(_actor_account_ids(store))
        finally:
            store.conn.close()
        client_path = client_db.client_db_path(settings.db_file)
        if not actor_ids or not client_path.is_file():
            return None
        client = client_db.connect_client_existing(client_path, readonly=True)
        try:
            up = uploads_store.find_public_upload_by_digest(client, digest, active_account_ids=actor_ids)
            if up is not None and up.store_key and up.media_type:
                return up.store_key, up.media_type
            placeholders = ",".join("?" * len(actor_ids))
            unlisted_up = client.execute(
                f"SELECT u.store_key, u.media_type FROM federation_media_uploads u JOIN federation_notes n ON n.public_id = u.note_public_id WHERE u.digest_multibase=? AND u.status='ready' AND u.store_key IS NOT NULL AND u.media_type IS NOT NULL AND u.note_public_id IS NOT NULL AND n.deleted_at IS NULL AND n.visibility='unlisted' AND u.account_id IN ({placeholders}) ORDER BY u.id LIMIT 1",
                (digest, *sorted(actor_ids)),
            ).fetchone()
            if unlisted_up is not None:
                return str(unlisted_up["store_key"]), str(unlisted_up["media_type"])
            poster_up = uploads_store.find_public_upload_by_poster_digest(client, digest, active_account_ids=actor_ids)
            if poster_up is not None and poster_up.poster_key:
                return poster_up.poster_key, "image/jpeg"
            unlisted_poster = client.execute(
                f"SELECT u.poster_key FROM federation_media_uploads u JOIN federation_notes n ON n.public_id = u.note_public_id WHERE u.poster_digest_multibase=? AND u.status='ready' AND u.poster_key IS NOT NULL AND u.note_public_id IS NOT NULL AND n.deleted_at IS NULL AND n.visibility='unlisted' AND u.account_id IN ({placeholders}) ORDER BY u.id LIMIT 1",
                (digest, *sorted(actor_ids)),
            ).fetchone()
            if unlisted_poster is not None:
                return str(unlisted_poster["poster_key"]), "image/jpeg"
        finally:
            client.close()
        return None

    async def hashlink_media(request: Request) -> Response:
        digest = (request.path_params["digest"] or "").strip()
        if not portable.is_valid_sha256_multibase(digest):
            return _not_found()
        located = await run_in_threadpool(_locate_hashlink, digest)
        if located is None:
            return _not_found()
        store_key, media_type = located
        range_header = request.headers.get("range")
        media_store = get_media_store(settings)
        try:
            if request.method == "HEAD" and not range_header:
                head = await media_store.head(store_key)
                if head is None:
                    return _not_found()
                return Response(
                    content=b"",
                    media_type=media_type,
                    headers={
                        "Content-Length": str(head.content_length),
                        "Accept-Ranges": "bytes",
                        "Cache-Control": "public, max-age=31536000, immutable",
                        "X-Content-Type-Options": "nosniff",
                    },
                )
            obj = await media_store.get(store_key, range_header=range_header)
        except RangeParseError:
            return Response(status_code=416, headers=_NO_STORE)
        except MediaStoreError:
            return _error(503, "media_store_unavailable")
        if obj is None:
            return _not_found()
        headers = {
            "Content-Length": str(obj.content_length),
            "Accept-Ranges": "bytes",
            "Cache-Control": "public, max-age=31536000, immutable",
            "X-Content-Type-Options": "nosniff",
        }
        if obj.content_range:
            headers["Content-Range"] = obj.content_range
        return Response(content=b"" if request.method == "HEAD" else obj.body, status_code=obj.status_code, media_type=media_type, headers=headers)

    def _own_object_public_id(iri: str | None) -> int | None:
        conn = dbm.connect_existing(settings.db_file, readonly=True)
        client_path = client_db.client_db_path(settings.db_file)
        client = client_db.connect_client_existing(client_path, readonly=True) if client_path.exists() else None
        try:
            return _local_object_public_id(_runtime().public_origin, iri, conn=conn, client_conn=client)
        finally:
            if client is not None:
                client.close()
            conn.close()

    async def authorize_object(request: Request) -> Response:
        try:
            body = AuthorizeObjectRequest.model_validate_json(await request.body())
        except ValidationError:
            return _error(400, "invalid_request")
        origin = _runtime().public_origin

        def _check() -> AuthorizeObjectResponse:
            try:
                public_id = ids.parse_public_id(body.object_public_id)
            except ValueError:
                return AuthorizeObjectResponse(allowed=False, public=False)
            store = _open_store()
            client = _client() if client_db.client_db_path(settings.db_file).is_file() else None
            try:
                actor_ids = set(_actor_account_ids(store))
                owning = federation_store.owning_object(store.conn, public_id)
                if owning is not None:
                    obj_row, rend_row = owning
                    if obj_row.account_id not in actor_ids:
                        return AuthorizeObjectResponse(allowed=False, public=False)
                    theme = store.conn.execute("SELECT is_public FROM knowledge_bases WHERE id=?", (obj_row.kb_id,)).fetchone()
                    doc = dbm.get_document_row(store.conn, obj_row.document_id, kb_id=obj_row.kb_id)
                    if theme is None or not theme["is_public"] or doc is None or doc["hidden"]:
                        return AuthorizeObjectResponse(allowed=False, public=False)
                    if rend_row is not None and renditions_store.get_rendition(store.conn, obj_row.document_id, obj_row.kb_id, rend_row.template) is None:
                        return AuthorizeObjectResponse(allowed=False, public=False)
                    return AuthorizeObjectResponse(allowed=True, public=True)
                if client is not None:
                    note = notes_store.get_note(client, public_id)
                else:
                    note = None
                if note is not None and client is not None:
                    if note.deleted_at is not None or note.account_id not in actor_ids:
                        return AuthorizeObjectResponse(allowed=False, public=False)
                    if note.visibility in ("public", "unlisted"):
                        return AuthorizeObjectResponse(allowed=True, public=True)
                    signer = body.signer_actor_iri
                    if not signer:
                        return AuthorizeObjectResponse(allowed=False, public=False)
                    try:
                        author_acc = store.get(note.account_id)
                    except accounts_store.AccountNotFound:
                        return AuthorizeObjectResponse(allowed=False, public=False)
                    author_aliases = portable.actor_iri_aliases(origin, author_acc.public_id, portable_did=author_acc.portable_did, portable_actor_path=author_acc.portable_actor_path, gateways=author_acc.portable_gateways)
                    if any(portable.same_actor_id(signer, alias, conn=store.conn, origin=origin) for alias in author_aliases):
                        return AuthorizeObjectResponse(allowed=True, public=False)
                    if blocks_store.is_actor_blocked(client, note.account_id, signer):
                        return AuthorizeObjectResponse(allowed=False, public=False)
                    if note.visibility == "followers":
                        for (follower_iri,) in store.conn.execute("SELECT actor_iri FROM federation_followers WHERE account_id=?", (note.account_id,)).fetchall():
                            if portable.same_actor_id(signer, str(follower_iri), conn=store.conn, origin=origin):
                                return AuthorizeObjectResponse(allowed=True, public=False)
                        for m in note.mentions:
                            miri = m.get("iri") if isinstance(m, dict) else None
                            if miri and portable.same_actor_id(signer, str(miri), conn=store.conn, origin=origin):
                                return AuthorizeObjectResponse(allowed=True, public=False)
                        return AuthorizeObjectResponse(allowed=False, public=False)
                    if note.visibility == "direct":
                        if any(portable.same_actor_id(signer, r, conn=store.conn, origin=origin) for r in note.direct_recipients):
                            return AuthorizeObjectResponse(allowed=True, public=False)
                        return AuthorizeObjectResponse(allowed=False, public=False)
                    when = now()
                    if note.target_kb_id is not None:
                        kb_row = store.conn.execute("SELECT number FROM knowledge_bases WHERE id=? AND is_personal=0", (note.target_kb_id,)).fetchone()
                        if kb_row is None or kb_row["number"] is None:
                            return AuthorizeObjectResponse(allowed=False, public=False)
                        kb_num = int(kb_row["number"])
                        if portable.same_actor_id(signer, f"{origin.rstrip('/')}/ap/kb/{kb_num}", conn=store.conn, origin=origin):
                            return AuthorizeObjectResponse(allowed=True, public=False)
                        for (member_aid,) in store.conn.execute("SELECT account_id FROM kb_memberships WHERE kb_id=? AND state='active'", (note.target_kb_id,)).fetchall():
                            try:
                                m_acc = store.get(int(member_aid))
                            except accounts_store.AccountNotFound:
                                continue
                            m_aliases = portable.actor_iri_aliases(origin, m_acc.public_id, portable_did=m_acc.portable_did, portable_actor_path=m_acc.portable_actor_path, gateways=m_acc.portable_gateways)
                            if any(portable.same_actor_id(signer, alias, conn=store.conn, origin=origin) for alias in m_aliases):
                                return AuthorizeObjectResponse(allowed=True, public=False)
                        for (grant_iri,) in store.conn.execute("SELECT actor_iri FROM kf_grants WHERE kb_number=? AND revoked_at IS NULL AND published_at<=? AND end_time>?", (kb_num, when, when)).fetchall():
                            if portable.same_actor_id(signer, str(grant_iri), conn=store.conn, origin=origin):
                                return AuthorizeObjectResponse(allowed=True, public=False)
                        return AuthorizeObjectResponse(allowed=False, public=False)
                    if note.target_kb_iri:
                        has_grant = any(portable.same_actor_id(str(r[0]), note.target_kb_iri, conn=store.conn, origin=origin) for r in store.conn.execute("SELECT kb_iri FROM kf_received_grants WHERE account_id=? AND revoked_at IS NULL AND published_at<=? AND end_time>?", (note.account_id, when, when)).fetchall())
                        if has_grant and portable.same_actor_id(signer, note.target_kb_iri, conn=store.conn, origin=origin):
                            return AuthorizeObjectResponse(allowed=True, public=False)
                    return AuthorizeObjectResponse(allowed=False, public=False)
                if _has_scribe_tables(store.conn):
                    entry = kb_cases.get_timeline_entry_by_public_id(store.conn, public_id)
                    if entry is not None:
                        if entry["deleted_at"] is not None:
                            return AuthorizeObjectResponse(allowed=False, public=False)
                        kb_row = store.conn.execute("SELECT id, number, scribe_federation_scope FROM knowledge_bases WHERE id=?", (int(entry["kb_id"]),)).fetchone()
                        if kb_row is None:
                            return AuthorizeObjectResponse(allowed=False, public=False)
                        if entry["author_kind"] == "agent" and entry["author_agent_id"] is not None:
                            ag = kb_cases.get_agent_identity(store.conn, int(entry["author_agent_id"]))
                            if ag is None or ag["status"] not in ("active", "paused"):
                                return AuthorizeObjectResponse(allowed=False, public=False)
                        vis = str(entry["visibility"] or "public")
                        if vis in ("public", "unlisted"):
                            return AuthorizeObjectResponse(allowed=True, public=True)
                        ok = _scribe_signer_authorized(
                            store.conn,
                            origin,
                            kb_id=int(kb_row["id"]),
                            kb_num=None if kb_row["number"] is None else int(kb_row["number"]),
                            kb_scope=str(kb_row["scribe_federation_scope"] or "local_only"),
                            visibility=vis,
                            author_kind=str(entry["author_kind"]),
                            author_agent_id=None if entry["author_agent_id"] is None else int(entry["author_agent_id"]),
                            author_account_id=None if entry["author_account_id"] is None else int(entry["author_account_id"]),
                            author_actor_iri=str(entry["author_actor_iri"]),
                            mentions=entry.get("mentions") or (),
                            signer=body.signer_actor_iri,
                        )
                        return AuthorizeObjectResponse(allowed=ok, public=False)
                    post = kb_cases.get_scriptorium_post_by_object_public_id(store.conn, public_id)
                    if post is not None:
                        return AuthorizeObjectResponse(allowed=True, public=True)
                return AuthorizeObjectResponse(allowed=False, public=False)
            finally:
                if client is not None:
                    client.close()
                store.conn.close()

        return _json(await run_in_threadpool(_check))

    async def kb_inbox_events(request: Request) -> Response:
        try:
            body = KbInboxEventRequest.model_validate_json(await request.body())
        except ValidationError:
            return _error(400, "invalid_request")
        origin = _runtime().public_origin

        def _apply() -> KbInboxEventResponse:
            when = now()
            store = _open_store()
            client = _client()
            try:
                kb_row = store.conn.execute("SELECT id, number, state, scribe_federation_state, scribe_note_visibility, scribe_federation_scope FROM knowledge_bases WHERE number=? AND is_personal=0 AND account_id IS NULL AND is_public=1 AND knowledge_type IN ('real', 'fictional')", (int(body.kb_number),)).fetchone()
                if kb_row is None:
                    return KbInboxEventResponse(accepted=False, reason="kb_not_found")
                refusal = inbound_peer_refusal(store.conn, settings.db_file, origin, InboxActor(iri=body.signer_actor_iri, inbox=body.signer_actor_iri, shared_inbox=None), now=when)
                if refusal is not None:
                    return KbInboxEventResponse(accepted=False, reason=refusal)
                kb_id = int(kb_row["id"])
                kb_num = int(kb_row["number"])
                expected_kb_iri = f"{origin.rstrip('/')}/ap/kb/{kb_num}"
                actor_ids = set(_actor_account_ids(store))
                local_members = [int(r[0]) for r in store.conn.execute("SELECT account_id FROM kb_memberships WHERE kb_id=? AND state='active'", (kb_id,)).fetchall() if int(r[0]) in actor_ids]
                remote_grantees = [str(r[0]) for r in store.conn.execute("SELECT DISTINCT actor_iri FROM kf_grants WHERE kb_number=? AND revoked_at IS NULL AND published_at<=? AND end_time>?", (kb_num, when, when)).fetchall()]
                is_member = False
                for member_aid in local_members:
                    try:
                        m_acc = store.get(member_aid)
                    except accounts_store.AccountNotFound:
                        continue
                    aliases = portable.actor_iri_aliases(origin, m_acc.public_id, portable_did=m_acc.portable_did, portable_actor_path=m_acc.portable_actor_path, gateways=m_acc.portable_gateways)
                    if any(portable.same_actor_id(body.signer_actor_iri, alias, conn=store.conn, origin=origin) for alias in aliases):
                        is_member = True
                        break
                    for ag in kb_cases.list_agent_identities(store.conn, member_aid, include_revoked=False) if _has_scribe_tables(store.conn) else ():
                        if ag["status"] == "active" and portable.same_actor_id(body.signer_actor_iri, f"{origin.rstrip('/')}/ap/actors/{ag['agent_id']}", conn=store.conn, origin=origin):
                            is_member = True
                            break
                    if is_member:
                        break
                if not is_member and _has_scribe_tables(store.conn):
                    if portable.same_actor_id(body.signer_actor_iri, f"{origin.rstrip('/')}/ap/actors/{SCRIPTORIUM_ACTOR_ID}", conn=store.conn, origin=origin):
                        is_member = True
                if not is_member:
                    is_member = any(portable.same_actor_id(body.signer_actor_iri, grantee, conn=store.conn, origin=origin) for grantee in remote_grantees)
                if not is_member:
                    # Also handle public/followers Scribe timeline replies delivered directly to the KB inbox.
                    if _has_scribe_tables(store.conn):
                        s_state = str(kb_row["scribe_federation_state"] or "disabled")
                        s_scope = str(kb_row["scribe_federation_scope"] or "local_only")
                        if body.activity_type == "Create" and body.object is not None and body.object.in_reply_to:
                            parent = kb_cases.get_timeline_entry_by_object_iri(store.conn, body.object.in_reply_to)
                            if parent is None:
                                pid = _local_object_public_id(origin, body.object.in_reply_to, conn=store.conn)
                                if pid is not None:
                                    parent = kb_cases.get_timeline_entry_by_public_id(store.conn, pid)
                            if parent is not None and int(parent["kb_id"]) == kb_id and parent["deleted_at"] is None:
                                if s_state == "terminated":
                                    return KbInboxEventResponse(accepted=False, reason="scribe_terminated")
                                if s_state != "active" or str(kb_row["state"] or "active") == "archived":
                                    return KbInboxEventResponse(accepted=False, reason="scribe_external_disabled")
                                if s_scope == "local_only" and not _same_origin(body.signer_actor_iri, origin):
                                    return KbInboxEventResponse(accepted=False, reason="scribe_external_disabled")
                                is_member = _scribe_signer_authorized(
                                    store.conn,
                                    origin,
                                    kb_id=kb_id,
                                    kb_num=kb_num,
                                    kb_scope=s_scope,
                                    visibility=str(parent["visibility"]),
                                    author_kind=str(parent["author_kind"]),
                                    author_agent_id=None if parent["author_agent_id"] is None else int(parent["author_agent_id"]),
                                    author_account_id=None if parent["author_account_id"] is None else int(parent["author_account_id"]),
                                    author_actor_iri=str(parent["author_actor_iri"]),
                                    mentions=parent.get("mentions") or (),
                                    signer=body.signer_actor_iri,
                                )
                    if not is_member:
                        return KbInboxEventResponse(accepted=False, reason="not_member")
                relay_recipients = [grantee for grantee in remote_grantees if not portable.same_actor_id(grantee, body.signer_actor_iri, conn=store.conn, origin=origin)]
                s_state = str(kb_row["scribe_federation_state"] or "disabled")
                s_scope = str(kb_row["scribe_federation_scope"] or "local_only")
                if body.activity_type == "Delete":
                    deleted_iri = body.deleted_iri or (body.object.object_iri if body.object is not None else None)
                    if not deleted_iri:
                        return KbInboxEventResponse(accepted=False, reason="invalid_object")
                    if _has_scribe_tables(store.conn):
                        scribe_existing = kb_cases.get_timeline_entry_by_object_iri(store.conn, deleted_iri)
                        if scribe_existing is not None and int(scribe_existing["kb_id"]) == kb_id:
                            if s_state == "terminated":
                                return KbInboxEventResponse(accepted=False, reason="scribe_terminated")
                            if s_state != "active":
                                return KbInboxEventResponse(accepted=False, reason="scribe_external_disabled")
                            if s_scope == "local_only" and not _same_origin(body.signer_actor_iri, origin):
                                return KbInboxEventResponse(accepted=False, reason="scribe_external_disabled")
                            if portable.same_actor_id(str(scribe_existing["author_actor_iri"]), body.signer_actor_iri, conn=store.conn, origin=origin):
                                wconn = dbm.connect_existing(settings.db_file)
                                try:
                                    kb_cases.soft_delete_timeline_entry(wconn, int(scribe_existing["id"]), now=when)
                                    wconn.commit()
                                finally:
                                    wconn.close()
                                return KbInboxEventResponse(accepted=True, relay_recipients=relay_recipients)
                    rows = client.execute("SELECT id, author_iri, target_kb_iri FROM federation_timeline_items WHERE object_iri=? AND visibility='kb'", (deleted_iri,)).fetchall()
                    delete_ids = [int(r["id"]) for r in rows if r["target_kb_iri"] and portable.same_actor_id(str(r["target_kb_iri"]), expected_kb_iri, conn=store.conn, origin=origin) and portable.same_actor_id(str(r["author_iri"]), body.signer_actor_iri, conn=store.conn, origin=origin)]
                    if delete_ids:
                        placeholders = ",".join("?" * len(delete_ids))
                        client.execute(f"DELETE FROM federation_timeline_items WHERE id IN ({placeholders})", tuple(delete_ids))
                        client.commit()
                    return KbInboxEventResponse(accepted=True, relay_recipients=relay_recipients)
                obj = body.object
                if obj is None or not portable.same_actor_id(obj.author.iri, body.signer_actor_iri, conn=store.conn, origin=origin):
                    return KbInboxEventResponse(accepted=False, reason="invalid_object")
                # Check if this KB inbox event targets the Scribe timeline (reply or update to Scribe entry).
                scribe_parent = None
                scribe_existing = None
                if _has_scribe_tables(store.conn):
                    scribe_existing = kb_cases.get_timeline_entry_by_object_iri(store.conn, obj.object_iri)
                    if scribe_existing is None and body.activity_type == "Create" and obj.in_reply_to:
                        cand = kb_cases.get_timeline_entry_by_object_iri(store.conn, obj.in_reply_to)
                        if cand is None:
                            pid = _local_object_public_id(origin, obj.in_reply_to, conn=store.conn)
                            if pid is not None:
                                cand = kb_cases.get_timeline_entry_by_public_id(store.conn, pid)
                        if cand is not None and int(cand["kb_id"]) == kb_id and cand["deleted_at"] is None:
                            scribe_parent = cand
                if scribe_existing is not None or scribe_parent is not None:
                    if s_state == "terminated":
                        return KbInboxEventResponse(accepted=False, reason="scribe_terminated")
                    if s_state != "active" or str(kb_row["state"] or "active") == "archived":
                        return KbInboxEventResponse(accepted=False, reason="scribe_external_disabled")
                    if s_scope == "local_only" and not _same_origin(body.signer_actor_iri, origin):
                        return KbInboxEventResponse(accepted=False, reason="scribe_external_disabled")
                    obj_refusal = _object_refusal(store.conn, origin, obj)
                    if obj_refusal is not None:
                        return KbInboxEventResponse(accepted=False, reason=obj_refusal)
                    clean_html = usercontent.sanitize_remote_html(obj.content_html or "")
                    plain_text = usercontent.remote_item_text(clean_html) or ""
                    clean_summary = (usercontent.remote_item_text(usercontent.sanitize_remote_html(obj.summary)) or None) if obj.summary else None
                    wconn = dbm.connect_existing(settings.db_file)
                    try:
                        if scribe_existing is not None and body.activity_type == "Update" and int(scribe_existing["kb_id"]) == kb_id:
                            if portable.same_actor_id(str(scribe_existing["author_actor_iri"]), body.signer_actor_iri, conn=store.conn, origin=origin):
                                wconn.execute("UPDATE scribe_timeline_entries SET content_text=?, content_html=?, summary=?, updated_at=? WHERE id=? AND deleted_at IS NULL", (plain_text, clean_html, clean_summary, when, int(scribe_existing["id"])))
                                wconn.commit()
                            return KbInboxEventResponse(accepted=True, relay_recipients=relay_recipients)
                        if scribe_parent is not None and kb_cases.get_timeline_entry_by_object_iri(wconn, obj.object_iri) is None:
                            kb_cases.create_timeline_entry(
                                wconn,
                                kb_id=kb_id,
                                case_id=None if scribe_parent["case_id"] is None else int(scribe_parent["case_id"]),
                                parent_entry_id=int(scribe_parent["id"]),
                                in_reply_to_iri=obj.in_reply_to,
                                author_kind="account" if _same_origin(obj.author.iri, origin) else "remote",
                                author_actor_iri=obj.author.iri,
                                author_handle=(obj.author.handle or obj.author.iri),
                                author_display_name=(obj.author.name or obj.author.handle or obj.author.iri),
                                entry_kind="feedback",
                                visibility=str(scribe_parent["visibility"]),
                                content_text=plain_text,
                                content_html=clean_html,
                                summary=clean_summary,
                                origin=origin,
                                object_iri=obj.object_iri,
                                now=when,
                            )
                            wconn.commit()
                    finally:
                        wconn.close()
                    return KbInboxEventResponse(accepted=True, relay_recipients=relay_recipients)
                if obj.visibility != "kb" or not obj.target_kb_iri:
                    return KbInboxEventResponse(accepted=False, reason="invalid_object")
                if not portable.same_actor_id(obj.target_kb_iri, expected_kb_iri, conn=store.conn, origin=origin):
                    return KbInboxEventResponse(accepted=False, reason="invalid_object")
                obj_refusal = _object_refusal(store.conn, origin, obj)
                if obj_refusal is not None:
                    return KbInboxEventResponse(accepted=False, reason=obj_refusal)
                item = resolve_inbound_ap_language(obj.model_dump(mode="json"))
                blocked_members = blocks_store.blocked_account_ids(client, [body.signer_actor_iri, obj.author.iri], local_members)
                target_accounts = [aid for aid in local_members if aid not in blocked_members]
                if body.activity_type == "Update":
                    client_store.update_timeline_items(client, item=item, now=when)
                else:
                    for aid in target_accounts:
                        client_store.upsert_timeline_item(client, account_id=aid, item=item, announced_by=None, in_timeline=True, now=when)
                if target_accounts:
                    _upsert_timeline_actor(client, obj.author, now_ts=when)
                    _register_hashlink_gateways(client, _object_hashlink_urls(obj), obj.author.gateways, now_ts=when)
                client.commit()
                return KbInboxEventResponse(accepted=True, relay_recipients=relay_recipients)
            finally:
                client.close()
                store.conn.close()

        return _json(await run_in_threadpool(_apply))

    def scribe_delivery(request: Request) -> Response:
        raw_id = request.path_params["target_id"]
        origin = _runtime().public_origin
        base_origin = origin.rstrip("/")
        store = _open_store()
        try:
            if not _has_scribe_tables(store.conn):
                return _json(ScribeDeliveryResponse(kind="not_scribe", federation_scope="external_allowed", scribe_state="none", visibility="public"))

            def _filter_recipients(rows: list[dict[str, Any]], scope: str) -> list[ScribeDeliveryRecipient]:
                seen: set[str] = set()
                out: list[ScribeDeliveryRecipient] = []
                for row in rows:
                    iri = str(row["actor_iri"])
                    if iri in seen:
                        continue
                    seen.add(iri)
                    if scope == "local_only" and not _same_origin(iri, origin):
                        continue
                    host = _remote_host(iri, origin)
                    if host is not None and (federation_store.blocking_domain(store.conn, host) is not None or _unavailable(store.conn, host)):
                        continue
                    out.append(ScribeDeliveryRecipient(actor_iri=iri, inbox_iri=str(row["inbox_iri"]), shared_inbox_iri=row["shared_inbox_iri"]))
                return out

            kb_num = _parse_kb_actor_target(raw_id)
            if kb_num is not None:
                kb_row = store.conn.execute("SELECT id, number, scribe_federation_state, scribe_note_visibility, scribe_federation_scope FROM knowledge_bases WHERE number=? AND is_personal=0", (kb_num,)).fetchone()
                if kb_row is None:
                    return _not_found()
                s_state = str(kb_row["scribe_federation_state"] or "disabled")
                s_scope = str(kb_row["scribe_federation_scope"] or "local_only")
                s_vis = str(kb_row["scribe_note_visibility"] or "public")
                kb_vis: Literal["public", "unlisted", "followers", "kb"] = s_vis if s_vis in ("public", "unlisted", "followers", "kb") else "public"
                f_rows = kb_cases.list_scribe_followers(store.conn, target_kind="kb", target_id=int(kb_row["id"]))
                return _json(
                    ScribeDeliveryResponse(
                        kind="scribe_entry",
                        federation_scope="external_allowed" if s_scope == "external_allowed" else "local_only",
                        scribe_state="terminated" if s_state == "terminated" else ("active" if s_state == "active" else "disabled"),
                        visibility=kb_vis,
                        kb_number=ids.format_public_id(int(kb_row["number"])),
                        kb_actor_iri=f"{base_origin}/ap/kb/{ids.format_public_id(int(kb_row['number']))}",
                        followers=_filter_recipients(f_rows, s_scope),
                    )
                )

            obj_pid = _parse_actor_id(raw_id)
            if obj_pid is None:
                return _not_found()
            entry = kb_cases.get_timeline_entry_by_public_id(store.conn, obj_pid)
            post = kb_cases.get_scriptorium_post_by_object_public_id(store.conn, obj_pid)
            if entry is None and post is None:
                return _json(ScribeDeliveryResponse(kind="not_scribe", federation_scope="external_allowed", scribe_state="none", visibility="public"))

            if entry is not None:
                kb_id = int(entry["kb_id"])
            else:
                assert post is not None
                kb_id = int(post["kb_id"])
            kb_row = store.conn.execute("SELECT id, number, scribe_federation_state, scribe_note_visibility, scribe_federation_scope FROM knowledge_bases WHERE id=?", (kb_id,)).fetchone()
            s_state = str(kb_row["scribe_federation_state"] or "disabled") if kb_row is not None else "disabled"
            s_scope = str(kb_row["scribe_federation_scope"] or "local_only") if kb_row is not None else "local_only"
            vis_raw = str(entry["visibility"]) if entry is not None else "public"
            vis: Literal["public", "unlisted", "followers", "kb"] = vis_raw if vis_raw in ("public", "unlisted", "followers", "kb") else "public"
            kb_num_val = int(kb_row["number"]) if kb_row is not None and kb_row["number"] is not None else None
            kb_number_str = ids.format_public_id(kb_num_val) if kb_num_val is not None else None
            kb_actor_iri = f"{base_origin}/ap/kb/{kb_number_str}" if kb_number_str is not None else None

            raw_followers: list[dict[str, Any]] = []
            if entry is not None:
                if entry["author_kind"] == "agent" and entry["author_agent_id"] is not None:
                    raw_followers.extend(kb_cases.list_scribe_followers(store.conn, target_kind="agent", target_id=int(entry["author_agent_id"])))
                else:
                    raw_followers.extend(kb_cases.list_scribe_followers(store.conn, target_kind="scriptorium", target_id=0))
                raw_followers.extend(kb_cases.list_scribe_followers(store.conn, target_kind="kb", target_id=kb_id))
                if vis == "kb":
                    raw_followers = [
                        row
                        for row in raw_followers
                        if _scribe_signer_authorized(
                            store.conn,
                            origin,
                            kb_id=kb_id,
                            kb_num=kb_num_val,
                            kb_scope=s_scope,
                            visibility="kb",
                            author_kind=str(entry["author_kind"]),
                            author_agent_id=None if entry["author_agent_id"] is None else int(entry["author_agent_id"]),
                            author_account_id=None if entry["author_account_id"] is None else int(entry["author_account_id"]),
                            author_actor_iri=str(entry["author_actor_iri"]),
                            mentions=entry.get("mentions") or (),
                            signer=str(row["actor_iri"]),
                        )
                    ]
            else:
                raw_followers.extend(kb_cases.list_scribe_followers(store.conn, target_kind="scriptorium", target_id=0))
                kb_actor_iri = None
            effective_scope = "external_allowed" if entry is None else s_scope
            if vis == "kb" and effective_scope == "local_only":
                # Keep KB-scoped local_only deliveries strictly within same-server actors.
                kb_actor_iri = None
            return _json(
                ScribeDeliveryResponse(
                    kind="scriptorium_post" if post is not None and entry is None else "scribe_entry",
                    federation_scope="external_allowed" if effective_scope == "external_allowed" else "local_only",
                    scribe_state="terminated" if s_state == "terminated" else ("active" if s_state == "active" else "disabled"),
                    visibility=vis,
                    kb_number=kb_number_str,
                    kb_actor_iri=kb_actor_iri,
                    followers=_filter_recipients(raw_followers, effective_scope),
                )
            )
        finally:
            store.conn.close()

    async def scribe_inbound_check(request: Request) -> Response:
        try:
            body = ScribeInboundCheckRequest.model_validate_json(await request.body())
        except ValidationError:
            return _error(400, "invalid_request")
        origin = _runtime().public_origin

        def _check() -> ScribeInboundCheckResponse:
            store = _open_store()
            try:
                if not _has_scribe_tables(store.conn):
                    return ScribeInboundCheckResponse(allowed=True)
                same_srv = _same_origin(body.signer_actor_iri, origin)
                is_undo_or_delete = body.activity_type in ("Undo", "Delete")
                if body.target_kind == "object":
                    obj_pid = _local_object_public_id(origin, body.target_id, conn=store.conn) or _parse_actor_id(body.target_id)
                    if obj_pid is None:
                        return ScribeInboundCheckResponse(allowed=True)
                    entry = kb_cases.get_timeline_entry_by_public_id(store.conn, obj_pid)
                    post = kb_cases.get_scriptorium_post_by_object_public_id(store.conn, obj_pid) if entry is None else None
                    if entry is None and post is None:
                        return ScribeInboundCheckResponse(allowed=True)
                    if entry is not None:
                        kb_id = int(entry["kb_id"])
                    else:
                        assert post is not None
                        kb_id = int(post["kb_id"])
                    kb_row = store.conn.execute("SELECT state, scribe_federation_state, scribe_federation_scope FROM knowledge_bases WHERE id=?", (kb_id,)).fetchone()
                    if kb_row is None:
                        return ScribeInboundCheckResponse(allowed=False, reason="not_found")
                    s_state = str(kb_row["scribe_federation_state"] or "disabled")
                    s_scope = str(kb_row["scribe_federation_scope"] or "local_only")
                    if s_state == "terminated":
                        return ScribeInboundCheckResponse(allowed=False, reason="scribe_terminated")
                    if s_state != "active" or str(kb_row["state"] or "active") == "archived":
                        return ScribeInboundCheckResponse(allowed=False, reason="scribe_disabled")
                    if s_scope == "local_only" and not same_srv:
                        return ScribeInboundCheckResponse(allowed=False, reason="scribe_external_disabled")
                    return ScribeInboundCheckResponse(allowed=True)
                if body.target_kind == "kb":
                    kb_num = _parse_actor_id(body.target_id)
                    kb_row = None if kb_num is None else store.conn.execute("SELECT state, scribe_federation_state, scribe_federation_scope FROM knowledge_bases WHERE number=? AND is_personal=0", (kb_num,)).fetchone()
                    if kb_row is None:
                        return ScribeInboundCheckResponse(allowed=True)
                    s_state = str(kb_row["scribe_federation_state"] or "disabled")
                    s_scope = str(kb_row["scribe_federation_scope"] or "local_only")
                    if not is_undo_or_delete and s_state == "terminated":
                        return ScribeInboundCheckResponse(allowed=False, reason="scribe_terminated")
                    if not is_undo_or_delete and (s_state != "active" or str(kb_row["state"] or "active") == "archived"):
                        return ScribeInboundCheckResponse(allowed=False, reason="scribe_disabled")
                    if not is_undo_or_delete and s_scope == "local_only" and not same_srv:
                        return ScribeInboundCheckResponse(allowed=False, reason="scribe_external_disabled")
                    return ScribeInboundCheckResponse(allowed=True)
                if body.target_kind == "agent":
                    ag_match = _find_agent_actor(store.conn, public_id=body.target_id)
                    if ag_match is None:
                        return ScribeInboundCheckResponse(allowed=True)
                    allowed_kbs = ag_match[0].get("allowed_kb_numbers")
                    if not is_undo_or_delete and allowed_kbs is not None and not same_srv:
                        for kb_num_str in allowed_kbs:
                            kb_num_val = _parse_actor_id(str(kb_num_str))
                            if kb_num_val is not None:
                                krow = store.conn.execute("SELECT scribe_federation_state, scribe_federation_scope FROM knowledge_bases WHERE number=? AND is_personal=0", (kb_num_val,)).fetchone()
                                if krow is not None and str(krow["scribe_federation_state"] or "disabled") == "active" and str(krow["scribe_federation_scope"] or "local_only") == "external_allowed":
                                    return ScribeInboundCheckResponse(allowed=True)
                        return ScribeInboundCheckResponse(allowed=False, reason="scribe_external_disabled")
                    return ScribeInboundCheckResponse(allowed=True)
                return ScribeInboundCheckResponse(allowed=True)
            finally:
                store.conn.close()

        return _json(await run_in_threadpool(_check))

    base_note_routes = note_internal_routes(settings, now=now, origin=lambda: _runtime().public_origin, open_store=_open_store, open_client=_client, actor_account_ids=_actor_account_ids, ensure_portable_identity=_ensure_portable_identity)
    base_collection_routes = collection_internal_routes(origin=lambda: _runtime().public_origin, open_store=_open_store, open_client=_client, actor_account_ids=_actor_account_ids, open_writer=lambda: dbm.connect_existing(settings.db_file), ensure_portable_identity=_ensure_portable_identity)
    base_note_endpoint = next(r.endpoint for r in base_note_routes if isinstance(r, Route) and r.path == "/notes/{public_id}")
    base_collection_endpoint = next(r.endpoint for r in base_collection_routes if isinstance(r, Route) and r.path == "/objects/{public_id}/collections/{name}")

    def scribe_note_record(request: Request) -> Response:
        resp = base_note_endpoint(request)
        if resp.status_code != 404:
            return resp
        try:
            public_id = ids.parse_public_id(request.path_params["public_id"])
        except ValueError:
            return _not_found()
        origin = _runtime().public_origin
        base_origin = origin.rstrip("/")
        store = _open_store()
        try:
            if not _has_scribe_tables(store.conn):
                return resp
            entry = kb_cases.get_timeline_entry_by_public_id(store.conn, public_id)
            post = kb_cases.get_scriptorium_post_by_object_public_id(store.conn, public_id)
            if entry is None and post is None:
                return resp
            if entry is not None and entry["deleted_at"] is not None:
                return JSONResponse({"error": "gone", "gone_at": float(entry["deleted_at"])}, status_code=410, headers=_NO_STORE)
            if entry is not None:
                kb_id = int(entry["kb_id"])
            else:
                assert post is not None
                kb_id = int(post["kb_id"])
            kb_row = store.conn.execute("SELECT id, number, scribe_federation_scope FROM knowledge_bases WHERE id=?", (kb_id,)).fetchone()
            kb_actor_iri = f"{base_origin}/ap/kb/{ids.format_public_id(int(kb_row['number']))}" if kb_row is not None and kb_row["number"] is not None else None
            if entry is not None:
                if entry["author_kind"] == "scriptorium":
                    actor_public_id = SCRIPTORIUM_ACTOR_ID
                elif entry["author_kind"] == "agent" and entry["author_agent_id"] is not None:
                    ag = kb_cases.get_agent_identity(store.conn, int(entry["author_agent_id"]))
                    if ag is None or ag["status"] not in ("active", "paused"):
                        return _not_found()
                    actor_public_id = str(ag["agent_id"])
                elif entry["author_kind"] == "account" and entry["author_account_id"] is not None:
                    try:
                        acc = store.get(int(entry["author_account_id"]))
                    except accounts_store.AccountNotFound:
                        return _not_found()
                    if not _is_actor(acc):
                        return _not_found()
                    actor_public_id = str(acc.public_id)
                else:
                    return _not_found()
                counts = kb_cases.reaction_counts(store.conn, [int(entry["id"])])[int(entry["id"])]
                raw_vis = str(entry["visibility"] or "public")
                vis = cast(Literal["public", "unlisted", "followers", "direct", "kb"], raw_vis if raw_vis in ("public", "unlisted", "followers", "kb") else "public")
                mentions = [NoteMention(handle=m.get("handle"), iri=m.get("iri")) for m in (entry.get("mentions") or []) if isinstance(m, dict)]
                attachments: list[NoteAttachment] = []
                for att in entry.get("attachments") or []:
                    if not isinstance(att, dict) or not att.get("url"):
                        continue
                    url_val = str(att["url"])
                    if url_val.startswith("/"):
                        url_val = f"{base_origin}{url_val}"
                    raw_kind = str(att.get("kind") or "image")
                    att_kind: Literal["image", "video", "audio"] = "video" if raw_kind == "video" else ("audio" if raw_kind == "audio" else "image")
                    attachments.append(
                        NoteAttachment(
                            url=url_val,
                            kind=att_kind,
                            media_type=str(att.get("mediaType") or att.get("media_type") or "image/png"),
                            name=att.get("name"),
                            width=att.get("width"),
                            height=att.get("height"),
                            blurhash=att.get("blurhash"),
                        )
                    )
                meta = entry.get("metadata") if isinstance(entry.get("metadata"), dict) else {}
                permalink_url = meta.get("permalink_url") if isinstance(meta, dict) else None
                edited_at = float(entry["updated_at"]) if float(entry["updated_at"]) > float(entry["created_at"]) else None
                record = NoteRecord(
                    public_id=str(entry["number"]),
                    actor_public_id=actor_public_id,
                    type="Note",
                    content=nh3.clean(str(entry["content_html"] or "")),
                    summary=entry["summary"],
                    sensitive=False,
                    language=None,
                    in_reply_to=entry["in_reply_to_iri"],
                    audience=kb_actor_iri if vis == "kb" else None,
                    mentions=mentions,
                    tags=[NoteTag(name="#scriptorium", href=f"{base_origin}/ap/actors/{SCRIPTORIUM_ACTOR_ID}")] if actor_public_id == SCRIPTORIUM_ACTOR_ID else [],
                    published_at=float(entry["created_at"]),
                    updated_at=float(entry["updated_at"]),
                    edited_at=edited_at,
                    quote_policy="nobody",
                    quote=None,
                    quote_authorization=None,
                    likes=counts["like"],
                    shares=counts["announce"],
                    url=str(permalink_url) if isinstance(permalink_url, str) and permalink_url else None,
                    attachments=attachments,
                    visibility=vis,
                    target_kb_iri=kb_actor_iri if vis == "kb" else None,
                )
                return _json(record)
            assert post is not None
            meta = post.get("metadata") if isinstance(post.get("metadata"), dict) else {}
            permalink_url = meta.get("permalink_url") if isinstance(meta, dict) else None
            record = NoteRecord(
                public_id=str(post["object_public_id"]),
                actor_public_id=SCRIPTORIUM_ACTOR_ID,
                type="Note",
                content=nh3.clean(str(post["content_html"] or "")),
                summary=None,
                sensitive=False,
                language=None,
                in_reply_to=None,
                audience=None,
                mentions=[],
                tags=[],
                published_at=float(post["created_at"]),
                updated_at=float(post["created_at"]),
                edited_at=None,
                quote_policy="nobody",
                quote=None,
                quote_authorization=None,
                likes=0,
                shares=0,
                url=str(permalink_url) if isinstance(permalink_url, str) and permalink_url else None,
                visibility="public",
            )
            return _json(record)
        finally:
            store.conn.close()

    def scribe_object_collection(request: Request) -> Response:
        resp = base_collection_endpoint(request)
        if resp.status_code != 404:
            return resp
        name = request.path_params["name"]
        if name not in ("replies", "likes", "shares"):
            return resp
        try:
            public_id = ids.parse_public_id(request.path_params["public_id"])
        except ValueError:
            return _not_found()
        query = request.query_params
        cursor = query.get("cursor")
        if set(query) - {"cursor"} or (cursor is not None and not (cursor.isascii() and cursor.isdigit() and len(cursor) <= 6)):
            return _error(400, "invalid_request")
        if cursor is not None and name != "replies":
            return _not_found()
        store = _open_store()
        try:
            if not _has_scribe_tables(store.conn):
                return resp
            entry = kb_cases.get_timeline_entry_by_public_id(store.conn, public_id)
            post = kb_cases.get_scriptorium_post_by_object_public_id(store.conn, public_id) if entry is None else None
            if entry is not None:
                if entry["deleted_at"] is not None or str(entry["visibility"] or "public") not in ("public", "unlisted"):
                    return _not_found()
                if name != "replies":
                    counts = kb_cases.reaction_counts(store.conn, [int(entry["id"])])[int(entry["id"])]
                    return _json(StructuredObjectCollectionResponse(items=[], total=counts["like" if name == "likes" else "announce"], prev_cursor=None, next_cursor=None))
                reply_rows = store.conn.execute(
                    "SELECT object_iri FROM scribe_timeline_entries WHERE parent_entry_id=? AND deleted_at IS NULL AND visibility IN ('public', 'unlisted') ORDER BY id",
                    (int(entry["id"]),),
                ).fetchall()
                all_items = [str(r[0]) for r in reply_rows]
            elif post is not None:
                if name != "replies":
                    return _json(StructuredObjectCollectionResponse(items=[], total=0, prev_cursor=None, next_cursor=None))
                reply_rows = store.conn.execute(
                    "SELECT object_iri FROM scribe_timeline_entries WHERE in_reply_to_iri=? AND deleted_at IS NULL AND visibility IN ('public', 'unlisted') ORDER BY id",
                    (str(post["object_iri"]),),
                ).fetchall()
                all_items = [str(r[0]) for r in reply_rows]
            else:
                return resp
        finally:
            store.conn.close()
        page_size = 20
        if cursor is None:
            return _json(StructuredObjectCollectionResponse(items=all_items[:page_size], total=len(all_items), prev_cursor=None, next_cursor=str(page_size) if len(all_items) > page_size else None))
        offset = int(cursor)
        if offset < 0 or (offset > 0 and offset >= len(all_items)):
            return _not_found()
        page_items = all_items[offset : offset + page_size]
        prev_cursor = str(max(0, offset - page_size)) if offset > 0 else None
        next_cursor = str(offset + page_size) if offset + page_size < len(all_items) else None
        return _json(StructuredObjectCollectionResponse(items=page_items, total=len(all_items), prev_cursor=prev_cursor, next_cursor=next_cursor))

    return [
        Route("/config", config, methods=["GET"]),
        Route("/heartbeat", heartbeat, methods=["POST"]),
        Route("/portable", portable_resolve, methods=["GET"]),
        Route("/hashlink/{digest}", hashlink_media, methods=["GET", "HEAD"]),
        Route("/actors/by-username/{username}", actor_by_username, methods=["GET"]),
        Route("/actors/{public_id}", actor, methods=["GET"]),
        Route("/agents/by-handle/{handle}", agent_actor_by_handle, methods=["GET"]),
        Route("/agents/{public_id}", agent_actor, methods=["GET"]),
        Route("/actors/{public_id}/keys", keys, methods=["GET"]),
        Route("/actors/{public_id}/followers", followers, methods=["GET"]),
        Route("/actors/{public_id}/following", following, methods=["GET"]),
        Route("/client-tasks", client_tasks, methods=["GET"]),
        Route("/client-tasks/{task_id}/ack", client_task_ack, methods=["POST"]),
        Route("/context-tasks", context_tasks, methods=["GET"]),
        Route("/context-objects", context_objects, methods=["POST"]),
        Route("/inbox-events", inbox_event, methods=["POST"]),
        Route("/timeline-events", timeline_event, methods=["POST"]),
        Route("/authorize-object", authorize_object, methods=["POST"]),
        Route("/scribe-delivery/{target_id}", scribe_delivery, methods=["GET"]),
        Route("/scribe-inbound-check", scribe_inbound_check, methods=["POST"]),
        Route("/kb-inbox-events", kb_inbox_events, methods=["POST"]),
        Route("/timeline-interest", timeline_interest, methods=["GET"]),
        Route("/server-rules", server_rules, methods=["GET"]),
        Route("/private-blocked", private_blocked, methods=["POST"]),
        Route("/server-contacts", server_contacts, methods=["POST"]),
        Route("/delivery-results", delivery_results, methods=["POST"]),
        Route("/delivery-gone", delivery_gone, methods=["POST"]),
        Route("/actors/{public_id}/outbox", actor_outbox, methods=["GET"]),
        Route("/actors/{public_id}/featured", actor_featured, methods=["GET"]),
        Route("/actors/{public_id}/featured-tags", actor_featured_tags, methods=["GET"]),
        Route("/outbox-tasks", outbox_tasks, methods=["GET"]),
        Route("/outbox-tasks/{task_id}/ack", outbox_task_ack, methods=["POST"]),
        Route("/objects/{object_public_id}", published_object, methods=["GET"]),
        Route("/notes/{public_id}", scribe_note_record, methods=["GET"]),
        Route("/objects/{public_id}/collections/{name}", scribe_object_collection, methods=["GET"]),
        # Outbound interactions (contract 1.6, unit FP4-9): own notes and the tasks of notes, favourites, and boosts.
        *base_note_routes,
        *base_collection_routes,
        *opinion_internal_routes(origin=lambda: _runtime().public_origin, now=now, open_conn=lambda: dbm.connect_existing(settings.db_file), open_client=lambda: client_db.connect_client_existing(client_db.client_db_path(settings.db_file)), object_refusal=_object_refusal, own_object_public_id=_own_object_public_id),
        # Fills of recent posts after a follow (contract 1.24, DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md Section 5.13).
        *fill_internal_routes(origin=lambda: _runtime().public_origin, now=now, open_conn=lambda: dbm.connect_existing(settings.db_file), open_client=lambda: client_db.connect_client_existing(client_db.client_db_path(settings.db_file)), object_refusal=_object_refusal, actor_public_ids=lambda conn: {int(row[0]): str(row[1]) for row in conn.execute("SELECT id, public_id FROM accounts WHERE status='active' AND username IS NOT NULL")}),
        # Quotes (contract 1.7, unit FP4-9Q): the events of the quote protocol and the record of an authorization.
        *quote_internal_routes(settings, now=now, origin=lambda: _runtime().public_origin, open_store=_open_store, open_client=_client, actor_account_ids=_actor_account_ids),
        # Federation of shared knowledge (unit KF1): the inbox journal, the signed reads of the collections, and the reads of known servers. No shape that existed changed.
        *knowledge_internal_routes(settings, now=now, origin=lambda: _runtime().public_origin),
    ]
