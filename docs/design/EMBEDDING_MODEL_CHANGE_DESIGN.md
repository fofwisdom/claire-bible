# Embedding Model: Fixed Model, and the Review of the Change from `gemini-embedding-001` to `gemini-embedding-2`

- **Status**: Part one (§5, `EMD1`) implemented on 2026-12-07 as `EMW1`–`EMW7`; current state in [`PROVIDERS.md`](../implementation/PROVIDERS.md) §4.2. Part two: design; the review steps of the change (§7) are not done, and the change has no owner decision.
- **Date**: 2026-12-07
- **Basis**: commits `00ce6215` and `40ad6ddc`. Code reading of the embedding paths (no run). Gemini API documents read on 2026-12-07.
- **Related**: [`AGENT_DRIVEN_EXTRACTION_AND_EMBEDDING_DESIGN.md`](AGENT_DRIVEN_EXTRACTION_AND_EMBEDDING_DESIGN.md) §7 (`AED6`, `AED7`, `AED10`, `AED11`, `AE6a`–`AE6d`), [`KNOWLEDGE_GRAPH_LINKING_AND_CALIBRATION_DESIGN.md`](KNOWLEDGE_GRAPH_LINKING_AND_CALIBRATION_DESIGN.md), [`PROVIDERS.md`](../implementation/PROVIDERS.md) §4.2, [`EXTRACTION.md`](../implementation/EXTRACTION.md) §5, [`COMMANDS.md`](../implementation/COMMANDS.md) (`re-embed`), [`JEV_EVALUATION.md`](../implementation/JEV_EVALUATION.md)

Evidence tags follow [`PRINCIPLES.md`](../PRINCIPLES.md) F1: [code], [measured], [unverified]. [doc] is a statement of a Gemini API document. Only §2 has owner decisions. The other sections are findings and proposals of the agent.

## 1. Purpose and scope

- This document has two parts. Part one (§2, §5): the embedding model is fixed, and the server administrator cannot select it (`EMD1`). Part two (§6 to §9): the review of a later change of the fixed model to `gemini-embedding-2`.
- The review gives the data for these owner decisions: to change or not, when, in which order, and with which thresholds.
- The mechanism for the change is in the code (`AE6a`–`AE6d`, 2026-11-21): the two request formats, the embedding space registry, the shadow backfill, the dual-embed, the calibration report, and the cutover. It has unit tests with a mock provider. It has no run with production data. [code] and [unverified]
- Thus the review does not design the mechanism again. It finds if the mechanism is safe and sufficient for production, and it measures the effect of the new vector space on the graph quality.
- Not in the scope: the output size (`AED10`: 3072) and the multimodal embeddings (`AED11`, Stage 2).
- The agent does not operate production. A step on production is a step of the owner. A step must not tell an operator to read or change the database.

## 2. Owner decisions

| ID | Date | Decision |
| :--- | :--- | :--- |
| **`EMD1`** | 2026-12-07 | The server administrator cannot change the embedding model. The model is fixed: `gemini-embedding-001`. The selection in the server settings was made for trial use only. |

`EMD1` replaces these statements: decision 9 of [`KNOWLEDGE_GRAPH_LINKING_AND_CALIBRATION_DESIGN.md`](KNOWLEDGE_GRAPH_LINKING_AND_CALIBRATION_DESIGN.md) ("the embedding model is a setting"), and the part of `AE6c` in [`AGENT_DRIVEN_EXTRACTION_AND_EMBEDDING_DESIGN.md`](AGENT_DRIVEN_EXTRACTION_AND_EMBEDDING_DESIGN.md) §7.3 C that makes `gemini-embedding-2` the default of new knowledge bases and gives the administrator a selection.

## 3. Purpose and uses of the embedding, and the effect of `gemini-embedding-2`

### 3.1 Purpose

