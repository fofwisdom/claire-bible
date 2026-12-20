# Worldview Integrity, Human Curation UX, and Wikidata Authority Verification

- **Document Identifier**: `DESIGN-WORLDVIEW-INTEGRITY-CURATION-20261214`
- **Status**: Implemented (`claire.db` `v88`, `extract-v16`, `worldview-judge-v2`, `agent-extract-v4`; verified against `HEAD e4aa3d10`, `SCHEMA_VERSION = 95`): `worldview_source`, `worldview_disputed`, `src/claire/collaboration/worldview.py::set_entity_worldview` and `set_proposition_worldview`, `PATCH .../worldview`, `src/claire/ontology/wikidata.py::export_quickstatements` (`GET .../wikidata-export`), and `src/claire/collaboration/reputation.py::Reputation.worldview_rejections`. Supersedes `AD9` of [`KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md`](KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md).
- **Implementation**: [`EXTRACTION.md`](../implementation/EXTRACTION.md) (§10), [`THEMES.md`](../implementation/THEMES.md), [`API_HTTP_CONTRACT.md`](../implementation/API_HTTP_CONTRACT.md), [`API_AND_MCP_GUIDE.md`](../implementation/API_AND_MCP_GUIDE.md), [`SCHEMA_VERSIONING.md`](../implementation/SCHEMA_VERSIONING.md) (`v88`), [`COMMANDS.md`](../implementation/COMMANDS.md), [`WEBUI.md`](../implementation/WEBUI.md).
- **Date**: 2026-12-14
- **Principles**: [`PRINCIPLES.md`](../PRINCIPLES.md) (`A1`–`A4`, `B1`–`B4`, `C1`–`C4`, `F1`–`F3`, `G1`–`G2`) and [`GOALS.md`](../GOALS.md).
- **Related Documents**:
  - [`KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md`](KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md) (`OD1`–`OD6`, `U1`–`U10`, `I1`–`I3`, Section 8–14)
  - [`CROSS_LAYER_WORLDVIEW_BRIDGE_AND_25D_VISUALIZATION_DESIGN.md`](CROSS_LAYER_WORLDVIEW_BRIDGE_AND_25D_VISUALIZATION_DESIGN.md) (`CB1`–`CB10`, `L1`–`L7`, Mention vs. Use boundary)
  - [`SHARED_KNOWLEDGE_BASES_AND_THEMES_DESIGN.md`](SHARED_KNOWLEDGE_BASES_AND_THEMES_DESIGN.md) (`CT18` stewardship reputation)
  - [`KNOWLEDGE_FEDERATION_DESIGN.md`](KNOWLEDGE_FEDERATION_DESIGN.md) (`WIRE_CONTEXT_V3`, `KS4`, `KS5`)
  - [`EXTRACTION_PATH_PARITY_DESIGN.md`](EXTRACTION_PATH_PARITY_DESIGN.md) (`agent-extract-v4` parity)
  - [`KNOWLEDGE_CLASSIFICATION_IDEAS.md`](../ideas/KNOWLEDGE_CLASSIFICATION_IDEAS.md) (promoted items: manual unit correction, narrative-work inference guard, dispute visibility)

Evidence tags follow [`PRINCIPLES.md`](../PRINCIPLES.md) `F1`: `[code]` (verified in current repository baseline), `[decision]` (settled architecture constraint), `[proposal]` (target v88 design).

---

## 1. Problem Statement and Cost-Zero Design Constraint

[`KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md`](KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md) moved worldview classification from whole documents and personal knowledge bases down to individual entities and propositions (`OD1`–`OD5`, schema `v85`–`v86`) `[code]`. Operational analysis of that baseline identifies six integrity and UX gaps `[proposal]`:

