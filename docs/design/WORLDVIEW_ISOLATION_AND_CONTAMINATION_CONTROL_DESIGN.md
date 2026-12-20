# Phase 1 Design: Worldview Isolation and Contamination Control

- **Document Identifier**: `DESIGN-WORLDVIEW-ISOLATION-20261201`
- **Status**: Implemented (`claire.db` `v65`, extended by unit worldview in `v85`–`v88`; verified against `HEAD e4aa3d10`, `SCHEMA_VERSION = 95`): `src/claire/collaboration/worldview.py::check_shared_transfer`, `firewall_blocked`, `worldview_firewall_blocked`, `worldview_conflict`, and `based_on` vs `same_as`.
- **Implementation**: [`THEMES.md`](../implementation/THEMES.md), [`KNOWLEDGE_FEDERATION.md`](../implementation/KNOWLEDGE_FEDERATION.md), [`EXTRACTION.md`](../implementation/EXTRACTION.md) (§10), [`API_HTTP_CONTRACT.md`](../implementation/API_HTTP_CONTRACT.md), [`API_AND_MCP_GUIDE.md`](../implementation/API_AND_MCP_GUIDE.md), [`SCHEMA_VERSIONING.md`](../implementation/SCHEMA_VERSIONING.md) (`v65`).
- **Replaced in part (2026-12-13)**: [`KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md`](KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md) replaces Section 2.1 rule 3 (Mixed-KB Governance Rule), Section 2.2 (`documents.worldview_hint`), invariant W1, and each part of Sections 3, 4, and 6 that reads a worldview of a personal knowledge base or of a document. The worldview is now a property of an entity and of a proposition. The rules between two shared knowledge bases stay.
- **Date**: 2026-12-01
- **Principles**: [`PRINCIPLES.md`](../PRINCIPLES.md) (`A1`–`A4`, `B1`–`B4`, `C1`–`C4`, `F1`–`F3`).
- **Related Documents**:
  - [`SHARED_KNOWLEDGE_BASES_AND_THEMES_DESIGN.md`](SHARED_KNOWLEDGE_BASES_AND_THEMES_DESIGN.md) (`CT4`, `CT12`, `CT14`, `CT15`, `CT18`, `CT20`, `CT24`)
  - [`KNOWLEDGE_FEDERATION_DESIGN.md`](KNOWLEDGE_FEDERATION_DESIGN.md) (`KD7`, `KD9`, `§9.1`, `§10.4`, `§11`, `§12`)
  - [`API_V1_AND_REFERENCE_DESIGN.md`](API_V1_AND_REFERENCE_DESIGN.md) (`AR2`–`AR4`, `/api/v1/*`)
  - [`AGENT_DRIVEN_EXTRACTION_AND_EMBEDDING_DESIGN.md`](AGENT_DRIVEN_EXTRACTION_AND_EMBEDDING_DESIGN.md) (`AED4-rev`, `AED9`, `§5.3`, `§5.4`)
  - [`AGENT_CLIENT_COMMON_SPEC.md`](AGENT_CLIENT_COMMON_SPEC.md) (`§2.2`, `§4`)
  - [`CROSS_TYPE_ENTITY_RESOLUTION_AND_VLM_LOCALIZATION_DESIGN.md`](CROSS_TYPE_ENTITY_RESOLUTION_AND_VLM_LOCALIZATION_DESIGN.md)
  - [`KNOWLEDGE_GRAPH_LINKING_AND_CALIBRATION_DESIGN.md`](KNOWLEDGE_GRAPH_LINKING_AND_CALIBRATION_DESIGN.md)
  - [`ALIAS_CORRECTION_DESIGN.md`](ALIAS_CORRECTION_DESIGN.md)
  - [`DECLARATIVE_TBOX_AND_RULE_INFERENCE_DESIGN.md`](DECLARATIVE_TBOX_AND_RULE_INFERENCE_DESIGN.md) (Phase 2, `SCHEMA_VERSION = 65 -> 66`)
  - [`CROSS_LAYER_WORLDVIEW_BRIDGE_AND_25D_VISUALIZATION_DESIGN.md`](CROSS_LAYER_WORLDVIEW_BRIDGE_AND_25D_VISUALIZATION_DESIGN.md) (Phase 3, `SCHEMA_VERSION = 70 -> 71`: Theme-anchored downstream reference layers, Mention bridges, and 2.5D visualization)

Evidence tags follow [`PRINCIPLES.md`](../PRINCIPLES.md) `F1`: `[code]`, `[measured]`, `[decision]`, `[proposal]`.

---

## 1. Problem Statement and Empirical Baseline