- The first commit (`21caf6a3`, 2026-07-24) has `gemini-embedding-001` as the default of `CLAIRE_GEMINI_EMBED_MODEL`. It was the Gemini embedding model of the same provider and key as the generation model. The repository has no record of a comparison with a different model. [code] and [unverified]
- The purpose in that commit is entity resolution, "the connection with the existing graph": when the name and the aliases of a new entity match nothing, the vector finds the existing entities that can be the same thing, and the judge decides (`src/claire/extract/resolver.py`, module text). The second purpose is the search by meaning next to the keyword search ([`GOALS.md`](../GOALS.md) line 46). [code]
- Phase 1 of the linking design (`5b0278d2`, 2026-09-16) tuned all parts on this model: the entity frame, the task types, the adaptive centering, and the four score tiers.

### 3.2 Uses now [code]

All uses read one kind of vector: one vector of 3072 values for each entity, made from the entity frame (name, type, aliases, at most 5 observations).

| ID | Use | How the vector is used | Code |
| :--- | :--- | :--- | :--- |
| **U1** | Entity resolution at each ingest (server extraction, agent client submit, merge job of a contribution) | After a miss of the name and the aliases: the top 16 with adaptive centering. Score ≥ 0.93: merge with no judge. 0.72 to 0.93: the judge decides (at most 3 calls); the Jev shadow and the Decisions shadow get the same candidates. A new or changed entity gets its vector | `resolver.py:612`–`640`, `pipeline.py:1849`–`1930`, `client_extraction.py:1535`–`1585`, `contributions.py:440`–`506` |
| **U2** | Candidates for relations between documents | Score 0.70 to 0.72, and candidates that the judge calls different: the relation judge (at most 3 for each entity, 10 for each document). Score 0.55 to 0.70: the candidates of the decision matrix. `link-relations`: the pairs of the full knowledge base from 0.70 to 0.93 | `pipeline.py:2003`, `:2087`–`2100`, `cli.py:5642`–`5660` |
| **U3** | Hybrid search (web, API, MCP), for the owner of the namespace | The query vector (`RETRIEVAL_QUERY`) gives the top 20; reciprocal rank fusion joins it with the FTS rank. No threshold, no centering | `retrieval/query.py:114`–`138` |
| **U4** | Theme judgement of knowledge bases (also remote ones) | The cosine of the entity centroids, weight 0.3, only when the two knowledge bases have the same model name | `theme_judgement.py:125`–`136`, `:238`–`243` |
| **U5** | Same-subject document merge, signal `embed_cosine` (0.88) | It reads vectors by document ID. No code writes such vectors, thus the signal gives nothing now | `document_merge.py:773`–`812`, `:914`–`935` |
| **U6** | Review and evaluation data | The scores in the decision records, the nearest pairs of the graph bundle review, the entity pair review, the Jev evaluation, the Decisions shadow | `resolver.py:664`–`679`, `graph_bundle_review.py:614` |
| **U7** | Upkeep of the vectors | Alias correction and merges write the vector again; a fork copies vectors; a purge deletes them; `re-embed`; the probe of `doctor` | `alias_correction.py:312`–`333`, `contributions.py:1899`, `cli.py:105`, `:5465` |

### 3.3 Effect of `gemini-embedding-2` on each use

Common to all uses: all vectors must be made again (the spaces are not compatible), the request format changes (prefix in the text, no `task_type`), and the price for text is 33% higher. The new abilities of the model (image, video, audio, PDF, 8,192 tokens, normalized short vectors) have no use here: the input is a short text frame and the size is 3072. Thus for the uses of today, the only fact that forces a change is the shutdown of `gemini-embedding-001` on 2028-05-14. A quality gain is possible but has no measurement and no statement in the documents of Google.