1. **No sticky manual unit correction (`AD9` gap)**: Users and shared-KB moderators cannot fix a misclassified entity or proposition with one click; the only remedy is full document regeneration, and a subsequent `worldview-judge` or re-extraction run has no provenance flag (`worldview_source`) to preserve human corrections `[code]`.
2. **Asymmetric `U5` mixed derivation**: `mixed_entity_ids` in `src/claire/collaboration/worldview.py` currently checks only `propositions.subject_entity_id`, missing `real` entities (for example `London` or a historical figure) referenced exclusively as `object_entity_id` in a `fictional` relation proposition `[code]`.
3. **Hidden cross-document worldview disputes (`U7`)**: When one document states a proposition as `real` and another states it as `fictional`, `sync_proposition_worldview` collapses the summary to `'real'` (`U7`), leaving no `worldview_disputed` indicator for UI or QA consumers `[code]`.
4. **Unscoped fictional transitive inference**: `src/claire/store/inference.py` derives transitive chains across `fictional` premises without checking whether endpoints belong to disjoint narrative works (`appears_in`), risking cross-universe inference leaks when multiple fictions live in one personal KB `[code]`.
5. **Prose leakage across projection and uncalibrated `wrong_knowledge_type` penalties**: `project_extraction_for_real` strips `fictional` statements from structured JSON, but `documents.summary` and `documents.detail` remain verbatim prose that can leak fictional narrative into a `real` shared KB without forcing moderator review; meanwhile `reputation.py` treats `wrong_knowledge_type` rejections identically to generic rejections `[code]`.
6. **Weak extraction framing and no free authority quick-check**: `extract-v15` and `worldview-judge-v1` lack explicit referential/diegetic framing for unverified real-world claims and illustrative technical placeholders (`Alice & Bob`), and users have no opt-in read-only authority check or QuickStatements export `[code]`.

**Zero-Extra-Cost Constraint `[decision]`**: This design explicitly forbids high-cost external APIs (no Gemini Search Grounding, no paid Gemini Decisions tier, no Vertex/Google Enterprise Knowledge Graph). All improvements build strictly on existing extraction/judgement LLM prompts, deterministic SQLite/Python invariants, human/moderator curation, weighted stewardship reputation, and an optional, opt-in, rate-limited client/server helper over Wikidata's free public API (`https://www.wikidata.org/w/api.php`) plus offline QuickStatements v1 export.

---

## 2. End-to-End Worldview Data Graph and State Lifecycle

### 2.1 End-to-End Data Flow (`flowchart TD`)

```mermaid
flowchart TD
    RAW["Raw Document (documents.raw_text, title, url)"] --> EXT["Extract (extract-v16 / agent-extract-v4) or Judge (worldview-judge-v2 + context windows)"]
    EXT --> RES["Resolve Entities (I1 hard partition real vs fictional; I2 no same_as on fictional)"]
    RES --> STORE["Store v88 (entities, propositions, proposition_evidence, relations + worldview_source + worldview_disputed)"]
    STORE --> CURATE["Human Curation PATCH API (worldview_source='human_curated', sticky override, I2 strip same_as)"]
    CURATE --> STORE
    STORE --> INFER["Infer (symmetry mirror + appears_in work-scoped transitive guard)"]
    INFER --> VIEWS["Derived Views (symmetric U5 mixed_entity_ids subj+obj; U7 worldview_disputed)"]
    VIEWS --> PROJ["Project Personal -> real Shared KB (project_extraction_for_real + projected_from_mixed + text review gate)"]
    PROJ --> MOD["Moderation & Strengthened Reputation (projection-review badge, wrong_knowledge_type weight 2.0, strikes 2/4)"]
    MOD --> FED["Federation Wire (WIRE_CONTEXT_V3 preserved, _entity_authority_maps strips sameAs on fictional)"]
    VIEWS --> QAUI["QA & UI (badges 현실/허구/혼합/충돌, [fiction] + [worldview disputed] context, opt-in Wikidata)"]
    STORE --> WIKI["Wikidata Export (real entities with wd:Q... -> QuickStatements v1 + S854/S813)"]
```

### 2.2 Unit Worldview and Provenance State Machine (`stateDiagram-v2`)

