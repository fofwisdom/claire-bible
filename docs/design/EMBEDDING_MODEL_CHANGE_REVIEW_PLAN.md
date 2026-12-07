# Review Plan: Change of the Production Embedding Model from `gemini-embedding-001` to `gemini-embedding-2`

- **Status**: Review plan. No review step is done. No owner decision on the change.
- **Date**: 2026-12-07
- **Basis**: commit `00ce6215`. Code reading of the embedding paths (no run). Gemini API documents read on 2026-12-07.
- **Related**: [`AGENT_DRIVEN_EXTRACTION_AND_EMBEDDING_DESIGN.md`](AGENT_DRIVEN_EXTRACTION_AND_EMBEDDING_DESIGN.md) §7 (`AED6`, `AED7`, `AED10`, `AED11`, `AE6a`–`AE6d`), [`KNOWLEDGE_GRAPH_LINKING_AND_CALIBRATION_DESIGN.md`](KNOWLEDGE_GRAPH_LINKING_AND_CALIBRATION_DESIGN.md), [`PROVIDERS.md`](../implementation/PROVIDERS.md) §4.2, [`EXTRACTION.md`](../implementation/EXTRACTION.md) §5, [`COMMANDS.md`](../implementation/COMMANDS.md) (`re-embed`), [`JEV_EVALUATION.md`](../implementation/JEV_EVALUATION.md)

Evidence tags follow [`PRINCIPLES.md`](../PRINCIPLES.md) F1: [code], [measured], [unverified]. [doc] is a statement of a Gemini API document. The items of §3 to §6 are findings and proposals of the agent, not owner decisions.

## 1. Purpose and scope

- The review gives the data for these owner decisions: to change or not, when, in which order, and with which thresholds.
- The mechanism for the change is in the code (`AE6a`–`AE6d`, 2026-11-21): the two request formats, the embedding space registry, the shadow backfill, the dual-embed, the calibration report, and the cutover. It has unit tests with a mock provider. It has no run with production data. [code] and [unverified]
- Thus the review does not design the mechanism again. It finds if the mechanism is safe and sufficient for production, and it measures the effect of the new vector space on the graph quality.
- Not in the scope: the output size (`AED10`: 3072) and the multimodal embeddings (`AED11`, Stage 2).
- The agent does not operate production. A step on production is a step of the owner. A step must not tell an operator to read or change the database.

## 2. Facts now

### 2.1 The models [doc]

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
- Difference from the design §7.1: the documents now give the shutdown of `gemini-embedding-2-preview` as 2026-11-06 (the design has 2026-08-10), and requests to it go to `gemini-embedding-2`. [doc]
- The shutdown of `gemini-embedding-001` is about 17 months from now. The date does not force a quick change.

### 2.2 The code [code]

- New knowledge bases use `gemini-embedding-2` by default (`Settings.gemini_embed_model`, `src/claire/core/config.py:310`). The setting `gemini.embed_model` of `providers.json` selects the model of the server.
- Each knowledge base has a pin (`knowledge_bases.embed_model`, `active_space_id`) and an optional `target_space_id`. `VectorStore.search` reads only the active space.
- Only entities have vectors. Each `VectorStore.put` call uses an entity ID (`src/claire/extract/resolver.py:143`, `:163`, `:819`, `src/claire/cli.py:5533`–`5549`).
- `claire re-embed --target-space … [--mode sync|batch] [--calibrate] [--cutover]` works on one knowledge base (`--kb`).
- The card "embedding" of `/laboratory/shadows` shows the active and target space of each knowledge base (`src/claire/api/accounts_routes/laboratory.py:178`).

### 2.3 Not known: the production state [unverified]

The review needs these from the owner (step R0): the model setting of the server, the active space of each knowledge base, the number of entities and vectors of each knowledge base, which personal knowledge bases use an account key, and the API tier of the server key.

## 3. Findings of the code reading

These are the reasons for the review steps. Each one needs a run before it is a fact of behaviour.

### F1. The model of an existing knowledge base follows the server setting, not its active space

- The hybrid search embeds the query with the model of the provider (`src/claire/retrieval/query.py:123`). When this model is not the pin of the knowledge base, `VectorStore.search` gives no result and the search uses FTS only, with no message (`src/claire/store/vectors.py:690`).
- The ingest uses the pin of the knowledge base only while a target space is set (`src/claire/ingest/pipeline.py:1853`). In the other cases it uses the model of the provider. On a mismatch, the resolver gets no vector candidates (`src/claire/extract/resolver.py:627`–`629`) and the new entity gets no vector (`:820`–`822`, a warning in the log).
- Effect: the change has two parts that are not one atomic step: the cutover of each knowledge base and the change of the server setting. Between them, each knowledge base whose pin is not the server setting has a search without vectors and an entity resolution without vector candidates. The second one can make duplicate entities, and these stay in the graph.
- This state has a mark only for the settings view of a knowledge base (`reembed_required`, `src/claire/api/server.py:766`).

### F2. The calibration report does not measure the decision quality