| Use | Effect | Risk |
| :--- | :--- | :--- |
| **U1** | The scores have a different distribution, and the limits 0.93 and 0.72 lose their basis. A pair at or above 0.93 merges with no judge: a wrong merge. A same pair below 0.72 that FTS does not find becomes a second entity. The number of judge calls for each document changes (cost and time). The entity name is in the frame and also in the `title:` prefix | High. The errors stay in the graph. Needs R2 and R3 |
| **U2** | The bands 0.70 to 0.72 and 0.55 to 0.70 are narrow and absolute. A small shift of the distribution fills or empties them: other relation candidates, another decision matrix. The caps limit the cost | Medium. Quality of the links, not their cost |
| **U3** | Only the order of the vector hits changes; there is no threshold. The query must use the model of the knowledge base, else the search is FTS only (F1) | Low, after F1 is solved. Measure the overlap of the top 20 (R2) |
| **U4** | While knowledge bases have different models, the centroid part is off between them and the similarity is the entity part only. Stored signatures need a new centroid. A remote server with the other model never gets the centroid part. The limits of the theme judgement see different values | Medium, during the mixed period |
| **U5** | No effect now. If document vectors come later, 0.88 needs a measurement on the model of that time | None |
| **U6** | Scores before and after are not comparable. The records do not name the space (F7), so a series mixes two spaces | Medium. Solved by a space name in the record |
| **U7** | One embedding call for each entity of each knowledge base, and the copies of a fork carry the space of their source. The cost and the time need R0 and R4 | Low. Mechanical |

## 4. Facts now

### 4.1 The models [doc]

| Item | `gemini-embedding-001` | `gemini-embedding-2` |
| :--- | :--- | :--- |
| Status | Stable. Shutdown 2028-05-14. Replacement: `gemini-embedding-2` | Stable since 2026-04-22. No shutdown date |
| Input | Text. 2,048 tokens | Text, image, video, audio, PDF. 8,192 tokens |
| Output | 128 to 3072, default 3072. Only 3072 is normalized by the API | 128 to 3072, default 3072. All sizes are normalized by the API |
| Task | Parameter `task_type` (and `title`) | `task_type` is not usable. The task instruction is a prefix in the text |
| Many texts in one request | One vector for each text | One aggregated vector, unless each text is in its own `Content` |
| Price for 1M text tokens | $0.15 standard, $0.075 batch | $0.20 standard, $0.10 batch |

- The two vector spaces are not compatible. All data must be embedded again. [doc]
- The documents give no score distribution and no recommended threshold for the two models. They give no comparison of the quality of the two models. [doc]
- The rate limit page gives no RPM or TPM for the embedding models. It gives a limit of enqueued tokens for batch jobs of "Gemini Embedding": 500,000 (tier 1), 5,000,000 (tier 2), 10,000,000 (tier 3). The target time of a batch job is 24 hours. [doc]
- Difference from `AGENT_DRIVEN_EXTRACTION_AND_EMBEDDING_DESIGN.md` §7.1: the documents now give the shutdown of `gemini-embedding-2-preview` as 2026-11-06 (the design has 2026-08-10), and requests to it go to `gemini-embedding-2`. [doc]
- The shutdown of `gemini-embedding-001` is about 17 months from now. The date does not force a quick change.

### 4.2 The code [code]

- Since `b77d31fb` (2026-11-21) the default in the code is `gemini-embedding-2` (`Settings.gemini_embed_model`, `src/claire/core/config.py:323`). Three values can select a different model: `gemini.embed_model` of `providers.json` (the select of `/admin/providers`), the slot `embed` of the server `feature_routing`, and the preference `feature_models.embed` of an account key (`src/claire/api/accounts_routes/keys.py:134`–`139`, `src/claire/accounts/provider_policy.py:385`–`392`).
- Thus a knowledge base that got its first vector after 2026-11-21 on a server with no stored `gemini.embed_model` has the pin `gemini-embedding-2`.
- Each knowledge base has a pin (`knowledge_bases.embed_model`, `active_space_id`) and an optional `target_space_id`. `VectorStore.search` reads only the active space.
- Only entities have vectors. Each `VectorStore.put` call uses an entity ID (`src/claire/extract/resolver.py:143`, `:163`, `:819`, `src/claire/cli.py:5533`–`5549`).
- `claire re-embed --target-space … [--mode sync|batch] [--calibrate] [--cutover]` works on one knowledge base (`--kb`).
- The card "embedding" of `/laboratory/shadows` shows the active and target space of each knowledge base (`src/claire/api/accounts_routes/laboratory.py:178`).