```mermaid
stateDiagram-v2
    [*] --> Unjudged : Legacy extraction or unjudged unit (worldview=NULL, worldview_source=NULL)
    [*] --> Extracted : New ingest via extract-v16 / agent-extract-v4 (worldview_source='extracted')

    Unjudged --> LlmJudged : worldview-judge-v2 commits (worldview_source='llm_judged')
    Unjudged --> HumanCurated : Owner/Moderator PATCH worldview (worldview_source='human_curated')
    Unjudged --> Extracted : Document regenerated with extract-v16

    Extracted --> Disputed : Conflicting proposition_evidence real + fictional (U7 real, worldview_disputed=1)
    LlmJudged --> Disputed : Conflicting proposition_evidence real + fictional (U7 real, worldview_disputed=1)

    Extracted --> HumanCurated : 1-click PATCH worldview (worldview_source='human_curated', worldview_disputed=0)
    LlmJudged --> HumanCurated : 1-click PATCH worldview (worldview_source='human_curated', worldview_disputed=0)
    Disputed --> HumanCurated : Moderator/Owner resolves dispute (worldview_source='human_curated', worldview_disputed=0)

    HumanCurated --> HumanCurated : Sticky guard skips sync_proposition_worldview, extraction_store, and worldview_judgement overwrites
```

### 2.3 Data Graph Invariants (`WI1`–`WI10`)

Every edge in the data graph is enforced by a deterministic Python/SQLite guard (`PRINCIPLES.md` `A2`, `C1`) and verified by dedicated test suites `[proposal]`:

| ID | Graph Edge / Boundary | Invariant Statement | Deterministic Guard (`module::symbol`) | Test Coverage |
| :--- | :--- | :--- | :--- | :--- |
| `WI1` | `Extract -> Store` | `extract-v16` and `worldview-judge-v2` preserve `agent-extract-v4` payload shape; every newly ingested unit carries `'real'` or `'fictional'` (never `'mixed'`, no silent `U10` fallback), and writers record `worldview_source` (`'extracted'` or `'llm_judged'`) without overwriting `'human_curated'`. | `src/claire/extract/prompts.py::PROMPT_VERSION`, `src/claire/extract/prompts.py::WORLDVIEW_JUDGE_PROMPT_VERSION`, `src/claire/ingest/client_extraction.py::CLIENT_EXTRACTION_SCHEMA_VERSION`, `src/claire/ingest/extraction_store.py`, `src/claire/ingest/worldview_judgement.py` | `tests/test_extraction_path_parity.py`, `tests/test_schema_v88_worldview_curation.py`, `tests/test_worldview_judgement.py` |
| `WI2` | `Resolve & Authority` | `real` and `fictional` entities never merge (`I1`); any entity whose effective worldview is `'fictional'` never retains `same_as` (`I2`), moving existing valid authority IDs into `based_on` upon curation or wire emission. | `src/claire/collaboration/worldview.py::merged_entity_worldview`, `src/claire/collaboration/worldview.py::set_entity_worldview`, `src/claire/federation/knowledge/actors.py::_entity_authority_maps` | `tests/test_worldview_core.py`, `tests/test_worldview_data_graph_invariants.py`, `tests/test_worldview_collaboration_federation.py` |
| `WI3` | `Human Curation -> Store` | `set_entity_worldview` and `set_proposition_worldview` stamp `worldview_source = 'human_curated'` (clearing `worldview_disputed = 0` on propositions), sync `proposition_evidence`, `relations.worldview`, symmetric mirrors, stored `extractions` JSON, contradiction tags, `layer_bridges.on_worldview_changed`, and `kb_moderation_log` (for shared KBs). Neither `sync_proposition_worldview`, `extraction_store`, nor `worldview_judgement` may overwrite `'human_curated'`. | `src/claire/collaboration/worldview.py::set_entity_worldview`, `src/claire/collaboration/worldview.py::set_proposition_worldview`, `src/claire/store/db.py::sync_proposition_worldview` | `tests/test_schema_v88_worldview_curation.py`, `tests/test_worldview_data_graph_invariants.py` |
| `WI4` | `Store -> Derived Dispute` | When a proposition not marked `human_curated` has at least one `'real'` row AND at least one `'fictional'` row in `proposition_evidence`, `sync_proposition_worldview` preserves `U7` (`propositions.worldview = 'real'`) and sets `propositions.worldview_disputed = 1`. | `src/claire/store/db.py::sync_proposition_worldview` | `tests/test_schema_v88_worldview_curation.py`, `tests/test_worldview_data_graph_invariants.py` |
| `WI5` | `Store -> Derived Mixed (U5)` | An entity with effective worldview `'real'` is reported as `mixed` when it appears in at least one active `'fictional'` proposition as EITHER `subject_entity_id` OR `object_entity_id`, evaluated via index-backed `EXISTS` clauses (`idx_propositions_kb_subj`, `idx_propositions_kb_obj`). | `src/claire/collaboration/worldview.py::mixed_entity_ids`, `src/claire/collaboration/worldview.py::entity_is_mixed` | `tests/test_worldview_data_graph_invariants.py`, `tests/test_worldview_core.py` |
| `WI6` | `Store -> Infer` | Symmetric inference mirrors the triple's worldview; 2-hop and 3-hop transitive chains whose derived worldview is `'fictional'` are blocked when both endpoints have non-empty `appears_in` work sets (`entity_works`) that are disjoint AND the premise relations share no common source document (`CB5` intra-KB isolation preserved). | `src/claire/store/inference.py` | `tests/test_worldview_data_graph_invariants.py`, `tests/test_tbox_inference_ingest.py` |
| `WI7` | `Store -> Project` | Personal -> `real` shared KB transfers execute `project_extraction_for_real`: unjudged units fail with `worldview_unjudged`, zero kept `real` statements fail with `worldview_no_real_statement`, and `dropped_statements > 0` sets `ProjectionResult.projected_from_mixed = True`. `copy_document` records `meta["worldview_projection"]` (`requires_text_review: True`), and non-reviewer/non-admin direct contributions with `dropped_statements > 0` enter `pending` moderation (`approved = False`). | `src/claire/collaboration/worldview.py::project_extraction_for_real`, `src/claire/collaboration/worldview.py::ProjectionResult`, `src/claire/collaboration/contributions.py::copy_document`, `src/claire/collaboration/contributions.py::transfer_preview` | `tests/test_worldview_core.py`, `tests/test_worldview_collaboration_federation.py`, `tests/test_worldview_data_graph_invariants.py` |
| `WI8` | `Moderation -> Reputation` | `OD5` remains absolute: personal KB composition never affects reputation (`fiction_share` stays removed). Shared KB rejections/removals with `reason = 'wrong_knowledge_type'` increment `Reputation.worldview_rejections`, carry weight `reputation_worldview_penalty_weight` (`2.0`), and trigger strike escalation (`limited` at `2`, `low` at `4`) even below `reputation_min_decisions`. | `src/claire/store/kb_collab.py::decisions_of_account`, `src/claire/store/kb_collab.py::decisions_of_remote_actor`, `src/claire/collaboration/reputation.py::compute`, `src/claire/collaboration/reputation.py::compute_remote`, `src/claire/collaboration/reputation.py::approval_rate`, `src/claire/collaboration/reputation.py::level_of` | `tests/test_reputation.py` |
| `WI9` | `Store/Project -> Federation Wire` | `WIRE_CONTEXT_V3` stays unchanged (no per-unit worldview wire property); outbound personal -> remote `real` articles pass through projection and carry `claire:knowledgeType = 'real'`; `_entity_authority_maps` omits `sameAs` whenever an entity's effective worldview is `'fictional'`, mapping identifiers to `basedOn`. | `src/claire/federation/knowledge/vocabulary.py::WIRE_CONTEXT_V3`, `src/claire/federation/knowledge/actors.py::_entity_authority_maps`, `src/claire/federation/knowledge/actors.py::personal_article` | `tests/test_worldview_collaboration_federation.py` |
| `WI10` | `Store -> QA/UI & Wikidata` | Personal KB QA tags fictional units with `[fiction]` and appends `[worldview disputed]` when `worldview_disputed == 1`; opt-in Wikidata lookup enforces descriptive `User-Agent`, fixed `https://www.wikidata.org/w/api.php` host, HTTP 429 `Retry-After` backoff, and `B2` guard; QuickStatements v1 export accepts only `real` entities with `wd:Q...` IDs (refusing `fictional` per `I2`). | `src/claire/retrieval/query.py`, `src/claire/ontology/wikidata.py::fetch_entity_worldview_hint`, `src/claire/ontology/wikidata.py::classify_wikidata_claims`, `src/claire/ontology/wikidata.py::export_quickstatements` | `tests/test_wikidata_authority.py`, `tests/test_worldview_data_graph_invariants.py` |