Claire Bible separates shared knowledge bases by `knowledge_type` (`real` or `fictional`). However, runtime pipelines currently leak fictional facts into real-world graphs. `[code]`
Five baseline gaps cause cross-worldview contamination:

1. **Untyped personal knowledge bases (`CT18`)**: `knowledge_bases.knowledge_type` holds `NULL` for personal knowledge bases. `src/claire/store/themes.py::add_theme_member`, `knowledge_type_for_themes`, and `src/claire/collaboration/theme_judgement.py::_knowledge_bases` force all personal knowledge bases to `"real"`. `[code]`
2. **Unrestricted settings and contribution flows**: `src/claire/store/knowledge_base.py::KnowledgeBaseManager.update_kb` allows `fictional -> real` transitions without restriction. `contribute_direct`, `submit_to_themes`, `curation_source`, `curate`, `fork_copy`, and federation handlers lack directional firewall checks. `[code]`
3. **Unconditional `same_as` authority merging**: `src/claire/collaboration/contributions.py::build_graph_from_extraction` runs `_entity_with_authority_id` and `_add_authority_ids` (`wd:`, `isbn:`, `orcid:`) without checking target worldview. `[code]`
4. **Real-world prompt and web-grounding bias**: `src/claire/extract/prompts.py::judge_relationship_prompt` instructs the model to use `"established real-world facts"`. `src/claire/retrieval/research.py::contextual_research` runs web search grounding without a fictional guard. `[code]`
5. **Missing bundle worldview metadata**: `src/claire/ops/graph_bundle.py` (`GRAPH_BUNDLE_FORMAT_VERSION = 4`) exports `manifest.json` and `graph_export.db` with zero `knowledge_type` fields. `[code]`

### 1.1 Anonymized Empirical Baseline (Bundles 1–3)

Scratch inspection of three anonymized graph bundles confirms these contamination risks in production-shaped graphs `[measured]`:

| Metric | Bundle 1 (Shared) | Bundle 2 (Shared) | Bundle 3 (Personal) | Baseline Risk |
| :--- | ---: | ---: | ---: | :--- |
| Entities (`entities`) | 329 | 493 | 3,376 | No worldview field on graph export |
| Relations (`relations`) | 532 | 834 | 5,416 | High cross-domain edge compression |
| Documents (`documents`) | 63 | 81 | 487 | Mixed source types in shared and personal graphs |
| `knowledge_type` in manifest or DB | 0 | 0 | 0 | Bundles cannot verify worldview isolation |
| Game-wiki adapter documents | — | 72.8% (59/81) | — | Fictional game-wiki mixed with `web`, `youtube`, `pdf`, `xcom` |
| `related_to` catch-all share | 26.9% (143) | 19.9% (166) | 8.3% (451) | Narrative entities forced into tech-skewed types |
| Anomalous `Person -> Tool` `part_of` | 20 | 24 | — | Narrative roles compressed into `Tool` and `Person` |
| `same_as` / authority IDs in `entities.props` | 0 | 0 | 0 | 100% `{}` props; zero legacy `same_as` migration conflict |

Key empirical conclusions `[measured]`:

- Bundle 2 mixes 72.8% game-wiki sources with general `web`, `youtube`, `pdf`, and `xcom` sources inside one knowledge base.
- All three bundles have zero `same_as` or authority identifiers (`wd:`, `isbn:`, `orcid:`) in `entities.props`. Thus Phase 1 introduces clean `same_as` and `based_on` separation with zero legacy key conflicts.

---

## 2. Worldview Boundary and Mixed-KB Rule

Every knowledge base operates under an effective worldview of either `real` or `fictional`. `[decision]`

### 2.1 Classification Rules

1. **Pure `real` worldview**: A knowledge base holds effective worldview `real` ONLY when every document and entity describes real-world subjects without fictional canon. `[decision]`
2. **Pure `fictional` worldview**: A shared knowledge base created with `knowledge_type = 'fictional'` holds effective worldview `fictional`. `[code]`, `[decision]`
3. **Mixed-KB Governance Rule**: Systems MUST govern any knowledge base that mixes real-world content and fictional content as `fictional`. `[decision]`
4. **Irreversibility by default**: Once a knowledge base holds fictional or mixed content, the system keeps its effective worldview as `fictional`. Only an administrator override (Section 3.3) changes it back to `real`. `[proposal]`

### 2.2 Reconciling Personal Knowledge Bases (`CT18` Amendment)

Under `CT18`, a personal knowledge base keeps `knowledge_bases.knowledge_type IS NULL` because one personal knowledge base stores all user ingests (`[code]`).
However, `src/claire/store/themes.py` and `src/claire/collaboration/theme_judgement.py` unconditionally treat personal knowledge bases as `"real"`. That assumption leaks fictional personal documents into `"real"` themes and `"real"` shared knowledge bases.