### 4.3 Not known: the production state [unverified]

The review needs these from the owner (step R0): the model setting of the server, the active space of each knowledge base, the number of entities and vectors of each knowledge base, which personal knowledge bases use an account key, and the API tier of the server key.

## 5. Design of the fixed model (`EMD1`)

Rules:

1. One constant in the code names the embedding model of the server: `gemini-embedding-001`, space `google:gemini-embedding-001:3072:v1_param`. No setting, no stored value, and no request can select a different model.
2. An old stored value or request field for the model is ignored, with no error and no alias.
3. The model for each read and write of a knowledge base comes from its active space. The constant is the model of a new knowledge base. This rule removes the state of F1 for a knowledge base whose pin is not the constant.
4. A later change of the model is a change of the constant in a release, after the review of §7. It is not an operation of an administrator.

Work units:

| Unit | Work | Files |
| :--- | :--- | :--- |
| **`EMW1`** | One definition of the constant and of its space. `Settings.gemini_embed_model` always has this value: remove it from `MODEL_FIELDS`. Remove each literal default (`or "gemini-embedding-2"`, `or "gemini-embedding-001"`) and read the constant | `src/claire/core/config.py:98`, `:323`; `src/claire/core/provider_manager.py:42`–`65`, `:158`, `:501`, `:569`; `src/claire/extract/provider.py:792`; `src/claire/accounts/provider_policy.py:372`; `src/claire/api/accounts_routes/keys.py:113`; `src/claire/extract/gemini_provider.py:95` |
| **`EMW2`** | Server configuration. Do not read `gemini.embed_model` and the slot `embed` of `feature_routing` from `providers.json`; drop them at the next save. `update_config` ignores them in a request. Remove their validation, the mapping to the settings, the read of the old variable `CLAIRE_GEMINI_EMBED_MODEL`, and the discovery of embedding models (`embed_models`, `available_embed_models`). The lifecycle summary shows the constant. Remove the two warnings that tell the administrator to change to `gemini-embedding-2` | `src/claire/core/provider_manager.py:215`–`273`, `:451`, `:579`, `:634`–`636`, `:669`, `:691`–`720`, `:741`, `:773`–`786`, `:819`–`820`, `:892`, `:984`–`995`; `src/claire/extract/provider.py:860`–`868` |
| **`EMW3`** | Console `/admin/providers`. Remove the select `prov-gemini-embed-model` and its field in the save request. The status row of the embedding shows the fixed model as text. Remove the catalog keys `console.js.panels.providers.model.embed`, `.embed_hint`, `.embed_recommended`, `.embed_eos`; change `eff.embed` and `eff.embed_sub` (en and ko). The table of the shared knowledge bases with the mark "re-embed required" stays | `src/bible/static/js/manage_panels.js:369`, `:422`–`424`, `:584`; `src/claire/i18n/locales/en.json`, `ko.json` |
| **`EMW4`** | Account key. Ignore `feature_models.embed` in a request and in stored preferences; remove `allowed_embed_models` from the answer. `EMD1` names the server administrator; this unit is the reading of the agent that "fixed" includes the account preference, because the preference is a second way to a different model | `src/claire/api/accounts_routes/keys.py:134`–`160`, `:389`–`396`; `src/claire/accounts/provider_policy.py:372`–`401` |
| **`EMW5`** | Rule 3. The ingest, the agent client submit, the merge job, and the hybrid search take the model from the active space of the knowledge base, not from the provider. The mark `reembed_required` compares the pin with the constant | `src/claire/ingest/pipeline.py:1849`–`1856`, `:1902`; `src/claire/retrieval/query.py:123`–`128`; `src/claire/ingest/client_extraction.py:1535`–`1585`; `src/claire/collaboration/contributions.py:440`–`506`; `src/claire/api/server.py:766`; `src/claire/api/v1/kbs.py:66` |
| **`EMW6`** | Tests. Unit tests for the interfaces: the configuration ignores the old values (`tests/test_config.py`, `tests/test_provider_hot_reload_and_model_audit.py`, `tests/test_provider_policy_surface.py`, `tests/test_e2e_personal_keys.py`); a knowledge base with a pin that is not the constant gets vector candidates, a vector for a new entity, and vector hits in the search (`tests/test_embedding_pin.py`). E2E: `/admin/providers` has no control for the embedding model and shows the fixed model (`e2e/provider_settings.spec.js`) | tests, `e2e/` |
| **`EMW7`** | Documents of the current state: `PROVIDERS.md` (line 60, §4.2), `EXTRACTION.md` §5, `COMMANDS.md` (`re-embed`), `API_HTTP_CONTRACT.md` and `openapi.yaml` (the fields `embed_model`, `available_embed_models`, `allowed_embed_models`), `WEBUI.md`, `ENVIRONMENT_VARIABLES.md`. Status lines of `PROVIDER_SETTINGS_SIMPLIFICATION_DESIGN.md` and `AGENT_DRIVEN_EXTRACTION_AND_EMBEDDING_DESIGN.md` | `docs/` |