---

## 3. User and Moderator Workflows (`flowchart LR`)

```mermaid
flowchart LR
    subgraph FlowA["Flow A: Personal Ingest and Low-Friction Review"]
        A1["Ingest Document (extract-v16)"] --> A2["Entity/Proposition Badges (현실 / 허구 / 혼합 / 충돌)"]
        A2 --> A3["1-Click Correction PATCH worldview -> sticky human_curated"]
        A2 --> A4["Optional Opt-In Wikidata Quick-Check (wbsearchentities + wbgetentities)"]
        A4 --> A5["QuickStatements v1 Export (real + wd:Q... only)"]
    end

    subgraph FlowB["Flow B: Personal to real Shared KB Contribution"]
        B1["Select Document -> transfer_preview"] --> B2{"Refusal?"}
        B2 -- "worldview_unjudged" --> B3["Run worldview-judge-v2 or PATCH units"]
        B2 -- "None" --> B4["Preview kept_statements vs dropped_statements"]
        B4 --> B5{"dropped_statements > 0?"}
        B5 -- "Yes" --> B6["Show requires_text_review Notice (Check summary/detail for fiction leak)"]
        B5 -- "No" --> B7["Confirm Direct/Bulk Contribution"]
        B6 --> B7
        B7 --> B8["copy_document stamps meta.worldview_projection; non-reviewer forced to pending"]
    end

    subgraph FlowC["Flow C: Moderator Review and Reputation Feedback Loop"]
        C1["Moderation Queue Item"] --> C2["Show projection-review Badge + Contributor worldview_rejections"]
        C2 --> C3{"Moderator Action"}
        C3 -- "Fix Unit" --> C4["1-Click Inline PATCH worldview (human_curated + kb_moderation_log)"]
        C3 -- "Reject / Remove" --> C5["Reject with reason=wrong_knowledge_type"]
        C5 --> C6["Weighted Reputation Update (weight=2.0; strikes 2->limited, 4->low)"]
        C6 --> C7["low level -> needs_approval=True, pending limit 5, auto-contrib paused"]
    end
```

### 3.1 Workflow Design Notes

- **Flow A (Personal Ingest & Low-Friction Review)**: Badges (`현실`, `허구`, `혼합`, `충돌`) use monochrome inline `currentColor` icons (`PRINCIPLES.md` `G1`, zero emojis). Correcting any entity or proposition calls `PATCH /api/v1/kbs/{kb}/entities/{entity_id}/worldview` or `PATCH /api/v1/kbs/{kb}/propositions/{proposition_id}/worldview`, returning immediately with updated derived `mixed` / `worldview_disputed` state. Wikidata quick-check is strictly opt-in (default off, triggered only when the user clicks "Check Wikidata").
- **Flow B (Personal -> `real` Shared KB Contribution)**: `transfer_preview` surfaces `kept_statements`, `dropped_statements`, `projected_from_mixed`, and `requires_text_review` before submission. When `dropped_statements > 0`, the UI renders an explicit warning prompting the contributor to review `summary` and `detail` prose because projection only filters structured entities/relations/observations; non-reviewers/non-admins are always routed to `pending` moderation (`WI7`).
- **Flow C (Moderator Review & Reputation Feedback Loop)**: Moderators see a `projection-review` badge on projected contributions (`meta["worldview_projection"]["requires_text_review"] == True`) alongside the contributor's `worldview_rejections` count. Rather than forcing a binary accept/reject when only one or two units were misclassified, moderators can fix the unit inline (`human_curated`, logged as `unit_worldview_set` in `kb_moderation_log`); when a submission genuinely violates the KB's declared knowledge type, rejecting with `wrong_knowledge_type` applies the weighted reputation feedback loop without ever touching personal KB immunity (`OD5`).