Phase 1 reconciles `CT18` with `knowledge_bases.effective_knowledge_type` (`'real'` | `'fictional'`) and `documents.worldview_hint` (`'real'` | `'fictional'` | `'mixed'` | `NULL`) `[proposal]`:

1. Keep `knowledge_bases.knowledge_type` `NULL` for personal knowledge bases and `NOT NULL` (`'real'` | `'fictional'`) for shared knowledge bases (`CT12`, `CT18`).
2. Store `effective_knowledge_type` (`'real'` or `'fictional'`) on every row in `knowledge_bases`:
   - For a shared knowledge base, `effective_knowledge_type` MUST equal `knowledge_type` at creation.
   - For an empty personal knowledge base, `effective_knowledge_type` initializes to `'real'`. It flips deterministically to `'fictional'` when any visible document carries `worldview_hint IN ('fictional', 'mixed')` OR matches a `fictional` theme in `kb_document_matches` above `document_match_threshold`.
3. Update `themes.py::add_theme_member`, `themes.py::knowledge_type_for_themes`, and `theme_judgement.py::_knowledge_bases` to read `effective_knowledge_type` instead of hardcoding `"real"` for `is_personal = 1`.
4. **Document-level routing from mixed personal knowledge bases**:
   - A personal knowledge base with `effective_knowledge_type = 'fictional'` MAY still hold individual `real` documents alongside `fictional` documents.
   - When a user contributes one document `D` from personal knowledge base `P` to a `real` shared knowledge base `K`:
     - If `D.worldview_hint IN ('fictional', 'mixed')` OR `kb_document_matches` classifies `D` as `fictional`, the firewall MUST block `D -> K`.
     - If `P.effective_knowledge_type = 'fictional'` and `D.worldview_hint IS NULL`, the firewall MUST fail closed (`C1`). It blocks `D -> K` until the user verifies `D` as `real` or routes it to a `fictional` KB.
     - For whole-KB actions (theme attachment of `P` or bulk curation from `P`), the system MUST read `P.effective_knowledge_type`. A mixed (`'fictional'`) personal knowledge base attaches ONLY to `fictional` themes and CANNOT supply curations to `real` shared knowledge bases.
5. **Read-only cross-layer Mention bridges (`DESIGN-CROSS-LAYER-BRIDGE-20261206`)**:
   - When a document carries explicit `worldview_hint = 'real'` (for example, a real-world industry interview about a fictional work) and links to a `fictional` theme solely through non-copying Mention bridges (`about_work` or `discusses_fictional` in [`CROSS_LAYER_WORLDVIEW_BRIDGE_AND_25D_VISUALIZATION_DESIGN.md`](CROSS_LAYER_WORLDVIEW_BRIDGE_AND_25D_VISUALIZATION_DESIGN.md) §4.3), `effective_knowledge_type` stays `'real'`. `[proposal]`

---

## 3. Unidirectional `real -> fictional` Firewall

Knowledge may flow from `real` to `fictional` because fictional works often reference real places, dates, or historical figures. Knowledge MUST NOT flow from `fictional` or mixed sources into `real` targets. `[decision]`

### 3.1 Allowed and Blocked Transitions

| Source Worldview | Target Worldview | System Action | HTTP / Error Code |
| :--- | :--- | :--- | :--- |
| `real` | `real` | Allowed | `200` / `201` |
| `fictional` | `fictional` | Allowed | `200` / `201` |
| `real` | `fictional` | Allowed (`real -> fictional`) | `200` / `201` |
| `fictional` (or mixed) | `real` | **Blocked by system** | `403 worldview_firewall_blocked` or `409 worldview_override_required` |

Error contract (`AR4`, `C1`, `PRINCIPLES.md`):

- On `/api/v1/*` endpoints, return `403` with code `worldview_firewall_blocked` when a non-admin caller attempts a `fictional -> real` transfer or transition. Include `details: {"source_worldview": "fictional", "target_worldview": "real", "operation": "<op>"}` and `request_id`. `[proposal]`
- On explicit `PATCH` conflict-state transitions (`fictional -> real`), return `403 worldview_firewall_blocked` to non-admin callers. Return `409 worldview_override_required` to admin callers who omit `worldview_override=true` or `reason`. `[proposal]`

### 3.2 Enforcement Points Across All Subsystems

Every write and cross-KB transfer path MUST call one deterministic helper `check_worldview_firewall(source_worldview, target_worldview, *, allow_override=False)` in new module `src/claire/collaboration/worldview.py` (`PRINCIPLES.md` A2) `[proposal]`:

| Subsystem | Code Touchpoint (`file::Symbol`) | Enforcement Rule |
| :--- | :--- | :--- |
| **KB Settings Update** | `src/claire/store/knowledge_base.py::KnowledgeBaseManager.update_kb`, `src/claire/api/server.py::kb_settings_route`, `src/claire/api/v1/kbs.py::update_kb` | Allow `real -> fictional` (recompute themes, set `effective_knowledge_type = 'fictional'`). Block `fictional -> real` unless the admin exception (Section 3.3) passes. |
| **Direct Contribution** | `src/claire/collaboration/contributions.py::contribute_direct`, `src/claire/api/v1/collaboration.py::create_contribution` | Check effective worldview of the source document/KB against the target shared KB. Block `fictional -> real` with `403 worldview_firewall_blocked`. |
| **Theme Submission** | `src/claire/collaboration/contributions.py::submit_to_themes` | Validate `theme_id` (`themes.knowledge_type`) and explicit `remote_kb_id` (`kf_remote_knowledge_bases.knowledge_type`). Skip or reject `fictional -> real` targets with reason `wrong_knowledge_type`. |
| **Curation (Local & Remote)** | `src/claire/collaboration/contributions.py::curation_source`, `curate`, `curate_remote` | Allow `real -> fictional` curation across compatible themes or admin-approved sources. Block `fictional -> real` curation regardless of theme membership. |
| **Automatic Contribution** | `src/claire/collaboration/auto_contribution.py::targets`, `candidates`, `run_account`, `run_all` | Exclude any `real` local or remote target KB when the candidate document or personal KB is `fictional`/mixed. Never auto-submit `fictional -> real`. |
| **Fork** | `src/claire/collaboration/contributions.py::fork_copy`, `src/claire/api/server.py::kb_forks_route` | Add optional `knowledge_type` on fork creation (`real -> real`, `fictional -> fictional`, `real -> fictional`). Block `fictional -> real` with `403 worldview_firewall_blocked`. |
| **Federation Outbound & Inbound** | `src/claire/federation/knowledge/offers.py::send`, `handlers.py::offer_contribution`, `handlers.py::update_knowledge_base`, `remote_kbs.py::_store`, `remote_documents.py::sources_of`, `remote_documents.py::_record_document` | Include `claire:knowledgeType` on outbound `Offer` payloads when known. Reject inbound `fictional -> real` `Offer` with `Reject(reason="wrong_knowledge_type")`. When `remote_kbs._store` sees a remote KB flip `fictional -> real`, set `firewall_blocked = 1` and detach it from local `real` themes. |
| **Agent MCP Contribution** | `src/claire/api/mcp_tools.py::contrib_candidates`, `contrib_submit` (closures inside `build_mcp_app`; optional M2 extraction to top-level helpers) | Exclude `real` shared and remote KBs when document worldview is `fictional`/mixed. Reject explicit `fictional -> real` `contrib_submit` calls with `worldview_firewall_blocked`. |

### 3.3 Admin-Only Exception Workflow and Dual Audit

Only a server administrator may override a `fictional -> real` block, such as rescuing a misclassified shared knowledge base `[decision]`.

Mandatory preconditions (`C1`, `B1`) `[proposal]`:

1. **Server Role Gate**: Verify `principal.server_role == "admin"` (`src/claire/api/principal.py::Principal`). Return `403 worldview_firewall_admin_only` to non-admin moderators and members.
2. **Recent Cookie Step-Up Auth**: Call `require_recent_auth(principal)` (`src/claire/api/accounts_routes/common.py`) or `step_up_response(principal)` (`src/claire/api/security.py`).
   - Non-cookie channels (`bearer`, `none`) fail with `403 {"error": "step_up_requires_session"}`.
   - Cookie sessions older than `src/claire/api/principal.py::STEP_UP_WINDOW_SECONDS` (`900` seconds) fail with `401 {"error": "reauth_required", "reauth": "/api/auth/reauth"}`.
3. **Explicit Reason**: Require a non-empty `reason` string (`1 <= len(reason.strip()) <= 500`). Reject missing or blank reasons with `422 reason_required`.
4. **Explicit Override Flag or Endpoint**: Require `worldview_override=true` on `PATCH /api/v1/kbs/{kb}` (or `POST /api/admin/kb/{number}/worldview-override`). This prevents accidental admin bypasses (`C1`).
5. **Dual Immutable Audit**:
   - In `auth.db`: call `src/claire/store/auth_db.py::record_admin_audit` with `action="kb_worldview_override"` and `detail={"kb_id": kb_id, "from_worldview": ..., "to_worldview": ..., "operation": ..., "reason": reason}`. Omit any `"username"` key per `auth_db._reject_username_keys`.
   - In `claire.db`: call `src/claire/store/kb_collab.py::log_moderation` (`action="worldview_override"`) AND insert one immutable row into `kb_worldview_overrides` (Section 6.1).