Open points:

- Knowledge bases with the pin `gemini-embedding-2` (§4.2). With rule 3 they work with no step of an administrator. To embed them again with `gemini-embedding-001` costs one call for each entity, and a later change to `gemini-embedding-2` would do the opposite work. The number of such knowledge bases is not known (R0). The decision waits for this number.
- `re-embed --target-space` and `--cutover` can change the model of one knowledge base from a shell. They are the mechanism of the later change and have the defects F2 to F4. Their future is a result of R5. Until then the documents call them a tool of the review, not an operation.

## 6. Findings of the code reading

These are the reasons for the review steps. Each one needs a run before it is a fact of behaviour.

### F1. The model of an existing knowledge base follows the server setting, not its active space

- The hybrid search embeds the query with the model of the provider (`src/claire/retrieval/query.py:123`). When this model is not the pin of the knowledge base, `VectorStore.search` gives no result and the search uses FTS only, with no message (`src/claire/store/vectors.py:690`).
- The ingest uses the pin of the knowledge base only while a target space is set (`src/claire/ingest/pipeline.py:1853`). In the other cases it uses the model of the provider. On a mismatch, the resolver gets no vector candidates (`src/claire/extract/resolver.py:627`–`629`) and the new entity gets no vector (`:820`–`822`, a warning in the log).
- Effect: the change has two parts that are not one atomic step: the cutover of each knowledge base and the change of the server setting. Between them, each knowledge base whose pin is not the server setting has a search without vectors and an entity resolution without vector candidates. The second one can make duplicate entities, and these stay in the graph.
- This state has a mark only for the settings view of a knowledge base (`reembed_required`, `src/claire/api/server.py:766`).
- With `EMD1` the server setting goes away, but the state stays possible: a knowledge base with the pin `gemini-embedding-2` on a server with the constant `gemini-embedding-001`, and each knowledge base after a later change of the constant. `EMW5` is the correction.

### F2. The calibration report does not measure the decision quality

- `calibrate_theme_embeddings` reads the first 50 vectors in the order of `owner_id` and counts all pairs of them in the four tiers (`src/claire/store/vectors.py:740`–`816`). Most of these pairs are different entities. The report does not show how known same pairs and known different pairs move between the tiers.
- It reads the settings `sim_tier_verify`, `sim_tier_related`, and `sim_tier_distinct`. These do not exist; the names are `sim_tier_borderline`, `sim_tier_relational`, and `sim_tier_multihop` (`src/claire/core/config.py:318`–`326`). Thus the report always uses 0.72, 0.70, and 0.55 for the three lower tiers.
- `AGENT_DRIVEN_EXTRACTION_AND_EMBEDDING_DESIGN.md` §7.3 D names space-scoped threshold overrides. The code has none: the four thresholds are one set of server settings (`CLAIRE_SIM_TIER_*`). While knowledge bases are in two spaces, the two spaces use the same numbers.