---

## 4. Settled Contracts (Schema v88, Prompts, Reputation, and API)

### 4.1 Database Schema (`SCHEMA_VERSION = 87 -> 88`)

`_migrate_v88_worldview_curation_and_dispute(conn)` is idempotent (`PRINCIPLES.md` `A3`) and mirrored in fresh DDL in `src/claire/store/db.py`:

- Add `worldview_source TEXT CHECK (worldview_source IN ('extracted', 'llm_judged', 'human_curated'))` (default `NULL` for legacy uncurated rows) to `entities`, `propositions`, and `proposition_evidence`.
- Add `worldview_disputed INTEGER NOT NULL DEFAULT 0` to `propositions`.
- `sync_proposition_worldview`:
  - Preserves any `propositions` row whose `worldview_source = 'human_curated'` (keeping `worldview_disputed = 0`).
  - Otherwise computes `worldview` using `U7` (`real` if any evidence row is `'real'`, else `'fictional'` if any is `'fictional'`, else `NULL`) and computes `worldview_disputed = CASE WHEN SUM(pe.worldview = 'real') > 0 AND SUM(pe.worldview = 'fictional') > 0 THEN 1 ELSE 0 END` across `proposition_evidence`.
- `src/claire/ingest/extraction_store.py` stamps `worldview_source = 'extracted'` for judged units while never overwriting existing `'human_curated'` units.
- `src/claire/ingest/worldview_judgement.py` stamps `worldview_source = 'llm_judged'` and skips units marked `'human_curated'`.

### 4.2 Prompt Criteria and Context (`extract-v16`, `worldview-judge-v2`)

- **Prompt versions**: Bump `PROMPT_VERSION = "extract-v16"` and `WORLDVIEW_JUDGE_PROMPT_VERSION = "worldview-judge-v2"` in `src/claire/extract/prompts.py`. Keep `CLIENT_EXTRACTION_SCHEMA_VERSION = "agent-extract-v4"` unchanged (`tests/test_extraction_path_parity.py` continues passing without breaking external agent clients).
- **Referential / diegetic framing**: Clarify in `WORLDVIEW_ENTITY_RULES` and `WORLDVIEW_RELATION_RULE` that `"real"` covers assertions about the real world—including established facts, real-world claims, hypotheses, reports, and production/publication metadata even when unverified or contested—whereas `"fictional"` covers things and statements true or asserted only within a narrative or fictional universe. Illustrative technical/academic placeholders (e.g. Alice & Bob cryptographic actors, synthetic architecture examples) are `"real"` unless the document is about a fictional narrative work.
- **Bounded judgement context**: Extend `WorldviewJudgementRequest` (`src/claire/extract/provider.py`) with optional backward-compatible fields `title: str = ""`, `source_url: str = ""`, and `context_windows: list[str] = Field(default_factory=list)`. `src/claire/ingest/worldview_judgement.py` populates these from `documents.title`, `documents.url`, and bounded `raw_text` excerpts (document head plus entity-match windows, capped around 1,600 characters total) and injects them into `judge_worldview_prompt`.

### 4.3 Strengthened Worldview Stewardship Reputation

- `OD5` remains strictly preserved: `fiction_share` and personal KB content penalties stay retired (`src/claire/collaboration/reputation.py`).
- `kb_collab.decisions_of_account` and `kb_collab.decisions_of_remote_actor` include `"reason": row["decision_reason"]` (`None` for approvals).
- New admin-configurable settings in `src/claire/collaboration/reputation.py`:
  - `reputation_worldview_penalty_weight`: `float` in `[1.0, 10.0]`, default `2.0`. Each `wrong_knowledge_type` rejection/removal counts as `2.0` weighted rejections in `approval_rate`.
  - `reputation_worldview_strikes_limited`: `int >= 1`, default `2`. Reaching `2` `wrong_knowledge_type` rejections/removals in the window drops level to at least `'limited'`, even when total decisions `< reputation_min_decisions`.
  - `reputation_worldview_strikes_low`: `int >= 1`, default `4`. Reaching `4` drops level to `'low'` (`needs_approval = True`, pending limit `5`, auto-contribution paused).