---

## 4. `same_as` vs `based_on` Identity Separation

External authority identifiers (`wd:`, `isbn:`, `orcid:`) denote real-world entity identity. Merging fictional entities with real-world entities corrupts both graphs. `[decision]`

### 4.1 Resolution and Storage Semantics

1. **Real knowledge bases (`effective_knowledge_type == "real"`)**:
   - Authority IDs matching `src/claire/collaboration/contributions.py::AUTHORITY_ID_FORMS` (`wd:Q...`, `isbn:...`, `orcid:...`) remain identity keys in `entities.props["same_as"]`.
   - `contributions.py::_entity_with_authority_id` may merge an incoming entity into an existing entity sharing the same `same_as` identifier. `[code]`, `[decision]`
2. **Fictional or mixed knowledge bases (`effective_knowledge_type == "fictional"`)**:
   - Authority IDs MUST NOT populate `entities.props["same_as"]`.
   - `contributions.py::_entity_with_authority_id` MUST disable `same_as` lookup and MUST NOT merge entities by real-world authority IDs.
   - Store inspiration or reference authority IDs exclusively in `entities.props["based_on"]` (capped at `AUTHORITY_IDS_MAX = 10` validated strings). `[decision]`
   - In `src/claire/extract/resolver.py::resolve_or_create`, `based_on` IDs MUST NOT raise merge similarity or bypass `passes_hard_invariants`.

### 4.2 Synthetic Example (`갑`)

Consider a fictional character `갑` modeled on a real historical figure (`wd:Q999999`), extracted from `https://example.com/fiction/chronicle-gap` alongside a real biography `https://example.com/history/figure-bio`:

- In a **`real`** knowledge base: the historical figure stores `entities.props = {"same_as": ["wd:Q999999"]}`. Another real document citing `wd:Q999999` merges into that historical entity.
- In a **`fictional`** knowledge base: character `갑` stores `entities.props = {"based_on": ["wd:Q999999"]}` without `same_as`. Even when the real biography enters the fictional KB (`real -> fictional`), `갑` and the historical figure stay distinct unless an explicit `derived_from` relation links them.

### 4.3 Federation Wire Contract (`CLAIRE_CONTEXT_V3`)

In `src/claire/federation/knowledge/vocabulary.py`:

- Keep `CLAIRE_CONTEXT` (`https://w3id.org/claire-bible/ns/v1`) and `CLAIRE_CONTEXT_V2` (`https://w3id.org/claire-bible/ns/v2`) immutable (`[code]`, `KNOWLEDGE_FEDERATION_DESIGN.md` `KD9`).
- Introduce `CLAIRE_CONTEXT_V3 = "https://w3id.org/claire-bible/ns/v3"` (`WIRE_CONTEXT_V3 = (AS2_CONTEXT, CLAIRE_CONTEXT_V3)`, local path `/ns/v3`) `[proposal]`:
  - Add `claire:basedOn` mapped to `basedOn` (array of validated authority IDs, max `MAX_SAME_AS = 16`, max item length `MAX_SAME_AS_LENGTH = 100`).
  - Extend sealed `_ENTITY_KEYS` to allow `"basedOn"` alongside `"sameAs"`.
  - Update `_check_context` to accept `WIRE_CONTEXT`, `WIRE_CONTEXT_V2`, and `WIRE_CONTEXT_V3`, returning the detected context version (`"v1"`, `"v2"`, or `"v3"`).
- **Conditional `WIRE_CONTEXT_V3` emission (`v1`/`v2` peer compatibility)**:
  - Senders emit `WIRE_CONTEXT` (`v1`) or `WIRE_CONTEXT_V2` (`v2`) whenever a payload omits all `v3` terms (`basedOn`, `validFrom`, `validTo`, `fact`). Existing `v1`/`v2` peers never fail with `missing_context` on legacy payloads.
  - Senders emit `WIRE_CONTEXT_V3` whenever an entity includes `basedOn` or a relation includes `validFrom`, `validTo`, or `fact`.