### F3. The cutover has no coverage gate and no way back

- `cutover_target_space` refuses only when the target space has 0 vectors (`src/claire/store/vectors.py:582`). `AGENT_DRIVEN_EXTRACTION_AND_EMBEDDING_DESIGN.md` §7.2 item 4 requires 100% coverage and checks of the size and the norm. `re-embed --cutover` without `--target-space` has no other gate (`src/claire/cli.py:5494`). A backfill with `--limit`, then a cutover, leaves entities without a vector.
- The cutover deletes all vectors of the other spaces in the same transaction (`:603`). After it, a return to `gemini-embedding-001` is a full re-embed. The design keeps the old space as `draining`.
- The status names in the code are `shadow_building` and `deprecated`; the design has `backfilling` and `draining`.

### F4. The backfill is not made for a long run

- It has no resume: each run embeds all entities again, also those that have a target vector (`src/claire/cli.py:5506`–`5555`).
- It reads the entities one time at the start. A dual-embed of a changed entity during the run can be overwritten by the vector of the old text. A vector for an entity that a merge deleted during the run can stay.
- `--mode batch` sends all entities of the knowledge base as inline requests of one job and waits at most 600 s (`src/claire/extract/gemini_provider.py:566`–`602`). The target time of a batch job is 24 hours, and tier 1 permits 500,000 enqueued tokens. A timeout or one failed item stores nothing.
- There is no command for all knowledge bases.

### F5. Key and cost for personal knowledge bases with an account key

- `re-embed` uses the provider of `IngestService(settings)` (`src/claire/cli.py:5503`). The review must find which key this is for a personal knowledge base of an account with its own key, and who pays. The embeddings of a shared knowledge base use the key of the server (CT24).

### F6. All similarity numbers come from the `gemini-embedding-001` space

- Entity resolution: 0.93, 0.72, 0.70, 0.55 with adaptive centering (`src/claire/extract/resolver.py:224`). `link-relations`: the range from 0.70 to 0.93 (`src/claire/cli.py:5642`).
- Same-subject document merge: `embed_cosine_threshold` 0.88 (`src/claire/extract/document_merge.py:91`). It reads vectors by document ID (`:773`), but the code reading found no writer of such vectors. To confirm.
- Theme judgement: the cosine of the entity centroids has the weight 0.3, only between knowledge bases with the same model (`src/claire/collaboration/theme_judgement.py:241`). The stored signatures keep a centroid and a model name; remote signatures of other servers take part.
- The request format changes too: for `gemini-embedding-2` the entity name is in the prefix `title: … | text: …`, and the entity frame has the name again (`format_v2_embed_prompt`, `src/claire/extract/gemini_provider.py:116`). The effect on the scores of pairs with similar names is not known.
- The text budget for `gemini-embedding-2` is 24,000 characters (`gemini_provider.py:94`). The limit of the model is 8,192 tokens. For Korean text the relation of characters to tokens is not measured.

### F7. The records do not name the vector space

- A resolution decision keeps the input, the candidates with scores, and the thresholds (`input_snapshot`, `candidates`, `gate_params`), but not the model or the space (`src/claire/extract/resolver.py:664`–`679`). After a change, the Jev evaluation, the entity pair review, and the Decisions shadow compare scores of two spaces in one series with no mark.

### F8. Other places with vectors or a model name

- The fork of a shared knowledge base copies vectors with their `space_id` (`src/claire/collaboration/contributions.py:1899`).
- The paths that change an entity must all write the target space during a backfill. Found: the resolver, the agent client path, the merge job of a contribution, the alias correction. To check: document purge, document merge and split, the reversal of a merge, the reset of a knowledge base, the graph bundle import.

## 7. Review steps