- `Reputation` dataclass gains `worldview_rejections: int = 0`, serialized in `Reputation.to_dict()` as `"worldview_rejections"`. `approval_rate` and `level_of` retain full backward compatibility with legacy positional/keyword signatures.

### 4.4 REST API v1 Endpoints (`C4` Sealed)

New endpoints under `/api/v1/kbs/{kb}` follow [`API_V1_AND_REFERENCE_DESIGN.md`](API_V1_AND_REFERENCE_DESIGN.md) and `PRINCIPLES.md` `C4` (`ConfigDict(extra="forbid", strict=True)`):

| Method & Path | Access Scope / Actor | Behavior & Contract |
| :--- | :--- | :--- |
| `PATCH /api/v1/kbs/{kb}/entities/{entity_id}/worldview` | Personal KB owner OR shared KB reviewer/moderator/admin | Body: `{"worldview": "real" \| "fictional", "reason": str?}`. Invokes `set_entity_worldview`; returns `{entity_id, worldview, worldview_source: "human_curated", mixed, same_as_stripped}`. |
| `PATCH /api/v1/kbs/{kb}/propositions/{proposition_id}/worldview` | Personal KB owner OR shared KB reviewer/moderator/admin | Body: `{"worldview": "real" \| "fictional", "reason": str?}`. Invokes `set_proposition_worldview`; returns `{proposition_id, worldview, worldview_source: "human_curated", worldview_disputed: false, subject_entity_id, object_entity_id, subject_mixed, object_mixed}`. |
| `GET /api/v1/kbs/{kb}/entities/{entity_id}/wikidata-export` | Read access on `kb` (`B1`) | Invokes `export_quickstatements` for a `real` entity carrying a valid `wd:Q...` ID in `same_as`. Returns `422` if the entity is `fictional` (`I2`) or lacks a `wd:Q...` ID. |

---

## 5. Wikidata API Usage and Contribution Path Analysis

### 5.1 Read-Only Authority Lookup Protocol (`src/claire/ontology/wikidata.py`)

Wikidata lookup is strictly **opt-in (default off)**, zero-cost, and never executes implicitly during background ingest `[decision]`:

- **Pinned Endpoint & Actions**: Calls `https://www.wikidata.org/w/api.php` exclusively (`wbsearchentities` when resolving a candidate QID by label, `wbgetentities` with `props=claims|labels|descriptions` when inspecting claims for a known QID).
- **Deterministic Claim Classifier (`classify_wikidata_claims`)**: Inspects:
  - `P31` (instance of) against `FICTIONAL_P31_QIDS`: `Q15632617` (fictional human), `Q95074` (fictional character), `Q3895768` (fictional location), `Q14623646` (fictional organization), `Q15706911` (fictional object), `Q14897293` (fictional entity), `Q4271324` (mythical character), `Q21070568` (character that may or may not be fictional), `Q3658341` (literary character).
  - `P1080` (from narrative universe) and `P1441` (present in work) as corroborating fictional-canon signals.
- **Wikimedia Policy & Security Guards (`B2`, `C1`)**:
  - `fetch_entity_worldview_hint` requires a descriptive `User-Agent` header containing application identity and operator contact info; missing or generic user agents raise `ValueError`.
  - Outbound concurrency is capped at `<= 3` in-flight requests.
  - HTTP `429` responses honor the `Retry-After` header with bounded backoff rather than retrying blindly.
  - Host pinning (`https://www.wikidata.org/w/api.php`) combined with `PRINCIPLES.md` `B2` ensures private-network SSRF paths are never reachable.

### 5.2 Evaluation of Three Wikidata Contribution Paths