- **Context-version and worldview validation**:
  - Thread the outer `@context` version and container `knowledge_type` into `_check_extraction(obj, path, *, context_version, knowledge_type)` and into `update_knowledge_base`, `update_document`, and `Offer` handlers.
  - Under `v1` or `v2`, `_check_extraction` rejects `v3` keys (`basedOn`, `validFrom`, `validTo`, `fact`) with `ContractError("unknown_field", ...)`.
  - Add `"fictional_same_as_forbidden"` to `vocabulary.ERROR_CODES`. When container `knowledge_type == "fictional"`, `_check_extraction` rejects any entity carrying `"sameAs"` with `ContractError("fictional_same_as_forbidden", ...)`.
  - `claire:Contribution` MAY carry optional `claire:knowledgeType` (optional for `v1`/`v2` compatibility). Handlers check `claire:knowledgeType` when present and fall back to the source actor's `kf_remote_knowledge_bases.knowledge_type`.
  - On inbound merge (`src/claire/collaboration/contributions.py`), `sameAs` triggers `_entity_with_authority_id` ONLY when target `effective_knowledge_type == "real"`. `basedOn` populates `entities.props["based_on"]` without merging.

---

## 5. Cross-Pipeline Contamination Controls

### 5.1 Extraction and Judge Prompts (`extract-v9 -> extract-v10`)

Bump `PROMPT_VERSION` in `src/claire/extract/prompts.py` from `"extract-v9"` to `"extract-v10"`. Parameterize prompt builders by `worldview: Literal["real", "fictional"] = "real"` `[proposal]`:

1. **`_SYS(worldview)`**:
   - Generalize domain guidance when `worldview == "fictional"` so narrative, game, and literary entities do not get forced into software types.
   - Add an explicit fictional rule: extract only statements grounded in the source document or fictional canon, and never backfill from external real-world memory.
2. **`judge_relationship_prompt(rc, *, worldview="real")`**:
   - Baseline (`[code]`): instructs the model to judge `"based on established real-world facts or the provided context"`.
   - When `worldview == "real"`: retain `"based on established real-world facts or the provided context"`.
   - When `worldview == "fictional"`: **MUST remove** `"established real-world facts"` and instruct: `"Decide if there is a DIRECT, CANONICAL, and MEANINGFUL relationship between Entity A and Entity B strictly within the provided fictional context and observations. Do NOT import real-world facts or real-world biographies unless explicitly stated in the context."`
3. **`judge_same_entity_prompt(mc, *, worldview="real")`**:
   - When `worldview == "fictional"`, instruct the model that a fictional character modeled on a real person (`갑` vs the figure) is `DIFFERENT`. Allow `SAME` only when the context treats them as one character in the same work.
4. **`research_prompt(query, context, *, worldview="real")` and `judge_gate_prompt(..., *, worldview="real")`**:
   - When `worldview == "fictional"`, restrict claims to documented lore of the fictional work and reject real-world homonyms.

### 5.2 Contextual Research Web-Grounding Guard (`src/claire/retrieval/research.py`)

`contextual_research` currently invokes `provider.research` (`google_search` grounding in `src/claire/extract/gemini_provider.py`) and ingests passing reports into `settings.kb_id` (`[code]`).

Phase 1 adds a deterministic worldview guard in `contextual_research` `[proposal]`:

1. Resolve `worldview = effective_worldview(conn, settings.kb_id)` before calling `provider.research`.
2. When `worldview == "fictional"`:
   - Pass `worldview="fictional"` to `provider.research` and `provider.judge_gate`.
   - Require `judge_gate` to return `worldview_aligned: bool` (`true` only when the report describes the fictional subject rather than real-world facts).
   - **Fail closed (`C1`, `C2`)**: if `worldview_aligned` is `false` or omitted, or if the caller did not set `allow_fictional_web_ingest=True`, return preview mode (`added=False`, `verdict="held_fictional_web_grounding"`). Never auto-ingest unconfirmed web reports into a fictional graph.

### 5.3 Client Extraction, API v1, and MCP Contracts (`C4` Sealed)

Preserve `ConfigDict(extra="forbid", strict=True)` (`C4`) across all schemas `[decision]`:

1. **`src/claire/ingest/client_extraction.py`**:
   - Add optional `based_on: list[str] = Field(default_factory=list)` (validated against `AUTHORITY_ID_FORMS`, max 10) on `ClientExtractedEntity`. *(Revised 2026-12-11, [`EXTRACTION_PATH_PARITY_DESIGN.md`](EXTRACTION_PATH_PARITY_DESIGN.md) Section 11.1, owner decision `PO1` (a): the agent payload `agent-extract-v2` no longer has `based_on`; a stored `entities.props["based_on"]` stays, and `same_as` is still stripped in a non-`real` worldview.)*
   - Extend `get_extraction_spec(kb_worldview: Literal["real", "fictional"] = "real")` to return worldview-scoped prompt rules (`prompts.extract_system_prompt`, `prompts.render_detail_prompt`) and `"worldview": kb_worldview` inside the `ontology` dictionary.
   - In `submit_client_extraction` (`extract_submit`), enforce the target KB's `effective_knowledge_type`: reject real-world `same_as` merges when `fictional` and store `based_on` in `entities.props["based_on"]`. *(Revised 2026-12-11, `PO1` (a): the `same_as` rejection stays; the payload gives no `based_on` to store.)*