Each step ends with a result in [`IMPLEMENTATION_STATUS.md`](../implementation/IMPLEMENTATION_STATUS.md) or in a measurement document, with the evidence tags.

| Step | Work | Where | Result |
| :--- | :--- | :--- | :--- |
| **R0** | Production inventory (§4.3). Sources that need no database work: the card "embedding" of `/laboratory/shadows`, `/admin/providers`, the counts of a graph bundle | Owner | A table: knowledge base, active space, entities, vectors, key |
| **R1** | Run each state of the change in development mode and record the behaviour: constant 001 or 2 × pin 001 or 2 × target set or not, before and after `EMW5`. For each: vector candidates in the ingest, the vector of a new entity, the hybrid search (`via`), the mark for the user. Confirm or reject F1, F3, F4, F8 | Development computer, mock and one real key | A state table [measured]; a list of defects |
| **R2** | Quality measurement with production data. The replay set is the resolution decisions of the graph bundles (2026-12-07: 291 decisions, 1,940 scored pairs, [`JEV_EVALUATION.md`](../implementation/JEV_EVALUATION.md) §2): embed the input and each candidate in the two spaces with the two request formats, apply the centering of each space, and compare with the judge verdict as the label. Measures: the tier of each pair before and after, positives below 0.72, negatives at or above 0.93, the change of the number of judge calls, the overlap of the top 16 candidates. A second set: about 20 real search queries of the owner, overlap of the top 20 | Development computer, from a graph bundle (the bundle has no vectors, the entity text is in it) | A measurement document |
| **R3** | From R2: can the four thresholds stay, or do they change, and must they be per space (F2). The same for the `link-relations` range and for the title prefix (F6) | Analysis | A proposal with the data |
| **R4** | Cost and time: count the tokens of the entity frames of R0, apply the prices of §4.1, measure the real rate in sync mode, and test one batch job against the tier limit (F4) | Development computer | A table for each knowledge base: tokens, cost, time for sync and batch |
| **R5** | Write the list of code changes that R1 to R4 require as work units in this document (candidates: a coverage gate and a period that keeps the old vectors; a backfill with resume, chunks, and all knowledge bases; the space in the decision records; the calibration fix). Implementation is separate work | Design | Work units with tests |
| **R6** | Rehearsal of the full procedure on the development network with a copy of production size: backfill during ingests, dual-embed, gate, cutover, setting change, return path. Record the time and each failure | Development network | A rehearsal record [measured] |
| **R7** | Go or no-go against §8, and the procedure for the owner: commands only, no database work, with the check after each command | Owner decision | The decision and the procedure in `OPERATIONS.md` |

Order: R0 and R1 at once and in parallel. R2 and R4 need a graph bundle and R0. R3 needs R2. R5 needs R1 to R4. R6 needs the implementation of R5. R7 is last.

## 8. Criteria for the decision (proposal)

1. No state of the change has a knowledge base with a search without vectors or an ingest without vector candidates (R1, R6).
2. On the replay set, the new space with the selected thresholds loses no positive that the old space finds, and it has no new merge at the automatic tier that the judge verdict rejects (R2, R3). If it does, the thresholds change before the change of the model, not after.
3. The cutover is possible only at full coverage, and the old vectors stay for a set period (R5, R6).
4. The cost and the time for each knowledge base are known and are in the tier limit (R4).
5. The records name the space, so the evaluations after the change do not mix two spaces (F7).

## 9. Owner decisions that the review prepares

These wait for the data. They are not questions for now.

- Knowledge bases with the pin `gemini-embedding-2` under `EMD1`: keep them, or embed them again with `gemini-embedding-001` (§5, open points).
- One set of thresholds or thresholds for each space (F2, R3).
- How long the old vectors stay after a cutover (F3).
- All knowledge bases at one time, or one knowledge base first (and which one).
- Who starts and who pays the backfill of a personal knowledge base with an account key (F5).
- The date. The shutdown date leaves time until 2028-05-14.