- `calibrate_theme_embeddings` reads the first 50 vectors in the order of `owner_id` and counts all pairs of them in the four tiers (`src/claire/store/vectors.py:740`–`816`). Most of these pairs are different entities. The report does not show how known same pairs and known different pairs move between the tiers.
- It reads the settings `sim_tier_verify`, `sim_tier_related`, and `sim_tier_distinct`. These do not exist; the names are `sim_tier_borderline`, `sim_tier_relational`, and `sim_tier_multihop` (`src/claire/core/config.py:318`–`326`). Thus the report always uses 0.72, 0.70, and 0.55 for the three lower tiers.
- The design §7.3 D names space-scoped threshold overrides. The code has none: the four thresholds are one set of server settings (`CLAIRE_SIM_TIER_*`). While knowledge bases are in two spaces, the two spaces use the same numbers.

### F3. The cutover has no coverage gate and no way back

- `cutover_target_space` refuses only when the target space has 0 vectors (`src/claire/store/vectors.py:582`). The design §7.2 item 4 requires 100% coverage and checks of the size and the norm. `re-embed --cutover` without `--target-space` has no other gate (`src/claire/cli.py:5494`). A backfill with `--limit`, then a cutover, leaves entities without a vector.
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

## 4. Review steps

Each step ends with a result in [`IMPLEMENTATION_STATUS.md`](../implementation/IMPLEMENTATION_STATUS.md) or in a measurement document, with the evidence tags.

| Step | Work | Where | Result |
| :--- | :--- | :--- | :--- |
| **R0** | Production inventory (§2.3). Sources that need no database work: the card "embedding" of `/laboratory/shadows`, `/admin/providers`, the counts of a graph bundle | Owner | A table: knowledge base, active space, entities, vectors, key |
| **R1** | Run each state of the change in development mode and record the behaviour: server setting 001 or 2 × pin 001 or 2 × target set or not. For each: vector candidates in the ingest, the vector of a new entity, the hybrid search (`via`), the mark for the user. Confirm or reject F1, F3, F4, F8 | Development computer, mock and one real key | A state table [measured]; a list of defects |
| **R2** | Quality measurement with production data. The replay set is the resolution decisions of the graph bundles (2026-12-07: 291 decisions, 1,940 scored pairs, [`JEV_EVALUATION.md`](../implementation/JEV_EVALUATION.md) §2): embed the input and each candidate in the two spaces with the two request formats, apply the centering of each space, and compare with the judge verdict as the label. Measures: the tier of each pair before and after, positives below 0.72, negatives at or above 0.93, the change of the number of judge calls, the overlap of the top 16 candidates. A second set: about 20 real search queries of the owner, overlap of the top 20 | Development computer, from a graph bundle (the bundle has no vectors, the entity text is in it) | A measurement document |
| **R3** | From R2: can the four thresholds stay, or do they change, and must they be per space (F2). The same for the `link-relations` range and for the title prefix (F6) | Analysis | A proposal with the data |
| **R4** | Cost and time: count the tokens of the entity frames of R0, apply the prices of §2.1, measure the real rate in sync mode, and test one batch job against the tier limit (F4) | Development computer | A table for each knowledge base: tokens, cost, time for sync and batch |
| **R5** | Write the list of code changes that R1 to R4 require as work units in this document (candidates: the model of a knowledge base comes from its active space; a coverage gate and a period that keeps the old vectors; a backfill with resume, chunks, and all knowledge bases; the space in the decision records; the calibration fix). Implementation is separate work | Design | Work units with tests |
| **R6** | Rehearsal of the full procedure on the development network with a copy of production size: backfill during ingests, dual-embed, gate, cutover, setting change, return path. Record the time and each failure | Development network | A rehearsal record [measured] |
| **R7** | Go or no-go against §5, and the procedure for the owner: commands only, no database work, with the check after each command | Owner decision | The decision and the procedure in `OPERATIONS.md` |

Order: R0 and R1 at once and in parallel. R2 and R4 need a graph bundle and R0. R3 needs R2. R5 needs R1 to R4. R6 needs the implementation of R5. R7 is last.

## 5. Criteria for the decision (proposal)

1. No state of the change has a knowledge base with a search without vectors or an ingest without vector candidates (R1, R6).
2. On the replay set, the new space with the selected thresholds loses no positive that the old space finds, and it has no new merge at the automatic tier that the judge verdict rejects (R2, R3). If it does, the thresholds change before the change of the model, not after.
3. The cutover is possible only at full coverage, and the old vectors stay for a set period (R5, R6).
4. The cost and the time for each knowledge base are known and are in the tier limit (R4).
5. The records name the space, so the evaluations after the change do not mix two spaces (F7).

## 6. Owner decisions that the review prepares

These wait for the data. They are not questions for now.

- The source of the model for an existing knowledge base: its active space or the server setting (F1).
- One set of thresholds or thresholds for each space (F2, R3).
- How long the old vectors stay after a cutover (F3).
- All knowledge bases at one time, or one knowledge base first (and which one).
- Who starts and who pays the backfill of a personal knowledge base with an account key (F5).
- The date. The shutdown date leaves time until 2028-05-14.