2. **`src/claire/api/v1/schemas.py` & `src/claire/api/mcp_tools.py`**:
   - Place `"worldview": Literal["real", "fictional"]` inside `ExtractionSpecResponse.ontology` (`src/claire/api/v1/schemas.py::ExtractionSpecResponse`, `SealedModel`), preserving `ExtractionSpecResponse`'s top-level sealed fields across `D1`, `D5`, `D6`, and `D7`.
   - Add `effective_knowledge_type: Literal["real", "fictional"]` to `KnowledgeBaseSummary` (`GET /api/v1/kbs`, `GET /api/v1/kbs/{kb}`).
   - Add optional `reason: str | None = None` and `worldview_override: bool = False` to `UpdateKnowledgeBaseRequest` (`PATCH /api/v1/kbs/{kb}`).
   - Add optional `kb` / `worldview` query parameters on `GET /api/v1/extraction/spec` and MCP `extract_spec` so client extractors fetch exact `real` or `fictional` prompts.
   - Add `effective_knowledge_type` to `kb_list()` and `kb_overview()` MCP responses.

### 5.4 Graph Bundle Export (`GRAPH_BUNDLE_FORMAT_VERSION = 4 -> 5`)

Update `src/claire/ops/graph_bundle.py` (`[code]`) `[proposal]`:

1. Bump `GRAPH_BUNDLE_FORMAT_VERSION = 5`.
2. Include `"knowledge_type"` (`"real"` | `"fictional"` | `None`) and `"effective_knowledge_type"` (`"real"` | `"fictional"`) in `manifest.json`.
3. Add a `kb_metadata (kb_id, is_personal, knowledge_type, effective_knowledge_type)` table to `graph_export.db` (excluding secrets and PII per `PRINCIPLES.md` `B4`).
4. Keep `import_graph_bundle` backward compatible with format versions `1` through `4`. Require explicit target KB selection when `effective_knowledge_type` is absent instead of silently promoting to `real`.

---

## 6. Database Schema, Migration (`SCHEMA_VERSION = 64 -> 65`), and Invariants

### 6.1 Exact DDL Changes (`claire.db` v65)

```sql
-- 1. Effective worldview tracking on knowledge_bases (preserves CT18 NULL on personal knowledge_type)
ALTER TABLE knowledge_bases
    ADD COLUMN effective_knowledge_type TEXT
    CHECK (effective_knowledge_type IN ('real', 'fictional'));
ALTER TABLE knowledge_bases
    ADD COLUMN worldview_updated_at REAL;

-- 2. Optional per-document worldview classification on documents
ALTER TABLE documents
    ADD COLUMN worldview_hint TEXT
    CHECK (worldview_hint IN ('real', 'fictional', 'mixed'));

-- 3. Firewall quarantine flag on federated remote KBs (added after _migrate_v30; do NOT add to remote_kbs.TABLES)
ALTER TABLE kf_remote_knowledge_bases
    ADD COLUMN firewall_blocked INTEGER NOT NULL DEFAULT 0;

-- 4. Immutable audit record for admin-only fictional -> real overrides
CREATE TABLE IF NOT EXISTS kb_worldview_overrides (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kb_id INTEGER NOT NULL REFERENCES knowledge_bases(id) ON DELETE CASCADE,
    actor_account_id INTEGER NOT NULL,
    operation TEXT NOT NULL,                  -- 'update_kb' | 'contribute' | 'curate' | 'fork' | 'federation'
    from_worldview TEXT NOT NULL CHECK (from_worldview IN ('real', 'fictional')),
    to_worldview TEXT NOT NULL CHECK (to_worldview IN ('real', 'fictional')),
    source_kb_id INTEGER,
    document_id TEXT,
    reason TEXT NOT NULL CHECK (length(trim(reason)) BETWEEN 1 AND 500),
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_kb_worldview_overrides_kb
    ON kb_worldview_overrides(kb_id, id);
```

`PRINCIPLES.md` `A4` compliance: all columns and `kb_worldview_overrides` store canonical knowledge-base governance and audit state. Zero telemetry or attempt-log tables enter `claire.db`.

### 6.2 Idempotent Migration (`_migrate_v65_worldview_isolation`)

Following `PRINCIPLES.md` `A3`:

1. **Preserve `remote_kbs.TABLES` at the `v30` column tuple**: Do NOT add `"firewall_blocked"` to `src/claire/federation/knowledge/remote_kbs.py::TABLES`. At every startup, `src/claire/store/db.py::_migrate_v30_remote_knowledge_bases` runs `_retire_table_of_other_form` against `remote_kbs.TABLES`. Adding `"firewall_blocked"` to `TABLES` would retire live `v64` `kf_remote_knowledge_bases` rows to `kf_remote_knowledge_bases_retired_v30` before `_migrate_v65` runs.
2. Check `PRAGMA table_info(knowledge_bases)` and add `effective_knowledge_type` and `worldview_updated_at` only if absent.
3. Check `PRAGMA table_info(documents)` and add `worldview_hint` only if absent.
4. Check `PRAGMA table_info(kf_remote_knowledge_bases)` (after `_migrate_v30` runs) and add `firewall_blocked` idempotently in both `_migrate_v65_worldview_isolation` and `remote_kbs.ensure_schema`.
5. Create `kb_worldview_overrides` and `idx_kb_worldview_overrides_kb` with `IF NOT EXISTS`.
6. Backfill `knowledge_bases.effective_knowledge_type` where `NULL`:
   - Shared KBs (`is_personal = 0`): copy `knowledge_type`.
   - Personal KBs (`is_personal = 1`): set `'fictional'` if any visible document has a row in `kb_document_matches` with `knowledge_type = 'fictional'`; otherwise set `'real'`.
7. Record `worldview_updated_at = unixepoch('now')` where `NULL`.

### 6.3 State Transitions and Invariants

- **Invariant W1 (Monotonic Mixed Governance)**: If a personal KB has `effective_knowledge_type = 'fictional'`, adding another `real` document MUST NOT flip `effective_knowledge_type` back to `'real'`. Only an audited admin override (Section 3.3) or purging all fictional documents with explicit recomputation restores `'real'`.
- **Invariant W2 (Firewall Symmetry Prohibition)**: No non-admin route, MCP tool, automatic rule, or federation handler may complete a `fictional -> real` transfer.
- **Invariant W3 (Authority Isolation)**: In any KB with `effective_knowledge_type = 'fictional'`, `entities.props` MUST NOT store `"same_as"`, and `same_as` lookups MUST return `None`.
- **Invariant W4 (Context Immutability)**: `CLAIRE_CONTEXT` (`v1`) and `CLAIRE_CONTEXT_V2` (`v2`) payloads MUST NOT change; `claire:basedOn` MUST travel under `WIRE_CONTEXT_V3`.

---

## 7. Staged Rollout Order

| Stage | Scope | Verification Gate |
| :--- | :--- | :--- |
| **`P1-1` Schema & Worldview Core** | `_migrate_v65_worldview_isolation`, `src/claire/collaboration/worldview.py`, `effective_knowledge_type` recompute, `themes.py` & `theme_judgement.py` update | Idempotent v64 -> v65 migration test (with `remote_kbs` rows preserved); personal mixed-KB classification unit test |
| **`P1-2` Unidirectional Firewall & Admin Override** | `update_kb`, `contribute_direct`, `submit_to_themes`, `curate`, `fork_copy`, `auto_contribution`, step-up + dual audit (`auth_db` + `kb_worldview_overrides`) | Matrix unit tests for all 4 directions (`real<->real`, `real->fictional`, `fictional->real` 403/409); admin step-up & audit tests |
| **`P1-3` Identity Separation & Federation `v3`** | `contributions.py` `based_on` vs `same_as`, `resolver.py`, `vocabulary.py` `CLAIRE_CONTEXT_V3` (`claire:basedOn`, conditional `v1`/`v2` emit, `fictional_same_as_forbidden`), `offers`/`handlers`/`remote_kbs`/`remote_documents` firewall | Synthetic `갑` non-merge test; JSON-LD `v1`/`v2`/`v3` contract tests; federation `Reject(wrong_knowledge_type)` test |
| **`P1-4` Prompts, Research Guard, API/MCP & Bundle v5** | `prompts.py` (`extract-v10`), `research.py` web guard, `client_extraction.py`, `api/v1/`, `mcp_tools.py`, `graph_bundle.py` (`v5`) | Prompt snapshot tests (no `"established real-world facts"` in fictional); sealed `C4` schema tests; bundle v5 round-trip + v4 import test |
| **`P1-5` Docs Sync & E2E** | Sync `docs/implementation/` (`SCHEMA_VERSIONING.md`, `THEMES.md`, `EXTRACTION.md`, `KNOWLEDGE_FEDERATION.md`, `API_AND_MCP_GUIDE.md`, `openapi.yaml`); Playwright/API E2E | `tests/test_docs_consistency.py`, full `scripts/ci.sh`, E2E worldview firewall test |
