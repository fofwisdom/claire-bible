"""Sealed Pydantic v2 schemas for `/api/v1/*` (AR2, AR3, PRINCIPLES C4)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class SealedModel(BaseModel):
    """Base response model with strict typing and no unknown fields."""

    model_config = ConfigDict(extra="forbid", strict=True)


class InputModel(BaseModel):
    """Base JSON request model that forbids unknown fields."""

    model_config = ConfigDict(extra="forbid", strict=True)


WorldviewLiteral = Literal["real", "fictional"]
WorldviewSourceLiteral = Literal["extracted", "llm_judged", "human_curated"]


class StatementCounts(SealedModel):
    """Number of the active statements of one document in its knowledge base, by the worldview of the document judgement (`unjudged`: no judgement)."""

    real: int
    fictional: int
    unjudged: int


class ErrorDetail(SealedModel):
    """Structured error object inside the v1 error envelope."""

    code: str
    message: str
    request_id: str
    details: dict[str, Any] | list[Any] | None = None


class ErrorEnvelope(SealedModel):
    """Unified v1 error response envelope (AR4)."""

    error: ErrorDetail


class HealthResponse(SealedModel):
    """Response for `GET /api/v1/health`."""

    ok: bool
    api_version: str = "v1"
    database: Literal["ok", "unavailable"]


class ServerModeInfo(SealedModel):
    """Server operating mode descriptor."""

    mode: Literal["single", "network"]


class MeResponse(SealedModel):
    """Response for `GET /api/v1/me`."""

    scope: Literal["owner", "write", "readonly", "anonymous"]
    server: ServerModeInfo
    relation: Literal["owner", "delegate", "visitor"]
    is_admin: bool


class KnowledgeBaseStats(SealedModel):
    """Document, entity, and relation counts for a knowledge base."""

    documents: int
    entities: int
    relations: int


class SeedEntity(SealedModel):
    """Canonical structured seed entity stored on a shared knowledge base."""

    type: str
    name: str
    norm_name: str
    aliases: list[str] = Field(default_factory=list)


class SeedEntityInput(InputModel):
    """Structured seed entity reference (`type` and `name`) for write requests."""

    type: str = Field(min_length=1, max_length=200)
    name: str = Field(min_length=1, max_length=200)
    norm_name: str | None = None
    aliases: list[str] | None = None


class KnowledgeBaseSummary(SealedModel):
    """Public or settings-enriched representation of a knowledge base."""

    number: str | None
    label: str
    description: str
    is_personal: bool
    is_shared: bool
    is_public: bool
    knowledge_type: Literal["real", "fictional"] | None = None
    effective_knowledge_type: WorldviewLiteral | None = Field(default=None, description="Knowledge type of a shared knowledge base after an administrator override. Null or absent for a personal knowledge base, which has no knowledge type.")
    join_policy: str
    state: str
    presentation_enabled: bool
    seed_entities: list[SeedEntity] = Field(default_factory=list)
    url: str | None = None
    role: str | None = None
    membership_state: str | None = None
    stats: KnowledgeBaseStats
    created_at: float
    updated_at: float
    archived_at: float | None = None
    embed_provider: str = ""
    embed_model: str = ""
    ga_measurement_id: str | None = None
    reembed_required: bool | None = None
    active_moderators: int | None = None
    scribe_federation_state: Literal["disabled", "active", "terminated"] = "disabled"
    scribe_note_visibility: Literal["public", "unlisted", "followers", "kb"] | None = None
    scribe_federation_scope: Literal["local_only", "external_allowed"] = "local_only"
    scribe_terminated_at: float | None = None


class KnowledgeBaseListResponse(SealedModel):
    """Paginated response for `GET /api/v1/kbs`."""

    items: list[KnowledgeBaseSummary]
    next_cursor: str | None
    total: int
    personal_kb: KnowledgeBaseSummary | None = None


class CreateKnowledgeBaseRequest(InputModel):
    """Request body for `POST /api/v1/kbs`."""

    label: str = Field(min_length=1, max_length=200)
    knowledge_type: Literal["real", "fictional"]
    description: str = ""
    is_public: bool = True
    ga_measurement_id: str = ""
    presentation_enabled: bool = False
    seed_entities: list[SeedEntityInput] | None = None
    contributor_accounts: list[str] | None = None
    copy_members_from_kbs: list[str] | None = None
    contributor_role: Literal["member", "collaborator"] = "member"
    scribe_federation: bool = False
    scribe_note_visibility: Literal["public", "unlisted", "followers", "kb"] | None = None
    scribe_federation_scope: Literal["local_only", "external_allowed"] = "local_only"


class UpdateKnowledgeBaseRequest(InputModel):
    """Request body for `PATCH /api/v1/kbs/{kb}`."""

    label: str | None = None
    description: str | None = None
    is_public: bool | None = None
    ga_measurement_id: str | None = None
    presentation_enabled: bool | None = None
    join_policy: str | None = None
    knowledge_type: Literal["real", "fictional"] | None = None
    state: str | None = None
    seed_entities: list[SeedEntityInput] | None = None
    reason: str | None = None
    worldview_override: bool = False
    scribe_federation: bool | None = None
    scribe_note_visibility: Literal["public", "unlisted", "followers", "kb"] | None = None
    scribe_federation_scope: Literal["local_only", "external_allowed"] | None = None


class KnowledgeBaseDetailResponse(SealedModel):
    """Response for `POST /api/v1/kbs`, `GET /api/v1/kbs/{kb}`, and `PATCH /api/v1/kbs/{kb}`."""

    knowledge_base: KnowledgeBaseSummary
    ingest_effort: dict[str, Any] | None = None
    extraction_modes: list[Literal["provider", "client"]] | None = None
    ingesting: bool | None = None
    active_jobs: list[dict[str, Any]] | None = None


class DeleteKnowledgeBasePlan(SealedModel):
    """Count summary of objects deleted with a shared knowledge base."""

    documents: int
    entities: int
    relations: int
    members: int
    contributions: int


class DeleteKnowledgeBaseResponse(SealedModel):
    """Response for `DELETE /api/v1/kbs/{kb}`."""

    applied: bool
    knowledge_base: KnowledgeBaseSummary
    would_delete: DeleteKnowledgeBasePlan


class ThemeSummary(SealedModel):
    """Theme entry in `GET /api/v1/themes`."""

    number: str
    url: str
    label: str
    description: str
    knowledge_type: Literal["real", "fictional"]
    state: str
    knowledge_bases: int
    remote_knowledge_bases: int


class ThemeListResponse(SealedModel):
    """Paginated response for `GET /api/v1/themes`."""

    items: list[ThemeSummary]
    next_cursor: str | None
    total: int


class DocumentMergeRef(SealedModel):
    """Referenced representative, compiled, or successor document in merge metadata."""

    id: str
    title: str
    url: str | None = None
    permalink: str | None = None


class DocumentMergeMemberItem(SealedModel):
    """Copy or ordered part entry attached to merge view metadata."""

    id: str
    title: str
    url: str | None = None
    permalink: str | None = None
    source_type: str | None = None
    fetched_at: float | None = None
    position: int | None = None


class DocumentMergeBanner(SealedModel):
    """Non-redirect banner target for a copy, part, or superseded compiled document."""

    kind: Literal["copy", "part", "superseded", "retired_split"]
    obo: Literal["replaced_by", "consider"] | None = None
    target: DocumentMergeRef | None = None


class DocumentMergeInfo(SealedModel):
    """Read-only document merge metadata exposed on document list and detail responses."""

    id: int
    kind: Literal["duplicate", "compilation"]
    role: Literal["representative", "copy", "compiled", "part", "retired"]
    member_count: int
    representative: DocumentMergeRef | None = None
    compiled_document: DocumentMergeRef | None = None
    copies: list[DocumentMergeMemberItem] = Field(default_factory=list)
    parts: list[DocumentMergeMemberItem] = Field(default_factory=list)
    banner: DocumentMergeBanner | None = None
    split_reason: str | None = None
    obo_relation: Literal["replaced_by", "consider"] | None = None
    successor_compiled_document: DocumentMergeRef | None = None


class DocumentListItem(SealedModel):
    """Summary entry for one document in `GET /api/v1/kbs/{kb}/documents`."""

    id: str
    title: str
    url: str | None = None
    source_type: str | None = None
    fetched_at: float | None = None
    seen: bool
    watch: bool
    pinned: bool
    hidden: bool
    summary: str
    has_presentation: bool
    has_detail: bool
    detail_format: str
    lang: str | None = None
    summary_language: str | None = None
    content_language: str | None = None
    statement_counts: StatementCounts
    member_count: int = 1
    merge: DocumentMergeInfo | None = None


class DocumentListResponse(SealedModel):
    """Paginated response for `GET /api/v1/kbs/{kb}/documents`."""

    items: list[DocumentListItem]
    next_cursor: str | None
    total: int


class DocumentEntityItem(SealedModel):
    """Canonical entity entry attached to a document detail response."""

    id: str
    name: str
    type: str
    observations: list[str]
    aliases: list[str]
    worldview: WorldviewLiteral | None = Field(description="Effective worldview of the entity in its knowledge base. Null when it is not judged in a personal knowledge base.")
    worldview_source: WorldviewSourceLiteral | None = Field(default=None, description="Provenance of the entity's worldview judgement (`extracted`, `llm_judged`, or `human_curated`).")
    mixed: bool = Field(description="True when the entity is real and has one or more active fictional propositions.")


class DocumentDetailResponse(SealedModel):
    """Response for `GET /api/v1/kbs/{kb}/documents/{doc_id}`."""

    id: str
    kb_number: str | None
    title: str
    url: str | None = None
    permalink: str | None = None
    source_type: str | None = None
    summary: str
    detail: str
    detail_format: str
    detail_html: str
    lang: str | None = None
    summary_language: str | None = None
    content_language: str | None = None
    hidden: bool
    pinned: bool
    seen: bool
    watch: bool
    author: str | None = None
    published_at: str | None = None
    fetched_at: float | None = None
    extra_sources: list[dict[str, Any]] = Field(default_factory=list)
    entities: list[DocumentEntityItem] = Field(default_factory=list)
    has_presentation: bool
    presentation_status: str | None = None
    has_raw_file: bool
    raw_file_name: str | None = None
    extraction_provider: str | None = None
    extraction_model: str | None = None
    extraction_client: str | None = None
    raw_truncated: bool = False
    can_edit_worldview: bool = False
    meta: dict[str, Any] = Field(default_factory=dict)
    statement_counts: StatementCounts
    member_count: int = 1
    merge: DocumentMergeInfo | None = None


class UpdateDocumentRequest(InputModel):
    """Request body for `PATCH /api/v1/kbs/{kb}/documents/{doc_id}`."""

    title: str | None = None
    pinned: bool | None = None
    hidden: bool | None = None
    seen: bool | None = None
    lang: str | None = None


class UpdateDocumentResponse(SealedModel):
    """Response for `PATCH /api/v1/kbs/{kb}/documents/{doc_id}`."""

    id: str
    kb_number: str | None
    title: str | None = None
    pinned: bool
    hidden: bool
    seen: bool
    lang: str | None = None


class DeleteDocumentResponse(SealedModel):
    """Response for `DELETE /api/v1/kbs/{kb}/documents/{doc_id}`."""

    id: str
    kb_number: str | None
    deleted: bool
    dry_run: bool
    tombstone: bool
    report: dict[str, Any]


RenditionTemplateId = Literal["concise", "academic"]


class RenditionRunItem(SealedModel):
    """The result of one additional rendition: ``made``, ``existing`` (the document had it), ``queued`` (the agent plugin writes it with the extraction), or ``failed``."""

    template: RenditionTemplateId
    state: Literal["made", "existing", "queued", "failed"]
    error: str = ""


class IngestRequest(InputModel):
    """Request body for `POST /api/v1/kbs/personal/ingest` and `/stream`."""

    payload: str = Field(min_length=1)
    extraction_mode: Literal["provider", "client"]
    renditions: list[RenditionTemplateId] = Field(max_length=2, description="The additional renditions (정리본) besides the primary rendition 기본, which each ingest makes: `concise` (간결), `academic` (학술). Required; an empty list selects none.")
    full_content: bool = True
    effort: str | None = None
    expand_max: int | None = None
    format: str | None = None
    target_kb_number: str | None = None


class IngestResponse(SealedModel):
    """Response for `POST /api/v1/kbs/personal/ingest`."""

    document_id: str | None = None
    title: str | None = None
    source_type: str = ""
    duplicate: bool = False
    updated: bool = False
    partial: bool = False
    summary: str = ""
    entities_created: int = 0
    entities_linked: int = 0
    relations_added: int = 0
    relations_rejected: int = 0
    cross_relations_added: int = 0
    cross_linked_relations: list[str] = Field(default_factory=list)
    proposals: int = 0
    error: str | None = None
    inbox_id: int | None = None
    new_entity_names: list[str] = Field(default_factory=list)
    linked_entity_names: list[str] = Field(default_factory=list)
    candidates: list[str] = Field(default_factory=list)
    focus: str | None = None
    full_content: bool = True
    effort: str | None = None
    has_transcript: bool | None = None
    is_stt: bool = False
    stt_error: str | None = None
    pdf_parser_requested: str | None = None
    pdf_parser_used: str | None = None
    pdf_parser_fallback: bool = False
    pdf_parser_fallback_reason: str | None = None
    pdf_encoding_flaw_detected: bool = False
    pdf_encoding_flaws: list[str] = Field(default_factory=list)
    pdf_is_scanned: bool = False
    presentation_pdfs: int = 0
    presentation_pdf_chars: int = 0
    presentation_pdf_parsers: list[str] = Field(default_factory=list)
    has_decision_stream: bool = False
    composite_ingest: bool = False
    detail_rendered: bool = True
    detail_error: str | None = None
    summary_rendered: bool = True
    summary_error: str | None = None
    vlm_transcribed: bool = False
    vlm_images_count: int = 0
    vlm_model: str | None = None
    vlm_language: str | None = None
    stt_language: str | None = None
    caption_language: str | None = None
    model_lineage: dict[str, Any] = Field(default_factory=dict)
    staged: bool = False
    extraction_status: str = "extracted"
    content_hash: str | None = None
    raw_chars: int = 0
    message: str | None = None
    kb_number: str | None = None
    cancelled: bool = False
    renditions: list[RenditionRunItem] = Field(default_factory=list)
    contribution_number: str | None = None
    contribution_state: str | None = None
    contribution_kb_number: str | None = None
    contribution_error: str | None = None
    contribution_kept_statements: int | None = None
    contribution_dropped_statements: int | None = None


class AddRenditionRequest(InputModel):
    """Request body for `POST /api/v1/kbs/{kb}/documents/{doc_id}/renditions`."""

    template: RenditionTemplateId


class AddRenditionResponse(SealedModel):
    """Response for `POST /api/v1/kbs/{kb}/documents/{doc_id}/renditions`."""

    document_id: str
    rendition: RenditionRunItem


class DocumentRenditionItem(SealedModel):
    """One stored rendition entry in `GET /api/v1/kbs/{kb}/documents/{doc_id}/renditions`."""

    template: str
    template_version: str
    primary: bool
    detail: str
    detail_html: str
    language: str | None = None
    model_lineage: dict[str, Any] = Field(default_factory=dict)
    created_at: float
    updated_at: float


class DocumentRenditionsResponse(SealedModel):
    """Response for `GET /api/v1/kbs/{kb}/documents/{doc_id}/renditions`."""

    document_id: str
    kb_number: str | None
    renditions: list[DocumentRenditionItem] = Field(default_factory=list)


class DeleteRenditionResponse(SealedModel):
    """Response for `DELETE /api/v1/kbs/{kb}/documents/{doc_id}/renditions/{template}`."""

    document_id: str
    kb_number: str | None
    template: str
    deleted: bool


class SearchRequest(InputModel):
    """Request body for `POST /api/v1/kbs/{kb}/search`."""

    query: str = Field(min_length=1, max_length=500)
    limit: int = Field(default=8, ge=1, le=50)
    mode: Literal["hybrid", "semantic", "fts"] | None = None
    summarize: bool = True
    as_of: str | None = None
    include_inferred: bool = True


class SearchHitItem(SealedModel):
    """Single entity match returned by `POST /api/v1/kbs/{kb}/search`."""

    id: str
    type: str
    name: str
    via: list[str]
    score: float
    worldview: WorldviewLiteral | None = Field(description="Effective worldview of the entity in its knowledge base. Null when it is not judged in a personal knowledge base.")
    mixed: bool = Field(description="True when the entity is real and has one or more active fictional propositions.")


class SearchResponse(SealedModel):
    """Response for `POST /api/v1/kbs/{kb}/search`."""

    query: str
    mode: Literal["hybrid", "fts"]
    answer: str | None = None
    kb_number: str | None
    hits: list[SearchHitItem]


class GraphEntityItem(SealedModel):
    """Canonical entity vertex in `GET /api/v1/kbs/{kb}/graph`."""

    id: str
    name: str
    type: str
    sources: list[str]
    observation_preview: str
    created_at: float | None = None
    degree: int
    worldview: WorldviewLiteral | None = Field(description="Effective worldview of the entity in its knowledge base. Null when it is not judged in a personal knowledge base.")
    worldview_source: WorldviewSourceLiteral | None = Field(default=None, description="Provenance of the entity's worldview judgement (`extracted`, `llm_judged`, or `human_curated`).")
    mixed: bool = Field(description="True when the entity is real and has one or more active fictional propositions.")


class GraphRelationItem(SealedModel):
    """Canonical directed relation in `GET /api/v1/kbs/{kb}/graph`."""

    id: str
    proposition_id: str | None = None
    source_id: str
    target_id: str
    type: str
    provisional: bool
    origin: str | None = None
    rule_id: str | None = None
    inferred: bool = False
    valid_from: str | None = None
    valid_to: str | None = None
    contradiction_group_id: str | None = None
    sources: list[str] = Field(default_factory=list)
    worldview: WorldviewLiteral | None = Field(description="Effective worldview of the relation in its knowledge base. Null when it is not judged in a personal knowledge base.")
    worldview_source: WorldviewSourceLiteral | None = Field(default=None, description="Provenance of the relation's worldview judgement (`extracted`, `llm_judged`, or `human_curated`).")
    worldview_disputed: bool = False


class GraphStats(SealedModel):
    """Summary counts for a knowledge graph."""

    entities: int
    relations: int
    max_degree: int


BridgeKindLiteral = Literal["about_work", "discusses_fictional", "based_on_real", "same_subject_cross_layer", "canon_variant_of"]


class GraphRemoteEntity(SealedModel):
    """Portal entity vertex on a remote reference layer plane in `GET /api/v1/kbs/{kb}/graph?layers=1`."""

    id: str
    name: str
    type: str
    layer_z: int
    is_anchor: bool
    anchor_entity_id: str
    observation_preview: str = ""
    worldview: WorldviewLiteral | None = Field(description="Effective worldview of the entity in its knowledge base. Null when it is not judged in a personal knowledge base.")


class GraphRemoteRelation(SealedModel):
    """Intra-layer relation between portal entities on one remote layer plane."""

    id: str
    source_id: str
    target_id: str
    type: str


class GraphRemoteLayer(SealedModel):
    """Elevated remote reference layer plane returned when `layers=1`."""

    layer_key: str | None = None
    target_kind: Literal["theme", "kb"] = "theme"
    theme_number: str | None = None
    theme_label: str = ""
    target_kb_number: str | None = None
    target_kb_label: str = ""
    knowledge_type: WorldviewLiteral | None = Field(description="Knowledge type of the target theme or shared knowledge base. Null for a personal target knowledge base, which has no knowledge type.")
    worldview: WorldviewLiteral | None = Field(description="Same value as `knowledge_type`.")
    z: int
    canonical_kb_number: str | None = None
    canonical_kb_label: str = ""
    resolved_kb_number: str | None = None
    resolved_kb_label: str = ""
    nodes: list[GraphRemoteEntity] = Field(default_factory=list)
    edges: list[GraphRemoteRelation] = Field(default_factory=list)


BridgeOriginLiteral = Literal["ingest_grounded", "manual", "suggestion_accepted", "theme_inherited", "global_real_auto"]


class GraphBridgeItem(SealedModel):
    """Cross-layer bridge pointer returned when `layers=1`."""

    id: str
    layer_key: str | None = None
    source_entity_id: str
    source_document_id: str | None = None
    source_worldview: WorldviewLiteral | None = Field(description="Effective worldview of the source entity. Null when it is not judged in a personal knowledge base.")
    target_kind: Literal["theme", "kb"] = "theme"
    target_theme_number: str | None = None
    target_theme_label: str = ""
    target_kb_number: str | None = None
    target_kb_label: str = ""
    target_worldview: WorldviewLiteral | None = Field(description="Knowledge type of the target theme or shared knowledge base, else the worldview of the target entity in a personal knowledge base. Null when it is not judged.")
    resolved_target_kb_number: str | None = None
    resolved_target_entity_id: str | None = None
    target_name: str
    target_norm_name: str
    target_entity_type: str
    target_summary: str = ""
    bridge_kind: BridgeKindLiteral
    origin: BridgeOriginLiteral
    status: Literal["active", "stale", "rejected"]
    confidence: float
    rationale: str = ""
    layer_z: int
    created_at: float
    updated_at: float


class GraphResponse(SealedModel):
    """Response for `GET /api/v1/kbs/{kb}/graph`."""

    kb_number: str | None
    entities: list[GraphEntityItem]
    relations: list[GraphRelationItem]
    stats: GraphStats
    can_edit_worldview: bool = False
    layers: list[GraphRemoteLayer] | None = None
    bridges: list[GraphBridgeItem] | None = None


class ThoughtUnitSummary(SealedModel):
    """Precomputed Thought Unit community hull and anchor descriptor."""

    id: int
    anchor_entity_id: str
    size: int
    cx: float
    cy: float
    rx: float
    ry: float
    modularity_share: float


class EntityIntelligenceItem(SealedModel):
    """Precomputed topological centrality, unit membership, and frozen atlas coordinates for one entity."""

    unit_id: int
    importance: float
    pagerank_rank: float
    betweenness_rank: float
    participation: float
    x: float
    y: float
    orbit: Literal["unit", "pair", "isolated"]


class GraphIntelligenceStats(SealedModel):
    """Summary metrics for a precomputed graph intelligence payload."""

    units: int
    modularity: float
    build_ms: float
    cached: bool


class GraphIntelligenceResponse(SealedModel):
    """Response for `GET /api/v1/kbs/{kb}/graph/intelligence` and `GET /api/v1/themes/{theme_number}/graph/intelligence`."""

    status: Literal["ready", "building"]
    retry_after_ms: int | None = None
    algo_version: str
    content_token: str
    brandes_mode: Literal["exact", "stratified_k256", "stratified_k128"]
    units: list[ThoughtUnitSummary]
    entity_metrics: dict[str, EntityIntelligenceItem]
    stats: GraphIntelligenceStats


class EntitySimilarityResponse(SealedModel):
    """Read-only stored-embedding cosine similarity payload for `GET /api/v1/kbs/{kb}/entities/{entity_id}/similarity`."""

    kb_number: str | None
    entity_id: str
    available: bool
    reason: Literal["no_embeddings", "space_eos_retired", "insufficient_neighbors", "hash_fallback_vectors"] | None = None
    space_id: str | None = None
    dim: int | None = None
    neighbor_ids: list[str]
    target_sims_milli: list[int]
    pair_sims_milli: list[int]
    truncated: bool = False


class EntityPickerItem(SealedModel):
    """Lightweight entity summary for `GET /api/v1/kbs/{kb}/entities`."""

    id: str
    name: str
    type: str
    degree: int
    worldview: WorldviewLiteral | None = Field(default=None, description="Effective worldview of the entity in its knowledge base. Null when it is not judged in a personal knowledge base.")
    mixed: bool = Field(default=False, description="True when the entity is real and has one or more active fictional propositions.")


class EntitySummaryListResponse(SealedModel):
    """Paginated response for `GET /api/v1/kbs/{kb}/entities`."""

    items: list[EntityPickerItem]
    next_cursor: str | None
    total: int


class PropositionEvidenceItem(SealedModel):
    """Source span evidence attached to a proposition."""

    document_id: str | None = None
    quote: str | None = None
    span_start: int | None = None
    span_end: int | None = None


class PropositionItem(SealedModel):
    """Canonical assertion or inferred proposition for an entity."""

    id: str
    predicate: str
    object_entity_id: str | None = None
    literal_text: str | None = None
    origin: str
    rule_id: str | None = None
    confidence: float
    valid_from: str | None = None
    valid_to: str | None = None
    evidence: list[PropositionEvidenceItem] = Field(default_factory=list)
    contradiction_group_id: str | None = None
    worldview: WorldviewLiteral | None = Field(default=None, description="Effective worldview of the proposition in its knowledge base. Absent when it is not judged in a personal knowledge base.")
    worldview_source: WorldviewSourceLiteral | None = Field(default=None, description="Provenance of the proposition's worldview judgement (`extracted`, `llm_judged`, or `human_curated`).")
    worldview_disputed: bool = False


class ContradictionWitnessEntity(SealedModel):
    """Ordered entity node inside a contradiction witness path."""

    id: str
    name: str
    type: str = ""


class ContradictionWitnessPattern(SealedModel):
    """Aggregated type-rule pattern for a disjoint_domain_range schema mismatch."""

    predicate: str
    source_type: str
    target_type: str
    reason_code: str
    suggested_relation: str | None = None


class ContradictionWitness(SealedModel):
    """Structured witness metadata for a contradiction or schema mismatch group."""

    nodes: list[ContradictionWitnessEntity] = Field(default_factory=list)
    edges: list[str] = Field(default_factory=list)
    pattern: ContradictionWitnessPattern | None = None


class ContradictionAssertionItem(SealedModel):
    """Hydrated assertion row inside a contradiction or schema mismatch group."""

    prop_id: str
    from_id: str
    from_label: str
    from_type: str = ""
    predicate: str
    to_id: str
    to_label: str
    to_type: str = ""
    origin: str = "asserted"
    rule_id: str | None = None
    valid_from: str | None = None
    valid_to: str | None = None
    role: str = ""
    step_order: int = 0
    doc_ids: list[str] = Field(default_factory=list)
    doc_id: str | None = None
    doc_title: str = ""
    quote: str = ""


class ContradictionGroupItem(SealedModel):
    """Schema v96 contradiction or schema mismatch group with witness and evidence."""

    group_id: str
    kb_id: int
    category: Literal["conflict", "schema_mismatch"]
    kind: str
    severity: str
    title: str
    reason: str
    resolution_hint: str
    proposition_count: int
    updated_at: float
    witness: ContradictionWitness = Field(default_factory=ContradictionWitness)
    witness_nodes: list[str] = Field(default_factory=list)
    witness_edges: list[str] = Field(default_factory=list)
    assertions: list[ContradictionAssertionItem] = Field(default_factory=list)


class ContradictionSummary(SealedModel):
    """Aggregate counts separating logical conflicts from schema mismatches."""

    conflicts_count: int = 0
    schema_mismatches_count: int = 0
    schema_mismatch_rows_count: int = 0
    total: int = 0


class ContradictionListResponse(SealedModel):
    """Response for `GET /api/v1/kbs/{kb}/contradictions`."""

    kb_number: str | None
    category: Literal["conflict", "schema_mismatch"] | None = None
    conflicts_count: int = 0
    schema_mismatches_count: int = 0
    schema_mismatch_rows_count: int = 0
    total: int = 0
    limit: int = 100
    offset: int = 0
    groups: list[ContradictionGroupItem] = Field(default_factory=list)


class ConsolidatedObservationVariant(SealedModel):
    """Raw observation variant merged into a consolidated observation cluster."""

    text: str
    proposition_id: str | None = None
    doc_ids: list[str] = Field(default_factory=list)
    worldview: WorldviewLiteral | None = None


class ConsolidatedObservationItem(SealedModel):
    """Deduplicated/clustered observation entry with mention and document counts."""

    canonical_text: str
    mention_count: int
    doc_count: int
    doc_ids: list[str] = Field(default_factory=list)
    worldview: WorldviewLiteral | None = None
    worldview_disputed: bool = False
    proposition_ids: list[str] = Field(default_factory=list)
    variants: list[ConsolidatedObservationVariant] = Field(default_factory=list)


class ConsolidatedRelationQuote(SealedModel):
    """Source document quote supporting a consolidated relation row."""

    document_id: str | None = None
    doc_title: str = ""
    quote: str = ""


class ConsolidatedRelationItem(SealedModel):
    """Adjacent relation grouped by (direction, relation, target_id) with aggregated evidence."""

    id: str
    name: str
    type: str
    relation: str
    direction: Literal["in", "out"]
    evidence_count: int
    doc_count: int
    doc_ids: list[str] = Field(default_factory=list)
    origins: list[str] = Field(default_factory=list)
    inferred: bool = False
    provisional: bool = False
    valid_from: str | None = None
    valid_to: str | None = None
    proposition_ids: list[str] = Field(default_factory=list)
    quotes: list[ConsolidatedRelationQuote] = Field(default_factory=list)
    contradiction_group_id: str | None = None
    contradiction_kind: str | None = None
    contradiction_category: Literal["conflict", "schema_mismatch"] | None = None
    relation_worldview: WorldviewLiteral | None = None
    worldview_disputed: bool = False


class EntityRelationSummary(SealedModel):
    """Adjacent entity and relation descriptor for `GET /api/v1/kbs/{kb}/entities/{entity_id}`."""

    id: str
    proposition_id: str | None = None
    name: str
    type: str
    relation: str
    direction: Literal["in", "out"]
    provisional: bool
    inferred: bool = False
    valid_from: str | None = None
    valid_to: str | None = None
    contradiction_group_id: str | None = None
    contradiction_kind: str | None = None
    contradiction_category: Literal["conflict", "schema_mismatch"] | None = None
    relation_worldview: WorldviewLiteral | None = Field(default=None, description="Effective worldview of the relation in its knowledge base. Absent when it is not judged in a personal knowledge base.")
    worldview_source: WorldviewSourceLiteral | None = Field(default=None, description="Provenance of the relation's worldview judgement (`extracted`, `llm_judged`, or `human_curated`).")
    worldview_disputed: bool = False


class EntitySourceDocument(SealedModel):
    """Source document entry attached to an entity detail response."""

    id: str
    title: str
    url: str | None = None
    summary: str
    fetched_at: float | None = None
    has_detail: bool | None = None
    source_type: str | None = None
    has_raw_file: bool | None = None
    detail: str | None = None
    detail_format: str | None = None
    detail_html: str | None = None
    lang: str | None = None
    summary_language: str | None = None
    content_language: str | None = None


class EntityBridgeItem(SealedModel):
    """Read-only cross-layer bridge metadata attached to `GET /api/v1/kbs/{kb}/entities/{entity_id}?include_bridges=true`."""

    id: str
    bridge_kind: BridgeKindLiteral
    origin: BridgeOriginLiteral
    status: Literal["active", "stale", "rejected"]
    confidence: float
    rationale: str = ""
    source_worldview: WorldviewLiteral | None = Field(default=None, description="Effective worldview of the source entity. Absent when it is not judged in a personal knowledge base.")
    target_kind: Literal["theme", "kb"] = "theme"
    target_theme_number: str | None = None
    target_theme_label: str = ""
    target_kb_number: str | None = None
    target_kb_label: str = ""
    target_worldview: WorldviewLiteral | None = Field(default=None, description="Knowledge type of the target theme or shared knowledge base, else the worldview of the target entity in a personal knowledge base. Absent when it is not judged.")
    canonical_kb_number: str | None = None
    canonical_kb_label: str = ""
    target_entity_id: str | None = None
    target_name: str
    target_norm_name: str
    target_entity_type: str
    target_summary: str = ""


class EntityDetailResponse(SealedModel):
    """Response for `GET /api/v1/kbs/{kb}/entities/{entity_id}`."""

    id: str
    kb_number: str | None
    name: str
    type: str
    aliases: list[str]
    observations: list[str]
    observation_worldviews: list[WorldviewLiteral | None] = Field(description="Effective worldview of each item of `observations`, in the same order. Null for an observation that is not judged in a personal knowledge base.")
    observation_proposition_ids: list[str | None] = Field(default_factory=list, description="Active proposition ID for each item of `observations`, in the same order.")
    observation_worldview_sources: list[WorldviewSourceLiteral | None] = Field(default_factory=list, description="Provenance of the worldview judgement for each item of `observations`, in the same order.")
    observation_worldview_disputed: list[bool] = Field(default_factory=list, description="Whether each item of `observations` has conflicting worldview evidence across documents.")
    provisional: bool
    worldview: WorldviewLiteral | None = Field(default=None, description="Effective worldview of the entity in its knowledge base. Absent when it is not judged in a personal knowledge base.")
    worldview_source: WorldviewSourceLiteral | None = Field(default=None, description="Provenance of the entity's worldview judgement (`extracted`, `llm_judged`, or `human_curated`).")
    mixed: bool = Field(description="True when the entity is real and has one or more active fictional propositions.")
    can_edit_worldview: bool = False
    wikidata_qid: str | None = Field(default=None, description="Canonical Wikidata QID (e.g. `Q937`) when this real entity has a Wikidata identifier in `same_as`.")
    permalink: str | None = None
    link_access: bool | None = None
    relations: list[EntityRelationSummary]
    consolidated_observations: list[ConsolidatedObservationItem] = Field(default_factory=list)
    consolidated_relations: list[ConsolidatedRelationItem] = Field(default_factory=list)
    contradiction_summary: ContradictionSummary = Field(default_factory=ContradictionSummary)
    contradictions: list[ContradictionGroupItem] = Field(default_factory=list)
    propositions: list[PropositionItem] = Field(default_factory=list)
    documents: list[EntitySourceDocument]
    bridges: list[EntityBridgeItem] | None = None


class NeighborViaItem(SealedModel):
    """Relation hop connecting a neighbor to a seed entity."""

    from_id: str
    relation: str
    direction: Literal["in", "out"]
    worldview: WorldviewLiteral | None = Field(description="Effective worldview of the relation in its knowledge base. Null when it is not judged in a personal knowledge base.")


class NeighborEntityItem(SealedModel):
    """1-hop neighbor entry in `GET /api/v1/kbs/{kb}/entities/{entity_id}/neighbors`."""

    id: str
    name: str
    type: str
    degree: int
    via: list[NeighborViaItem]
    worldview: WorldviewLiteral | None = Field(description="Effective worldview of the entity in its knowledge base. Null when it is not judged in a personal knowledge base.")
    mixed: bool = Field(description="True when the entity is real and has one or more active fictional propositions.")


class EntityNeighborsResponse(SealedModel):
    """Response for `GET /api/v1/kbs/{kb}/entities/{entity_id}/neighbors`."""

    entity_id: str
    kb_number: str | None
    items: list[NeighborEntityItem]
    truncated: bool
    omitted: int


class GraphPathEntityItem(SealedModel):
    """Entity step along a graph path."""

    id: str
    name: str
    type: str
    worldview: WorldviewLiteral | None = Field(default=None, description="Effective worldview of the entity in its knowledge base. Absent when it is not judged in a personal knowledge base.")
    mixed: bool = Field(description="True when the entity is real and has one or more active fictional propositions.")


class GraphPathRelationItem(SealedModel):
    """Relation step along a graph path."""

    type: str
    direction: Literal["in", "out"]
    inferred: bool = False
    rule_id: str | None = None
    valid_from: str | None = None
    valid_to: str | None = None
    worldview: WorldviewLiteral | None = Field(default=None, description="Effective worldview of the relation in its knowledge base. Absent when it is not judged in a personal knowledge base.")


class GraphPathResponse(SealedModel):
    """Response for `GET /api/v1/kbs/{kb}/graph/path`."""

    kb_number: str | None
    found: bool
    path: list[GraphPathEntityItem] = Field(default_factory=list)
    relations: list[GraphPathRelationItem] = Field(default_factory=list)
    reason: str | None = None
    hops_tried: int | None = None


class AccountRefSummary(SealedModel):
    """Public account reference without private internals."""

    account: str
    display_name: str


class ContributionRemoteInfo(SealedModel):
    """Remote origin metadata for a federated contribution."""

    document: str
    knowledge_base: str | None = None
    credit: str | None = None


class ContributionOriginRemovedInfo(SealedModel):
    """Origin removal notice attached to a contribution."""

    at: float
    reason: str | None = None
    waiting: bool


class ContributionRevisionSummary(SealedModel):
    """Revision history entry of a contribution."""

    document_id: str
    state: str
    created_at: float


class ContributionOfferSummary(SealedModel):
    """Federation offer details for a remote contribution."""

    actor: str | None = None
    server: str
    with_grant: bool
    grant_valid: bool


class ContributionReputationSummary(SealedModel):
    """Contributor reputation level and approval rate."""

    level: str
    approval_rate: float | None = None
    worldview_rejections: int | None = None


class WorldviewProjectionSummary(SealedModel):
    """Summary of real-KB worldview projection recorded during document contribution copy."""

    projected: bool = False
    kept_statements: int = 0
    dropped_statements: int = 0
    requires_text_review: bool = False


class ContributionSummary(SealedModel):
    """Canonical representation of one contribution to a shared KB."""

    number: str
    document_id: str | None = None
    title: str | None = None
    origin: str
    state: str
    contributor: AccountRefSummary | None = None
    approved: bool
    approved_at: float | None = None
    updates_stopped: bool
    contributed_at: float
    revised_at: float | None = None
    remote: ContributionRemoteInfo | None = None
    origin_removed: ContributionOriginRemovedInfo | None = None
    reason: str | None = None
    revisions: list[ContributionRevisionSummary] | None = None
    offer: ContributionOfferSummary | None = None
    contributor_reputation: ContributionReputationSummary | None = None
    review_help: dict[str, Any] | None = None
    worldview_projection: WorldviewProjectionSummary | None = None
    case_number: str | None = None


class ContributionListResponse(SealedModel):
    """Paginated response for `GET /api/v1/kbs/{kb}/contributions`."""

    items: list[ContributionSummary]
    next_cursor: str | None
    total: int


class CreateContributionRequest(InputModel):
    """Request body for `POST /api/v1/kbs/{kb}/contributions`."""

    document_id: str = Field(min_length=1, max_length=128)
    case_id: str | None = Field(default=None, min_length=1, max_length=64)


class ReviewContributionRequest(InputModel):
    """Request body for `PATCH /api/v1/kbs/{kb}/contributions/{number}`."""

    action: Literal["approve", "reject", "hide", "unhide", "stop_updates", "restart_updates"]
    reason: str = ""


class RemoveContributionRequest(InputModel):
    """Request body for `POST /api/v1/kbs/{kb}/contributions/{number}/remove`."""

    reason: str = ""


class ContributionDetailResponse(SealedModel):
    """Response for contribution mutations."""

    contribution: ContributionSummary | None = None
    kept_statements: int | None = Field(default=None, description="`POST /api/v1/kbs/{kb}/contributions` only: the number of statements that the copy took into the knowledge base.")
    dropped_statements: int | None = Field(default=None, description="`POST /api/v1/kbs/{kb}/contributions` only: the number of fictional statements that the firewall left out of the copy to a `real` knowledge base.")


class WithdrawContributionResponse(SealedModel):
    """Response for `DELETE /api/v1/kbs/{kb}/contributions/{number}`."""

    withdrawn: bool
    contribution_blocked: bool


class RemoveContributionResponse(SealedModel):
    """Response for `POST /api/v1/kbs/{kb}/contributions/{number}/remove`."""

    removed: bool


class MemberSummary(SealedModel):
    """Shared KB membership entry."""

    number: str
    account: str
    display_name: str
    role: str
    state: str
    requested_at: float
    decided_at: float | None = None
    username: str | None = None


class MemberListResponse(SealedModel):
    """Paginated response for `GET /api/v1/kbs/{kb}/members`."""

    items: list[MemberSummary]
    next_cursor: str | None
    total: int


class JoinMemberResponse(SealedModel):
    """Response for `POST /api/v1/kbs/{kb}/members`."""

    created: bool
    membership: MemberSummary


class LeaveMemberResponse(SealedModel):
    """Response for `DELETE /api/v1/kbs/{kb}/members`."""

    left: bool


class UpdateMemberRequest(InputModel):
    """Request body for `PATCH /api/v1/kbs/{kb}/members/{account}`."""

    action: Literal["approve", "ban", "remove"] | None = None
    role: Literal["member", "collaborator"] | None = None
    reason: str = ""


class UpdateMemberResponse(SealedModel):
    """Response for `PATCH /api/v1/kbs/{kb}/members/{account}`."""

    member: MemberSummary | None = None


class ExtractionSpecResponse(SealedModel):
    """Response for `GET /api/v1/extraction/spec`."""

    schema_version: str
    prompt_version: str
    prompt_template: str
    template_version: str
    prompts: dict[str, Any]
    json_schema: dict[str, Any]
    ontology: dict[str, Any]
    framing_rules: dict[str, Any]
    summary_rules: dict[str, Any]
    asciidoc_rules: dict[str, Any]
    model_rules: dict[str, Any]
    embedding_policy: dict[str, Any]
    workflow: dict[str, Any]
    staging_limits: dict[str, Any]
    lease_policy: dict[str, Any]
    conflict_recovery: dict[str, Any]


class ExtractionStageRequest(InputModel):
    """JSON request body for `POST /api/v1/extraction/stage`."""

    url_or_text: str | None = None
    url: str | None = None
    text: str | None = None
    content_base64: str | None = None
    filename: str | None = None
    document_id: str | None = None
    title: str | None = None
    source_type: str | None = None
    full_content: bool = True
    force: bool = False
    refetch: bool = False


class ExtractionStageResponse(SealedModel):
    """Response for `POST /api/v1/extraction/stage`."""

    ok: bool = True
    document_id: str
    kb_number: str | None = None
    title: str | None = None
    source_type: str | None = None
    extraction_status: str
    content_hash: str | None = None
    raw_chars: int = 0
    full_content: bool = True
    staged: bool = True
    duplicate: bool = False
    restaged: bool = False
    message: str | None = None


class ExtractionSourceListItem(SealedModel):
    """Summary entry for a staged source document."""

    document_id: str
    title: str | None = None
    url: str | None = None
    source_type: str | None = None
    extraction_status: str
    content_hash: str | None = None
    raw_chars: int = 0
    fetched_at: float | None = None
    claimed_by_client_id: str | None = None
    lease_expires_at: float | None = None


class ExtractionSourceListResponse(SealedModel):
    """Paginated response for `GET /api/v1/extraction/sources`."""

    items: list[ExtractionSourceListItem]
    next_cursor: str | None
    total: int
    status: str | None = None


class ExtractionSourceDetailResponse(SealedModel):
    """Response for `GET /api/v1/extraction/sources/{document_id}`."""

    ok: bool = True
    document_id: str
    kb_number: str | None = None
    title: str | None = None
    url: str | None = None
    source_type: str | None = None
    extraction_status: str
    content_hash: str | None = None
    raw_chars: int = 0
    offset: int = 0
    returned_chars: int = 0
    has_more: bool = False
    next_offset: int | None = None
    line_offset: int | None = None
    line_limit: int | None = None
    total_lines: int | None = None
    returned_lines: int | None = None
    next_line_offset: int | None = None
    nonce: str
    framed_content: str
    lease_expires_at: float | None = None


class ExtractionClaimRequest(InputModel):
    """Request body for `POST /api/v1/extraction/sources/{document_id}/claim`."""

    client_id: str | None = None
    lease_seconds: float | int = 600.0
    force: bool = False


class ExtractionRenewRequest(InputModel):
    """Request body for `POST /api/v1/extraction/sources/{document_id}/renew`."""

    claim_token: str = Field(min_length=1)
    lease_seconds: float | int = 600.0


class ExtractionClaimResponse(SealedModel):
    """Response for claim and renew endpoints."""

    ok: bool = True
    document_id: str
    kb_number: str | None = None
    claim_token: str
    claimed_by_client_id: str | None = None
    lease_expires_at: float
    content_hash: str | None = None
    expected_content_hash: str | None = None
    extraction_status: str | None = None


class ExtractionReleaseRequest(InputModel):
    """Request body for `POST /api/v1/extraction/sources/{document_id}/release`."""

    claim_token: str | None = Field(default=None, min_length=1)


class ExtractionReleaseResponse(SealedModel):
    """Response for `POST /api/v1/extraction/sources/{document_id}/release`."""

    ok: bool = True
    document_id: str
    kb_number: str | None = None
    released: bool
    was_claimed: bool
    extraction_status: str
    previous_claimed_by_client_id: str | None = None


class ExtractionSubmitRequest(InputModel):
    """Request body for `POST /api/v1/extraction/sources/{document_id}/submit`."""

    claim_token: str = Field(min_length=1)
    expected_content_hash: str | None = None
    content_hash: str | None = None
    dry_run: bool = False
    payload: dict[str, Any]


class ExtractionSubmitWarning(SealedModel):
    """One warning of an extraction submit: the same object as an item of `warnings` of MCP `extract_submit` and of the legacy client extraction route."""

    field: str = Field(description="The path of the item in the payload, for example `entities[0].type` or `judgements.<request_id>`.")
    code: str = Field(description="The warning code, for example `unknown_entity_type`, `model_missing`, `entity_reference_not_used`, or `agent_unused`.")
    message: str


class ExtractionSubmitResponse(SealedModel):
    """Response for `POST /api/v1/extraction/sources/{document_id}/submit`."""

    ok: bool
    dry_run: bool = False
    committed: bool = False
    document_id: str
    kb_number: str | None = None
    extraction_status: str | None = None
    extraction_origin: str | None = None
    client_id: str | None = None
    oauth_client_id: str | None = None
    model: str | None = None
    schema_version: str | None = None
    expected_content_hash: str | None = None
    summary: str | None = None
    entities_count: int | None = None
    relations_count: int | None = None
    detail_chars: int | None = None
    entities_created: int | None = None
    entities_linked: int | None = None
    relations_added: int | None = None
    proposals_logged: int | None = None
    permalink_url: str | None = None
    relations_dropped: list[dict[str, Any]] | None = Field(default=None, description="Commit only: the relations that the commit did not store because they became a self-loop, a domain or range violation, or a cycle after the entity resolution of the commit (`field`, `code`, `message`).")
    judgement_requests: list[dict[str, Any]] | None = Field(default=None, description="Dry run only: the server judgements that the commit asks with this payload and the given `judgements` (`same_entity`, `relationship`, `watch`). Each item has `request_id`, `kind`, `status` (`open`, `answered`, `answered_by_entity_id`, `not_reached`: a same-entity request that needs no answer, because a SAME answer of an earlier candidate merged the entity), `worldview`, and `prompt` (the server prompt text of the API path), and the fields of its kind. Answer an item in the payload field `judgements`, keyed by `request_id`: an answer can change the later requests. Keep every earlier answer (a removed answer makes its request `open` again) and repeat the dry run until no request is `open`; there is no round limit. The server records each issued `request_id` for the claim; a new claim, a commit, or a restage deletes the issued ids.")
    judgements: dict[str, Any] | None = Field(default=None, description="Commit only: the use of the `judgements` of the payload, also in `meta.client_extraction.judgements` of the document: `answered` (ids that the commit asked and that had an answer), `unanswered` (ids that the commit asked with no answer; the safe default applied: no merge, no cross-link, no change of the watch fields, recorded as `agent_unanswered`; a request with the status `not_reached` is in neither list), `unused` (the ids of the payload answers that the commit did not ask; no effect; the dry run gives the warning `agent_unused` for each), and `watch` (`answered`, `agent_unanswered`, or null when the commit asked no watch question).")
    lease_expires_at: float | None = None
    warnings: list[ExtractionSubmitWarning] = Field(default_factory=list)
    errors: list[dict[str, Any]] = Field(default_factory=list)


class AdapterGuideResponse(SealedModel):
    """Response for `GET /api/v1/extraction/adapter-guide`."""

    schema_version: int
    publisher_prefix: str
    core_commit: str
    submission_policy: str
    auto_review_enabled: bool
    auto_activate_enabled: bool
    manifest_rules: dict[str, Any]
    sdk_allowed_exports: list[str]
    ast_allowed_imports: list[str]
    ast_forbidden_builtins: list[str]
    ast_forbidden_dunders: list[str]
    archive_limits: dict[str, Any]
    workflow_steps: list[str]
    example_files: dict[str, str]


class AdapterSubmissionCreateRequest(InputModel):
    """Request body for `POST /api/v1/extraction/adapter-submissions`."""

    failed_url: str = Field(min_length=1, max_length=2048)
    plugin_id: str = Field(min_length=1, max_length=128)
    archive_base64: str = Field(min_length=1)
    summary: str = Field(min_length=1, max_length=4000)
    model: str | None = Field(default=None, max_length=200)


class AdapterSubmissionItem(SealedModel):
    """Public view of one agent-submitted ingest adapter submission without internal account integers."""

    submission_id: str
    plugin_id: str
    revision: int | None = None
    digest: str | None = None
    failed_url: str
    failed_host: str
    submitter_model: str | None = None
    summary: str
    status: str
    static_findings: list[str] = Field(default_factory=list)
    review_status: str
    review_model: str | None = None
    review_verdict: str | None = None
    review_risk_level: str | None = None
    review_report: dict[str, Any] | None = None
    reviewed_at: float | None = None
    conformance_report: dict[str, Any] | None = None
    decision_via: str | None = None
    decision_reason: str | None = None
    decided_at: float | None = None
    created_at: float
    updated_at: float


class AdapterSubmissionResponse(AdapterSubmissionItem):
    """Response for `POST /api/v1/extraction/adapter-submissions`."""

    ok: bool = True


class AdapterSubmissionListResponse(SealedModel):
    """Paginated response for `GET /api/v1/extraction/adapter-submissions`."""

    items: list[AdapterSubmissionItem]
    next_cursor: str | None
    total: int


class AdapterSubmissionDetailResponse(SealedModel):
    """Response for `GET /api/v1/extraction/adapter-submissions/{submission_id}`."""

    ok: bool = True
    submission: AdapterSubmissionItem


class FederationFollowerCount(SealedModel):
    """Follower counter summary."""

    total: int


class FederationStatusResponse(SealedModel):
    """Response for `GET /api/v1/federation/status`."""

    handle: str | None = None
    actor_id: str | None = None
    is_actor: bool
    actor_state: Literal["active", "account_not_active", "no_username"]
    discoverable: bool
    followers: FederationFollowerCount
    pending_tasks: int


class FederationPublishRequest(InputModel):
    """Request body for `POST /api/v1/federation/publish`."""

    kb: str = "personal"
    document_id: str = Field(min_length=1, max_length=128)


class FederationObjectSummary(SealedModel):
    """Published ActivityPub object metadata."""

    id: str
    url: str
    published_at: float
    updated_at: float | None = None


class FederationTaskSummary(SealedModel):
    """Outbox delivery task descriptor."""

    id: int
    kind: str


class FederationPublishResponse(SealedModel):
    """Response for `POST /api/v1/federation/publish`."""

    object: FederationObjectSummary
    task: FederationTaskSummary
    created: bool


class FederationWithdrawRequest(InputModel):
    """Request body for `POST /api/v1/federation/withdraw`."""

    object_id: str = Field(min_length=1)


class FederationWithdrawResponse(SealedModel):
    """Response for `POST /api/v1/federation/withdraw`."""

    withdrawn: bool
    object_id: str
    task: FederationTaskSummary


class FeedSummary(SealedModel):
    """Feed subscription entry."""

    id: int
    url: str
    site_url: str | None = None
    title: str
    folder: str
    format: str | None = None
    websub_hub: str | None = None
    last_polled_at: float | None = None
    last_success_at: float | None = None
    next_poll_at: float | None = None
    last_status: str | None = None
    last_error: str | None = None
    failure_count: int = 0
    created_at: float
    items: int | None = None
    unread: int | None = None


class FeedListResponse(SealedModel):
    """Paginated response for `GET /api/v1/feeds`."""

    items: list[FeedSummary]
    next_cursor: str | None
    total: int
    folders: list[str]
    limit_per_account: int


class CreateFeedRequest(InputModel):
    """Request body for `POST /api/v1/feeds`."""

    url: str = Field(min_length=1)
    title: str = ""
    folder: str = ""


class FeedDetailResponse(SealedModel):
    """Response for `POST /api/v1/feeds`."""

    feed: FeedSummary
    created: bool


class DeleteFeedRequest(InputModel):
    """Request body for `DELETE /api/v1/feeds`."""

    feed_id: int = Field(gt=0)


class DeleteFeedResponse(SealedModel):
    """Response for `DELETE /api/v1/feeds`."""

    removed: bool
    feed_id: int
    items_removed: int


class FeedItemDocumentRef(SealedModel):
    """Document reference attached to a feed item."""

    kb_number: str | None = None
    document_id: str


class FeedItemSummary(SealedModel):
    """Feed reader item entry."""

    id: int
    feed_id: int
    feed_title: str | None = None
    feed_folder: str | None = None
    url: str | None = None
    title: str | None = None
    author: str | None = None
    summary: str | None = None
    language: str | None = None
    categories: list[str] = Field(default_factory=list)
    published_at: float | None = None
    modified_at: float | None = None
    fetched_at: float | None = None
    unread: bool
    starred: bool
    text: str
    content: str | None = None
    linked: FeedItemDocumentRef | None = None
    timeline_item_id: str | None = None


class FeedItemListResponse(SealedModel):
    """Paginated response for `GET /api/v1/feeds/items`."""

    items: list[FeedItemSummary]
    next_cursor: str | None


class UpdateFeedItemsRequest(InputModel):
    """Request body for `PATCH /api/v1/feeds/items`."""

    item_ids: list[int] | None = None
    feed_id: int | None = None
    unread: bool | None = None
    starred: bool | None = None


class UpdateFeedItemsResponse(SealedModel):
    """Response for `PATCH /api/v1/feeds/items`."""

    changed: int


class FeedItemIngestRequest(InputModel):
    """Request body for `POST /api/v1/feeds/items/{item_id}/ingest`."""

    extraction_mode: Literal["provider", "client"]


class FeedItemIngestResponse(SealedModel):
    """Response for `POST /api/v1/feeds/items/{item_id}/ingest`."""

    report: IngestResponse
    linked: FeedItemDocumentRef | None = None


class SupportBundleSummary(SealedModel):
    """Diagnostic support bundle metadata."""

    bundle_id: str
    scope: Literal["account", "server"]
    link: str | None = None
    days_covered: int | None = None
    target_kind: str | None = None
    target_link: str | None = None
    target_resolution_status: str | None = None
    size_bytes: int | None = None
    created_at: str | None = None
    expires_at: str | float | None = None


class SupportBundleListResponse(SealedModel):
    """Paginated response for `GET /api/v1/support/bundles`."""

    items: list[SupportBundleSummary]
    next_cursor: str | None
    total: int
    max_active: int
    max_days: int
    scopes: list[Literal["account", "server"]]


class CreateSupportBundleRequest(InputModel):
    """Request body for `POST /api/v1/support/bundles`."""

    scope: Literal["account", "server"]
    days: int = 1
    target: str | None = None


class SupportBundleDetailResponse(SealedModel):
    """Response for `POST /api/v1/support/bundles`."""

    bundle: SupportBundleSummary


class DeleteSupportBundleResponse(SealedModel):
    """Response for `DELETE /api/v1/support/bundles/{bundle_id}`."""

    bundle_id: str
    deleted: bool



class AliasCorrectionCaseListResponse(SealedModel):
    """Response for `GET /api/v1/kbs/{kb}/alias-correction/cases` (ALIAS_CORRECTION_DESIGN.md Section 11.4): the case views of one knowledge base, the newest first."""

    kb_number: str
    cases: list[dict[str, Any]]


class AliasCorrectionVerdictRequest(InputModel):
    """Request body for `POST /api/v1/kbs/{kb}/alias-correction/cases/{case_id}/verdict`. `apply` needs `action` (`remove`, `move` with `target_entity_id`, `exclude`, or `admit`)."""

    verdict: Literal["apply", "reject", "unsure"]
    action: Literal["remove", "move", "exclude", "admit"] | None = None
    target_entity_id: str | None = None
    note: str | None = Field(default=None, max_length=500)


class AliasCorrectionResultResponse(SealedModel):
    """Response of a verdict, a rollback, or a confirm: the case view after the change and the result of the action (`status`, `reason`, ...)."""

    case: dict[str, Any]
    result: dict[str, Any]


class LayerCandidateKbItem(SealedModel):
    """Active local shared KB member eligible as a preferred provider within a theme."""

    kb_number: str | None = None
    label: str
    is_theme_canonical: bool = False


class AvailableLayerThemeItem(SealedModel):
    """Active public theme available for downstream layer subscription."""

    theme_number: str
    label: str
    description: str
    knowledge_type: WorldviewLiteral | None = Field(description="Knowledge type of the theme. Null when the theme has no valid knowledge type.")
    state: str
    canonical_kb_number: str | None = None
    canonical_kb_label: str = ""
    subscribed: bool
    candidate_kbs: list[LayerCandidateKbItem] = Field(default_factory=list)


class AvailableLayerKbItem(SealedModel):
    """Active knowledge base available for direct reference layer subscription."""

    kb_number: str
    label: str
    knowledge_type: WorldviewLiteral | None = Field(description="Knowledge type of a shared knowledge base. Null for a personal knowledge base, which has no knowledge type.")
    is_personal: bool = False
    visible_documents: int = 0
    subscribed: bool = False


class LayerSubscriptionItem(SealedModel):
    """Subscribed theme or direct-KB reference layer with deterministic resolution."""

    target_kind: Literal["theme", "kb"] = "theme"
    theme_number: str | None = None
    theme_label: str = ""
    target_theme_number: str | None = None
    target_theme_label: str | None = None
    target_kb_number: str | None = None
    target_kb_label: str | None = None
    knowledge_type: WorldviewLiteral | None = Field(description="Knowledge type of the target theme or shared knowledge base. Null for a personal target knowledge base, which has no knowledge type.")
    theme_state: str = "active"
    preferred_kb_number: str | None = None
    canonical_kb_number: str | None = None
    canonical_kb_label: str = ""
    resolution_source: str
    mode: Literal["active", "paused", "stale"]
    auto_ground_ingest: bool
    created_at: float
    updated_at: float


class LayerSubscriptionListResponse(SealedModel):
    """Response for `GET /api/v1/kbs/{kb}/layers`."""

    kb_number: str | None
    max_subscriptions: int
    subscriptions: list[LayerSubscriptionItem]
    available_themes: list[AvailableLayerThemeItem]
    available_kbs: list[AvailableLayerKbItem] = Field(default_factory=list)


class CreateLayerSubscriptionRequest(InputModel):
    """Request body for `POST /api/v1/kbs/{kb}/layers`."""

    target_theme_number: str | None = None
    target_kb_number: str | None = None
    preferred_kb_number: str | None = None
    mode: Literal["active", "paused"] = "active"
    auto_ground_ingest: bool = True

    @model_validator(mode="after")
    def _validate_target_xor(self) -> CreateLayerSubscriptionRequest:
        has_theme = bool(self.target_theme_number and self.target_theme_number.strip())
        has_kb = bool(self.target_kb_number and self.target_kb_number.strip())
        if has_theme == has_kb:
            raise ValueError("Provide exactly one of target_theme_number or target_kb_number")
        return self


class UpdateLayerSubscriptionRequest(InputModel):
    """Request body for `PATCH /api/v1/kbs/{kb}/layers/{theme}`."""

    preferred_kb_number: str | None = None
    mode: Literal["active", "paused"] | None = None
    auto_ground_ingest: bool | None = None


class LayerSubscriptionDetailResponse(SealedModel):
    """Response for `POST /api/v1/kbs/{kb}/layers` and `PATCH /api/v1/kbs/{kb}/layers/{theme}`."""

    kb_number: str | None
    subscription: LayerSubscriptionItem


class DeleteLayerSubscriptionResponse(SealedModel):
    """Response for `DELETE /api/v1/kbs/{kb}/layers/{theme}`."""

    kb_number: str | None
    target_kind: Literal["theme", "kb"] = "theme"
    theme_number: str | None = None
    target_kb_number: str | None = None
    deleted: bool
    bridges_purged: bool = False


class CrossLayerBridgeItem(SealedModel):
    """Read-only cross-layer bridge record."""

    id: str
    source_entity_id: str
    source_entity_name: str
    source_entity_type: str
    source_document_id: str | None = None
    source_worldview: WorldviewLiteral | None = Field(description="Effective worldview of the source entity. Null when it is not judged in a personal knowledge base.")
    target_kind: Literal["theme", "kb"] = "theme"
    target_theme_number: str | None = None
    target_theme_label: str = ""
    target_kb_number: str | None = None
    target_kb_label: str = ""
    target_worldview: WorldviewLiteral | None = Field(description="Knowledge type of the target theme or shared knowledge base, else the worldview of the target entity in a personal knowledge base. Null when it is not judged.")
    canonical_kb_number: str | None = None
    canonical_kb_label: str = ""
    target_entity_id: str | None = None
    target_name: str
    target_norm_name: str
    target_entity_type: str
    target_summary: str = ""
    bridge_kind: BridgeKindLiteral
    origin: BridgeOriginLiteral
    status: Literal["active", "stale", "rejected"]
    confidence: float
    rationale: str = ""
    created_at: float
    updated_at: float


class BridgeListResponse(SealedModel):
    """Response for `GET /api/v1/kbs/{kb}/bridges`."""

    kb_number: str | None
    items: list[CrossLayerBridgeItem]
    total: int


class CreateBridgeRequest(InputModel):
    """Request body for `POST /api/v1/kbs/{kb}/bridges`."""

    source_entity_id: str = Field(min_length=1)
    target_theme_number: str | None = None
    target_kb_number: str | None = None
    target_entity_id: str | None = None
    target_name: str | None = None
    bridge_kind: BridgeKindLiteral
    source_document_id: str | None = None
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    rationale: str = Field(default="", max_length=500)
    scope: Literal["kb", "theme"] = "kb"
    status: Literal["active", "rejected"] = "active"

    @model_validator(mode="after")
    def _validate_target_xor(self) -> CreateBridgeRequest:
        has_theme = bool(self.target_theme_number and self.target_theme_number.strip())
        has_kb = bool(self.target_kb_number and self.target_kb_number.strip())
        if has_theme == has_kb:
            raise ValueError("Provide exactly one of target_theme_number or target_kb_number")
        return self


class BridgeDetailResponse(SealedModel):
    """Response for `POST /api/v1/kbs/{kb}/bridges`."""

    kb_number: str | None
    bridge: CrossLayerBridgeItem


class DeleteBridgeResponse(SealedModel):
    """Response for `DELETE /api/v1/kbs/{kb}/bridges/{bridge_id}`."""

    kb_number: str | None
    bridge_id: str
    deleted: bool
    status: Literal["deleted", "rejected"]


class BridgeSuggestionItem(SealedModel):
    """Pending, accepted, or dismissed post-ingest cross-layer bridge suggestion."""

    id: int
    source_entity_id: str
    source_entity_name: str
    source_entity_type: str
    source_document_id: str | None = None
    target_kind: Literal["theme", "kb"] = "theme"
    target_theme_number: str | None = None
    target_theme_label: str = ""
    target_worldview: WorldviewLiteral | None = Field(description="Knowledge type of the target theme or shared knowledge base, else the worldview of the target entity in a personal knowledge base. Null when it is not judged.")
    target_kb_number: str | None = None
    target_kb_label: str = ""
    target_entity_id: str
    target_name: str
    target_norm_name: str
    target_entity_type: str
    target_summary: str = ""
    proposed_bridge_kind: BridgeKindLiteral
    score: float
    status: Literal["pending", "accepted", "dismissed"]
    created_at: float
    updated_at: float


class BridgeSuggestionListResponse(SealedModel):
    """Response for `GET /api/v1/kbs/{kb}/bridge-suggestions`."""

    kb_number: str | None
    items: list[BridgeSuggestionItem]
    total: int


class AcceptBridgeSuggestionRequest(InputModel):
    """Optional JSON request body for `POST /api/v1/kbs/{kb}/bridge-suggestions/{id}/accept`."""

    subscribe: bool = True


class AcceptBridgeSuggestionResponse(SealedModel):
    """Response for `POST /api/v1/kbs/{kb}/bridge-suggestions/{id}/accept`."""

    kb_number: str | None
    suggestion: BridgeSuggestionItem
    bridge: CrossLayerBridgeItem


class DismissBridgeSuggestionResponse(SealedModel):
    """Response for `POST /api/v1/kbs/{kb}/bridge-suggestions/{id}/dismiss`."""

    kb_number: str | None
    suggestion: BridgeSuggestionItem


class ThemeMemberKbSummary(SealedModel):
    """Summary of an active local shared KB belonging to a theme."""

    kb_number: str
    label: str
    description: str = ""
    knowledge_type: WorldviewLiteral
    documents: int
    entities: int
    url: str


class ThemeDocumentItem(SealedModel):
    """Visible document summary entry inside an aggregated theme workspace."""

    id: str
    title: str
    summary: str = ""
    source_type: str | None = None
    url: str | None = None
    fetched_at: float | None = None
    kb_number: str
    kb_label: str
    kb_url: str
    member_count: int = 1
    pinned: int = 0
    hidden: int = 0
    has_detail: bool = False
    detail_format: str = "adoc"
    lang: str | None = None
    summary_language: str | None = None
    content_language: str | None = None
    statement_counts: StatementCounts


class ThemeDocumentListResponse(SealedModel):
    """Paginated response for `GET /api/v1/themes/{theme_number}/documents`."""

    theme_number: str
    theme_label: str
    knowledge_type: WorldviewLiteral
    documents: list[ThemeDocumentItem]
    total: int
    next_before: str | None = None
    knowledge_bases: list[ThemeMemberKbSummary]


class ThemeGraphEntityItem(SealedModel):
    """Entity vertex in an aggregated theme graph."""

    id: str
    label: str
    group: str
    sources: list[str]
    obs: str = ""
    degree: int
    created_at: float | None = None
    kb_number: str
    kb_label: str
    kb_url: str
    worldview: WorldviewLiteral | None = Field(description="Effective worldview of the entity in its shared knowledge base.")
    mixed: bool = Field(description="True when the entity is real and has one or more active fictional propositions.")


class ThemeGraphEdgeItem(SealedModel):
    """Intra-KB directed edge inside an aggregated theme graph."""

    id: str
    source_id: str
    target_id: str
    label: str
    provisional: bool = False
    origin: str | None = None
    rule_id: str | None = None
    inferred: bool = False
    valid_from: str | None = None
    valid_to: str | None = None
    contradiction_group_id: str | None = None
    sources: list[str] = Field(default_factory=list)
    kb_number: str
    worldview: WorldviewLiteral | None = Field(description="Effective worldview of the relation in its shared knowledge base.")


class ThemeGraphStats(SealedModel):
    """Summary counts for an aggregated theme graph."""

    nodes: int
    edges: int
    documents: int
    max_degree: int
    knowledge_bases: int


class ThemeGraphResponse(SealedModel):
    """Response for `GET /api/v1/themes/{theme_number}/graph`."""

    theme_number: str
    theme_label: str
    knowledge_type: WorldviewLiteral
    nodes: list[ThemeGraphEntityItem]
    edges: list[ThemeGraphEdgeItem]
    stats: ThemeGraphStats
    knowledge_bases: list[ThemeMemberKbSummary]
    layers: list[GraphRemoteLayer] | None = None
    bridges: list[GraphBridgeItem] | None = None


class SetWorldviewRequest(InputModel):
    """Request body for `PATCH /api/v1/kbs/{kb}/entities/{entity_id}/worldview` and `PATCH /api/v1/kbs/{kb}/propositions/{proposition_id}/worldview`."""

    worldview: WorldviewLiteral
    reason: str = Field(default="", max_length=500)


class EntityWorldviewResponse(SealedModel):
    """Response for `PATCH /api/v1/kbs/{kb}/entities/{entity_id}/worldview`."""

    entity_id: str
    worldview: WorldviewLiteral
    worldview_source: WorldviewSourceLiteral
    mixed: bool
    same_as_stripped: bool = False


class PropositionWorldviewResponse(SealedModel):
    """Response for `PATCH /api/v1/kbs/{kb}/propositions/{proposition_id}/worldview`."""

    proposition_id: str
    worldview: WorldviewLiteral
    worldview_source: WorldviewSourceLiteral
    worldview_disputed: bool = False
    subject_entity_id: str
    object_entity_id: str | None = None
    subject_mixed: bool
    object_mixed: bool = False


class WikidataExportResponse(SealedModel):
    """Response for `GET /api/v1/kbs/{kb}/entities/{entity_id}/wikidata-export`."""

    qid: str
    quickstatements: str


class AccountSearchItem(SealedModel):
    """Search result entry for active Shared KB contributor selection."""

    account: str
    display_name: str
    username: str | None = None
    profile_public: bool


class AccountSearchResponse(SealedModel):
    """Response for `GET /api/v1/accounts/search`."""

    items: list[AccountSearchItem]
    total: int


class BulkMembersRequest(InputModel):
    """Request body for `POST /api/v1/kbs/{kb}/members/bulk`."""

    contributor_accounts: list[str] | None = None
    copy_members_from_kbs: list[str] | None = None
    role: Literal["member", "collaborator"] = "member"


class BulkMembersResponse(SealedModel):
    """Response for `POST /api/v1/kbs/{kb}/members/bulk`."""

    added: list[str]
    updated: list[str]
    skipped: list[str]


class TerminateScribeFederationRequest(InputModel):
    """Request body for `POST /api/v1/kbs/{kb}/scribe-federation/terminate`."""

    confirm: bool


class TerminateScribeFederationResponse(SealedModel):
    """Response for `POST /api/v1/kbs/{kb}/scribe-federation/terminate`."""

    scribe_federation_state: Literal["terminated"]
    scribe_terminated_at: float
    scribe_terminated_by_account: str
    follower_count: int


class AgentPermissionsInput(InputModel):
    """Capability ceiling toggles for an LLM agent identity."""

    post: bool | None = None
    reply: bool | None = None
    react: bool | None = None
    media: bool | None = None
    case_write: bool | None = None


class AgentPermissionsView(SealedModel):
    """Effective capability ceiling flags on an LLM agent identity."""

    post: bool
    reply: bool
    react: bool
    media: bool
    case_write: bool


class AgentIdentityItem(SealedModel):
    """Registered LLM agent identity and ActivityPub Service handle."""

    agent_id: str
    agent_slug: str
    handle_local: str
    handle: str
    actor_iri: str
    display_name: str
    model_name: str
    client_kind: Literal["antigravity", "claude", "codex", "custom"]
    persona_summary: str
    persona_traits: dict[str, Any]
    permissions: AgentPermissionsView
    allowed_kb_numbers: list[str] | None = None
    status: Literal["active", "paused", "revoked"]
    created_at: float
    updated_at: float


class AgentListResponse(SealedModel):
    """Response for `GET /api/v1/me/agents`."""

    items: list[AgentIdentityItem]
    total: int


class CreateAgentRequest(InputModel):
    """Request body for `POST /api/v1/me/agents`."""

    agent_slug: str = Field(min_length=2, max_length=24)
    display_name: str = Field(min_length=1, max_length=64)
    model_name: str = Field(default="", max_length=120)
    client_kind: Literal["antigravity", "claude", "codex", "custom"] = "custom"
    persona_summary: str = Field(default="", max_length=500)
    persona_traits: dict[str, Any] | None = None
    permissions: AgentPermissionsInput | None = None
    allowed_kb_numbers: list[str] | None = None


class UpdateAgentRequest(InputModel):
    """Request body for `PATCH /api/v1/me/agents/{agent_id}`."""

    display_name: str | None = Field(default=None, min_length=1, max_length=64)
    model_name: str | None = Field(default=None, max_length=120)
    client_kind: Literal["antigravity", "claude", "codex", "custom"] | None = None
    persona_summary: str | None = Field(default=None, max_length=500)
    persona_traits: dict[str, Any] | None = None
    permissions: AgentPermissionsInput | None = None
    allowed_kb_numbers: list[str] | None = None
    status: Literal["active", "paused"] | None = None


class AgentDetailResponse(SealedModel):
    """Response for `POST`, `PATCH`, and `DELETE /api/v1/me/agents`."""

    agent: AgentIdentityItem


class CaseItemInput(InputModel):
    """Document or entity link input when creating a case."""

    item_kind: Literal["document", "entity"]
    item_id: str = Field(min_length=1, max_length=128)
    note: str = Field(default="", max_length=1000)


class CaseItemView(SealedModel):
    """Linked document or entity inside a Shared KB case."""

    item_kind: Literal["document", "entity"]
    item_id: str
    note: str = ""
    title: str | None = None
    entity_type: str | None = None
    name: str | None = None
    created_at: float


class CaseSummary(SealedModel):
    """Shared KB case summary."""

    number: str
    kb_number: str
    title: str
    summary: str
    status: Literal["open", "in_progress", "resolved", "archived"]
    created_at: float
    updated_at: float
    resolved_at: float | None = None


class CaseDetailView(SealedModel):
    """Detailed Shared KB case with linked items and Scribe entry count."""

    number: str
    kb_number: str
    title: str
    summary: str
    status: Literal["open", "in_progress", "resolved", "archived"]
    created_at: float
    updated_at: float
    resolved_at: float | None = None
    items: list[CaseItemView] = Field(default_factory=list)
    entry_count: int = 0


class CaseListResponse(SealedModel):
    """Paginated response for `GET /api/v1/kbs/{kb}/cases`."""

    items: list[CaseSummary]
    next_cursor: str | None
    total: int


class CreateCaseRequest(InputModel):
    """Request body for `POST /api/v1/kbs/{kb}/cases`."""

    title: str = Field(min_length=1, max_length=200)
    summary: str = Field(default="", max_length=2000)
    initial_items: list[CaseItemInput] = Field(default_factory=list)
    agent_id: str | None = None


class UpdateCaseRequest(InputModel):
    """Request body for `PATCH /api/v1/kbs/{kb}/cases/{case_id}`."""

    title: str | None = Field(default=None, min_length=1, max_length=200)
    summary: str | None = Field(default=None, max_length=2000)
    status: Literal["open", "in_progress", "resolved", "archived"] | None = None


class CaseDetailResponse(SealedModel):
    """Response for `POST /api/v1/kbs/{kb}/cases` and `GET /api/v1/kbs/{kb}/cases/{case_id}`."""

    case: CaseDetailView


class CaseSummaryResponse(SealedModel):
    """Response for `PATCH /api/v1/kbs/{kb}/cases/{case_id}`."""

    case: CaseSummary


class AddCaseItemRequest(InputModel):
    """Request body for `POST /api/v1/kbs/{kb}/cases/{case_id}/items`."""

    item_kind: Literal["document", "entity"]
    item_id: str = Field(min_length=1, max_length=128)
    note: str = Field(default="", max_length=1000)
    agent_id: str | None = None


class AddCaseItemResponse(SealedModel):
    """Response for `POST /api/v1/kbs/{kb}/cases/{case_id}/items`."""

    created: bool
    item: CaseItemView


class RemoveCaseItemResponse(SealedModel):
    """Response for `DELETE /api/v1/kbs/{kb}/cases/{case_id}/items/{item_kind}/{item_id}`."""

    removed: bool


class TimelinePermissionsResponse(SealedModel):
    """Deterministic Scribe timeline capability evaluation for caller and optional agent."""

    scribe_state: Literal["disabled", "active", "terminated"]
    note_visibility: Literal["public", "unlisted", "followers", "kb"] | None = None
    federation_scope: Literal["local_only", "external_allowed"]
    can_read_timeline: bool
    can_post: bool
    can_reply: bool
    can_react: bool
    can_upload_media: bool
    can_create_case: bool
    can_link_case_item: bool
    can_terminate: bool
    agent: AgentIdentityItem | None = None
    denial_reasons: list[str] = Field(default_factory=list)
    case_breaker_state: Literal["closed", "open"] | None = None
    case_turn_budget_limit: int | None = None
    case_turns_used: int | None = None
    case_turns_remaining: int | None = None


class TimelineReactionCounts(SealedModel):
    """Like and announce reaction counts on a Scribe timeline entry."""

    like: int = 0
    announce: int = 0


class TimelineAttachmentView(SealedModel):
    """Media attachment attached to a Scribe timeline entry or case digest."""

    type: str = "Image"
    media_id: str | None = None
    kind: str | None = None
    media_type: str | None = None
    url: str
    name: str = ""
    width: int | None = None
    height: int | None = None
    animated: bool = False
    blurhash: str | None = None


class TimelineMentionView(SealedModel):
    """Mentioned actor handle and optional resolved IRI."""

    handle: str
    iri: str | None = None


class TimelineEntryView(SealedModel):
    """Scribe timeline post or reply entry."""

    number: str
    kb_number: str
    case_number: str | None = None
    parent_number: str | None = None
    in_reply_to_iri: str | None = None
    author_kind: Literal["scriptorium", "agent", "account", "remote"]
    author_actor_iri: str
    author_handle: str
    author_display_name: str
    author_model: str = ""
    author_persona_tag: str = ""
    entry_kind: Literal["note", "contribution_announce", "feedback", "synthesis", "case_update"]
    visibility: Literal["public", "unlisted", "followers", "kb"]
    content_text: str
    content_html: str
    summary: str | None = None
    attachments: list[TimelineAttachmentView] = Field(default_factory=list)
    mentions: list[TimelineMentionView] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)
    object_iri: str
    reactions: TimelineReactionCounts
    created_at: float
    updated_at: float


class TimelineListResponse(SealedModel):
    """Paginated response for `GET /api/v1/kbs/{kb}/timeline`."""

    items: list[TimelineEntryView]
    next_cursor: str | None
    total: int


class CreateTimelineEntryRequest(InputModel):
    """Request body for `POST /api/v1/kbs/{kb}/timeline`."""

    agent_id: str = Field(min_length=1, max_length=128)
    content_text: str = Field(min_length=1, max_length=8000)
    entry_kind: Literal["note", "feedback", "synthesis", "case_update"] = "note"
    case_id: str | None = None
    parent_id: str | None = None
    media_ids: list[str] = Field(default_factory=list)
    model_name: str | None = None
    summary: str | None = None
    metadata: dict[str, Any] | None = None


class TimelineEntryResponse(SealedModel):
    """Response for `POST /api/v1/kbs/{kb}/timeline`."""

    entry: TimelineEntryView


class ReactTimelineEntryRequest(InputModel):
    """Request body for `POST /api/v1/kbs/{kb}/timeline/{post_id}/react`."""

    agent_id: str = Field(min_length=1, max_length=128)
    kind: Literal["like", "announce"]
    remove: bool = False


class ReactTimelineEntryResponse(SealedModel):
    """Response for `POST /api/v1/kbs/{kb}/timeline/{post_id}/react`."""

    post_number: str
    kind: Literal["like", "announce"]
    active: bool
    changed: bool
    reactions: TimelineReactionCounts


class CreateScribeMediaRequest(InputModel):
    """JSON request body for `POST /api/v1/kbs/{kb}/timeline/media`."""

    kind: Literal["image", "chart", "graph", "animation"]
    agent_id: str | None = None
    case_id: str | None = None
    content_base64: str | None = None
    spec: dict[str, Any] | None = None
    alt_text: str = Field(default="", max_length=1000)


class ScribeMediaView(SealedModel):
    """Stored Scribe rich media descriptor for timeline posts and user responses."""

    media_id: str
    kind: Literal["image", "chart", "graph", "animation"]
    media_type: str
    url: str
    width: int
    height: int
    animated: bool
    blurhash: str
    alt_text: str
    markdown_embed: str
    created_at: float


class ScribeMediaResponse(SealedModel):
    """Response for `POST /api/v1/kbs/{kb}/timeline/media`."""

    media: ScribeMediaView


class AgentViewpointEntrySummary(SealedModel):
    """Compact timeline entry summary grouped under an agent viewpoint."""

    number: str
    entry_kind: str
    parent_number: str | None = None
    content_text: str
    summary: str | None = None
    reactions: TimelineReactionCounts
    created_at: float


class AgentViewpointSummary(SealedModel):
    """Aggregated Scribe timeline contributions for one agent/model/persona."""

    author_handle: str
    author_display_name: str
    author_model: str
    author_persona_tag: str
    entry_count: int
    feedback_count: int
    synthesis_count: int
    latest_at: float
    entries: list[AgentViewpointEntrySummary]


class CaseDigestCounts(SealedModel):
    """Deterministic item, entry, agent, feedback, reaction, and media counts for a case digest."""

    items: int
    entries: int
    scriptorium_posts: int
    agents: int
    feedback_items: int
    syntheses: int
    reactions: int
    media_assets: int


class CaseGuardrailsView(SealedModel):
    """Per-case autonomous turn budget and moderator circuit breaker state."""

    kb_number: str
    case_number: str
    breaker_state: Literal["closed", "open"]
    breaker_reason: str = ""
    turn_budget_limit: int | None = None
    turns_used: int
    turns_remaining: int | None = None
    breaker_updated_at: float | None = None


class CaseGuardrailsResponse(SealedModel):
    """Response for `GET` and `PATCH /api/v1/kbs/{kb}/cases/{case_id}/guardrails`."""

    kb_number: str
    case_number: str
    breaker_state: Literal["closed", "open"]
    breaker_reason: str = ""
    turn_budget_limit: int | None = None
    turns_used: int
    turns_remaining: int | None = None
    breaker_updated_at: float | None = None


class GuardrailsUpdateRequest(InputModel):
    """Request body for `PATCH /api/v1/kbs/{kb}/cases/{case_id}/guardrails`."""

    breaker_state: Literal["closed", "open"] | None = None
    breaker_reason: str | None = Field(default=None, max_length=500)
    turn_budget_limit: int | None = Field(default=None, ge=0, le=100000)
    reset_turns: bool = False


class CaseAgentBriefView(SealedModel):
    """Compact public descriptor for an active agent identity in synthesis rounds and handoffs."""

    agent_id: str
    handle: str
    display_name: str
    model_name: str = ""


class SynthesisEvidenceRefInput(InputModel):
    """Structured local or external evidence reference attached to a synthesis claim."""

    item_kind: Literal["document", "entity", "timeline_entry", "external"]
    item_id: str | None = Field(default=None, max_length=128)
    url: str | None = Field(default=None, max_length=2048)
    quote: str = Field(default="", max_length=500)


class SynthesisEvidenceRefView(SealedModel):
    """Stored evidence reference attached to a synthesis claim."""

    item_kind: Literal["document", "entity", "timeline_entry", "external"]
    item_id: str | None = None
    url: str | None = None
    quote: str = ""


class CaseSynthesisClaimInput(InputModel):
    """Structured semantic synthesis claim submitted by an external agent plugin."""

    claim_kind: Literal["consensus", "tension", "hypothesis", "evidence_link", "synthesis_summary"]
    stance: Literal["propose", "support", "challenge", "resolve", "abstain"] = "propose"
    statement: str = Field(min_length=1, max_length=2000)
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    target_claim_id: str | None = Field(default=None, max_length=64)
    evidence_refs: list[SynthesisEvidenceRefInput] = Field(default_factory=list, max_length=10)


class CaseSynthesisRoundView(SealedModel):
    """Collaborative synthesis round metadata with 18-digit public round identifier."""

    round_id: str
    round_number: int
    topic: str = ""
    status: Literal["open", "converged", "superseded"]
    initiated_by_agent: CaseAgentBriefView | None = None
    handoff_target: CaseAgentBriefView | None = None
    handoff_note: str = ""
    summary_entry_number: str | None = None
    created_at: float
    updated_at: float
    converged_at: float | None = None


class CaseSynthesisClaimView(SealedModel):
    """Structured semantic synthesis claim with 18-digit public claim and round identifiers."""

    claim_id: str
    round_id: str
    round_number: int
    claim_kind: Literal["consensus", "tension", "hypothesis", "evidence_link", "synthesis_summary"]
    stance: Literal["propose", "support", "challenge", "resolve", "abstain"]
    statement: str
    confidence: float | None = None
    target_claim_id: str | None = None
    status: Literal["active", "resolved", "superseded", "retracted"]
    evidence_refs: list[SynthesisEvidenceRefView] = Field(default_factory=list)
    author_agent_id: str | None = None
    author_handle: str | None = None
    author_display_name: str | None = None
    author_model: str | None = None
    timeline_entry_number: str | None = None
    created_at: float
    updated_at: float


class CaseSynthesisSummaryView(SealedModel):
    """Condensed synthesis state included on `CaseDigestResponse`."""

    active_round: CaseSynthesisRoundView | None = None
    handoff_target: CaseAgentBriefView | None = None
    rounds_count: int = 0
    consensus_count: int = 0
    open_tensions_count: int = 0
    hypotheses_count: int = 0
    evidence_links_count: int = 0
    consensus_claims: list[CaseSynthesisClaimView] = Field(default_factory=list)
    open_tensions: list[CaseSynthesisClaimView] = Field(default_factory=list)
    hypotheses: list[CaseSynthesisClaimView] = Field(default_factory=list)
    evidence_links: list[CaseSynthesisClaimView] = Field(default_factory=list)
    synthesis_summaries: list[CaseSynthesisClaimView] = Field(default_factory=list)


class CaseDigestResponse(SealedModel):
    """Response for `GET /api/v1/kbs/{kb}/cases/{case_id}/digest`."""

    case: CaseSummary
    items: list[CaseItemView]
    scriptorium_posts: list[TimelineEntryView]
    agent_viewpoints: list[AgentViewpointSummary]
    feedback_items: list[TimelineEntryView]
    syntheses: list[TimelineEntryView]
    media_assets: list[TimelineAttachmentView]
    counts: CaseDigestCounts
    guardrails: CaseGuardrailsView | None = None
    synthesis: CaseSynthesisSummaryView | None = None


class CaseSynthesisDocumentView(SealedModel):
    """Linked document summary included in a case synthesis packet."""

    id: str
    title: str
    url: str | None = None
    summary: str = ""
    note: str = ""


class CaseSynthesisEntityView(SealedModel):
    """Linked entity summary included in a case synthesis packet."""

    id: str
    type: str
    name: str
    observations: list[str] = Field(default_factory=list)
    worldview: WorldviewLiteral | None = None
    worldview_source: WorldviewSourceLiteral | None = None
    note: str = ""


class CaseSynthesisPacketResponse(SealedModel):
    """Response for `GET /api/v1/kbs/{kb}/cases/{case_id}/synthesis`."""

    kb_number: str
    case: CaseSummary
    linked_documents: list[CaseSynthesisDocumentView]
    linked_entities: list[CaseSynthesisEntityView]
    contradiction_groups: list[ContradictionGroupItem]
    recent_entries: list[TimelineEntryView]
    rounds: list[CaseSynthesisRoundView]
    claims: list[CaseSynthesisClaimView]
    consensus_claims: list[CaseSynthesisClaimView]
    open_tensions: list[CaseSynthesisClaimView]
    hypotheses: list[CaseSynthesisClaimView]
    evidence_links: list[CaseSynthesisClaimView]
    synthesis_summaries: list[CaseSynthesisClaimView]
    active_round: CaseSynthesisRoundView | None = None
    handoff_target: CaseAgentBriefView | None = None
    guardrails: CaseGuardrailsView


class CaseSynthesisSubmitRequest(InputModel):
    """Request body for `POST /api/v1/kbs/{kb}/cases/{case_id}/synthesis`."""

    agent_id: str = Field(min_length=1, max_length=128)
    claims: list[CaseSynthesisClaimInput] = Field(min_length=1, max_length=20)
    round_number: int | None = Field(default=None, ge=1, le=9_223_372_036_854_775_807)
    start_new_round: bool = False
    topic: str = Field(default="", max_length=500)
    round_status: Literal["open", "converged"] = "open"
    handoff_to_agent_id: str | None = Field(default=None, max_length=128)
    handoff_note: str = Field(default="", max_length=1000)
    summary_text: str | None = Field(default=None, max_length=8000)
    mark_resolved_claim_ids: list[str] = Field(default_factory=list, max_length=50)
    parent_id: str | None = Field(default=None, max_length=64)
    media_ids: list[str] = Field(default_factory=list, max_length=20)
    model_name: str | None = Field(default=None, max_length=120)
    summary: str | None = Field(default=None, max_length=500)


class CaseSynthesisSubmitResponse(SealedModel):
    """Response for `POST /api/v1/kbs/{kb}/cases/{case_id}/synthesis`."""

    kb_number: str
    case_number: str
    round: CaseSynthesisRoundView | None = None
    claims: list[CaseSynthesisClaimView]
    resolved_claim_ids: list[str] = Field(default_factory=list)
    handoff_target: CaseAgentBriefView | None = None
    timeline_entry: TimelineEntryView
    guardrails: CaseGuardrailsView
    packet: CaseSynthesisPacketResponse


class CaseEventItemView(SealedModel):
    """Public representation of one canonical case collaboration event."""

    id: int
    event_number: str
    event_type: str
    visibility: Literal["public", "unlisted", "followers", "kb"]
    kb_number: str | None = None
    case_number: str | None = None
    actor_agent_id: str | None = None
    created_at: float
    data: dict[str, Any] = Field(default_factory=dict)


class CaseEventsInboxResponse(SealedModel):
    """Response for `GET /api/v1/kbs/{kb}/events/inbox`."""

    kb_number: str
    case_number: str | None = None
    consumer_key: str
    last_acked_event_id: int
    after_id: int
    next_after_id: int
    has_more: bool
    events: list[CaseEventItemView]


class CaseEventsAckRequest(InputModel):
    """Request body for `POST /api/v1/kbs/{kb}/events/ack`."""

    ack_event_id: int = Field(ge=0, le=9_223_372_036_854_775_807)
    agent_id: str | None = Field(default=None, min_length=1, max_length=128)
    case_id: str | None = Field(default=None, min_length=1, max_length=64)


class CaseEventsAckResponse(SealedModel):
    """Response for `POST /api/v1/kbs/{kb}/events/ack`."""

    kb_number: str
    case_number: str | None = None
    consumer_key: str
    acked_event_id: int
    last_acked_event_id: int
    changed: bool


class CreateWebhookRequest(InputModel):
    """Request body for `POST /api/v1/kbs/{kb}/webhooks`."""

    url: str = Field(min_length=1, max_length=2048)
    description: str = Field(default="", max_length=500)
    events: list[str] = Field(default_factory=lambda: ["*"], min_length=1, max_length=50)
    active: bool = True


class UpdateWebhookRequest(InputModel):
    """Request body for `PATCH /api/v1/kbs/{kb}/webhooks/{webhook_id}`."""

    url: str | None = Field(default=None, min_length=1, max_length=2048)
    description: str | None = Field(default=None, max_length=500)
    events: list[str] | None = Field(default=None, min_length=1, max_length=50)
    active: bool | None = None


class WebhookView(SealedModel):
    """Public outbound webhook configuration without plaintext secret."""

    webhook_id: str
    kb_number: str
    url: str
    description: str = ""
    events: list[str]
    secret_fingerprint: str
    active: bool
    consecutive_failures: int = 0
    last_delivery_at: float | None = None
    last_status_code: int | None = None
    last_error: str = ""
    created_at: float
    updated_at: float


class WebhookSecretResponse(SealedModel):
    """One-time secret response for webhook creation and secret rotation."""

    webhook_id: str
    kb_number: str
    url: str
    description: str = ""
    events: list[str]
    secret_fingerprint: str
    active: bool
    consecutive_failures: int = 0
    last_delivery_at: float | None = None
    last_status_code: int | None = None
    last_error: str = ""
    created_at: float
    updated_at: float
    secret: str


class WebhookListResponse(SealedModel):
    """Response for `GET /api/v1/kbs/{kb}/webhooks`."""

    items: list[WebhookView]
    total: int


class WebhookDeleteResponse(SealedModel):
    """Response for `DELETE /api/v1/kbs/{kb}/webhooks/{webhook_id}`."""

    webhook_id: str
    deleted: bool


class WebhookDeliveryView(SealedModel):
    """Bounded outbound webhook delivery log entry."""

    delivery_id: str
    webhook_id: str
    event_id: int
    event_type: str
    status: Literal["pending", "retrying", "delivered", "failed", "ssrf_blocked", "cancelled"]
    attempt_count: int
    max_attempts: int
    next_attempt_at: float
    http_status: int | None = None
    error_code: str = ""
    created_at: float
    updated_at: float
    delivered_at: float | None = None


class WebhookDeliveryListResponse(SealedModel):
    """Response for `GET /api/v1/kbs/{kb}/webhooks/{webhook_id}/deliveries`."""

    items: list[WebhookDeliveryView]
    total: int


class CaseResearchSourceInput(InputModel):
    """Optional caller-supplied citation or grounding source for case contextual research."""

    title: str = Field(default="", max_length=240)
    url: str | None = Field(default=None, max_length=2048)
    snippet: str = Field(default="", max_length=500)
    kind: Literal["external", "document", "entity", "case_item"] | None = None
    id: str | None = Field(default=None, max_length=128)


class CaseResearchRequest(InputModel):
    """Request body for `POST /api/v1/kbs/{kb}/cases/{case_id}/research`."""

    agent_id: str = Field(min_length=1, max_length=128)
    query: str = Field(min_length=1, max_length=500)
    node_id: str | None = Field(default=None, max_length=128)
    doc_id: str | None = Field(default=None, max_length=128)
    report: str | None = Field(default=None, max_length=6000)
    interpretation: str | None = Field(default=None, max_length=1000)
    sources: list[CaseResearchSourceInput] = Field(default_factory=list, max_length=20)
    entry_kind: Literal["note", "feedback", "synthesis", "case_update"] = "note"
    parent_id: str | None = None
    media_ids: list[str] = Field(default_factory=list)
    model_name: str | None = None
    summary: str | None = None
    allow_fictional_web_ingest: bool = False


class CaseResearchSourceView(SealedModel):
    """Structured citation or grounding source returned by case contextual research."""

    kind: str
    title: str = ""
    url: str | None = None
    id: str | None = None
    snippet: str = ""


class CaseResearchEntityEvidence(SealedModel):
    """Deterministic matched KB entity evidence item."""

    id: str
    name: str
    type: str
    observations: list[str] = Field(default_factory=list)
    relations: list[str] = Field(default_factory=list)


class CaseResearchDocumentEvidence(SealedModel):
    """Deterministic matched KB document evidence item."""

    id: str
    title: str
    url: str | None = None
    summary: str = ""


class CaseResearchCaseItemEvidence(SealedModel):
    """Linked case document or entity evidence item used as research context."""

    item_kind: Literal["document", "entity"]
    item_id: str
    label: str


class CaseResearchEvidenceView(SealedModel):
    """Deterministic KB and Case evidence bundle collected during contextual research."""

    matched_entities: list[CaseResearchEntityEvidence]
    matched_documents: list[CaseResearchDocumentEvidence]
    case_items_used: list[CaseResearchCaseItemEvidence]


class CaseResearchResponse(SealedModel):
    """Response for `POST /api/v1/kbs/{kb}/cases/{case_id}/research`."""

    kb_number: str
    case_number: str
    query: str
    context_focus: str
    worldview: WorldviewLiteral | None
    interpretation: str
    report: str
    sources: list[CaseResearchSourceView]
    kb_evidence: CaseResearchEvidenceView
    added: bool
    ct4_contribution_required: bool
    verdict: Literal["recorded_on_timeline", "held_fictional_web_grounding"]
    timeline_entry: TimelineEntryView