| Path | Mechanism | Auth & Friction | Policy / Bot Risk | Alignment with Claire Bible & Decision |
| :--- | :--- | :--- | :--- | :--- |
| **1. QuickStatements v1 / OpenRefine Export** (`GET .../wikidata-export`) | Deterministic formatter (`export_quickstatements`) emits tab-separated QuickStatements v1 commands for `real` entities with valid `wd:Q...` IDs in `same_as`. Maps supported `real` TBox relations (`located_in`, `member_of`, `part_of`, `authored_by`, `derived_from`) when the target entity also holds `wd:Q...`, appending `S854` (reference URL) and `S813` (retrieved date). Refuses `fictional` entities with `ValueError` (`I2`). | Zero server-side OAuth or hCaptcha friction; the human runs the batch under their own Wikimedia session. | Zero bot-approval risk; human reviews every batch before import. | **Implemented & Recommended Now**: matches self-hosted personal KB governance (`GOALS.md`), keeps zero credentials on server, and enforces provenance (`S854`, `S813`). |
| **2. Per-User OAuth 2.0 + Wikibase REST API** (`/w/rest.php/wikibase/v1`) | Server exchanges per-user OAuth 2.0 tokens and submits individual entity/statement edits directly over Wikibase REST API. | High setup friction: requires registering an OAuth 2.0 consumer on `meta.wikimedia.org`, storing per-user refresh tokens (`B4`), and handling Wikimedia hCaptcha / abuse-filter challenges on newer accounts. | Moderate: edits appear under user's account, still subject to rate limits and anti-vandalism filters. | **Future Optional**: unnecessary complexity until users demand in-app one-click upstream submission. |
| **3. Automated Bot Account** | Server runs a dedicated Wikimedia bot account posting unreviewed or semi-reviewed edits automatically. | Requires Wikimedia Bot Password / OAuth owner-only token and credential management per self-hosted instance. | High: requires formal Wikidata Request for Bot Approval (RfB), community review, and centralized operator liability. | **Not Recommended**: fundamentally misaligned with self-hosted personal KB instances (`GOALS.md` §1) and risks mass vandalism if LLM extractions slip through. |

---

## 6. Cross-Layer Mention Bridge vs. Personal KB Boundary Clarification

This design aligns [`KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md`](KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md) (`OD4`: personal KB stores real and fictional units together) with [`CROSS_LAYER_WORLDVIEW_BRIDGE_AND_25D_VISUALIZATION_DESIGN.md`](CROSS_LAYER_WORLDVIEW_BRIDGE_AND_25D_VISUALIZATION_DESIGN.md) (Phase 3 Cross-Layer Mention Bridges):

1. **Personal KB (Direct Storage of User's Own Units)**: A personal knowledge base has `effective_knowledge_type = NULL` (`U1`). Documents ingested directly into the user's personal KB—whether real, fictional, or mixed—store their extracted entities and propositions directly in that personal KB's `entities`, `propositions`, `proposition_evidence`, and `relations` tables, each tagged with its own `worldview` (`'real'` | `'fictional'`), `worldview_source`, and `worldview_disputed`. No separate personal fictional KB is created.
2. **Phase 3 Cross-Layer Mention Bridges (External Shared Canonical Lore)**: When a personal KB document (such as a studio interview, review, or real-world analysis) mentions a work or character whose canonical lore lives in an **external shared `fictional` Theme / KB** (`kb_layer_subscriptions` + `cross_layer_bridges`), Phase 3 Mention bridges (`about_work`, `discusses_fictional`) create a **read-only pointer** (`CB3`, `L2`) to that canonical external KB. Those bridges supply bounded name normalization (`<reference_layer_lexicon>`) and 2.5D portal context (`z != 0`) **without duplicating external lore propositions into the personal KB**.
3. **Contribution & Projection Boundary (`CB4`, `L3`, `WI7`)**: When a document is contributed from a personal KB to a `real` shared KB, `src/claire/collaboration/contributions.py::strip_cross_layer_bridges` removes personal cross-layer bridges (`CB4`), and `project_extraction_for_real` drops all personal `fictional` propositions while permitting a `fictional` entity only if a kept `real` relation references it (with `same_as` forbidden by `I2` and `requires_text_review` gating prose verification).
