# Graph Bundles, Resolution Decision Data, Review Evidence, and Jev Evaluation

Basis: commit d15ae8e0 (2026-11-16); §5 and §6.2: the commit that makes Jev shadow only (2026-11-20); §2.4, §5.5, §6.2: alias correction AC1–AC8 (2026-12-01); §6.1: worldview firewall, `based_on`, and `Invariant T1` (`2026-12-02`, `337c0b39` working tree) · Readers: agents that change entity resolution records, the graph bundle, the heatmap, the decision stream, or the TypeSafe AI Jev integration · Design principles: [GRAPH_BUNDLE_REVIEW_EVIDENCE_DESIGN.md](../design/GRAPH_BUNDLE_REVIEW_EVIDENCE_DESIGN.md), [JEV_SHADOW_EVALUATION_DESIGN.md](../design/JEV_SHADOW_EVALUATION_DESIGN.md), [DECISION_STREAM_AND_HEATMAP_MATRIX_DESIGN.md](../design/DECISION_STREAM_AND_HEATMAP_MATRIX_DESIGN.md), [ALIAS_CORRECTION_DESIGN.md](../design/ALIAS_CORRECTION_DESIGN.md)

This document tells what the code does now. Anchors are file paths and symbol names, not line numbers. Evidence tags follow [`PRINCIPLES.md`](../PRINCIPLES.md) F1: [code], [measured], [decision], [unverified].

---

## 1. Files

| File | Role |
| :--- | :--- |
| `src/claire/extract/decision.py` | `ResolutionDecision`, `HeatmapMatrixData`, `attach_resolution_meta`, `get_resolution_log_from_meta`, `rollback_resolution`, `get_all_resolution_decisions`, `build_fallback_matrix`, `evaluate_decision_matrix` |
| `src/claire/extract/resolver.py` | `resolve_or_create` (gated resolution), `_execute_reversible_merge`, `_trace_entry`, constants `AUTO_MERGE`, `CANDIDATE_FLOOR`, `MAX_JUDGE`, `ACRONYM_MIN` |
| `src/claire/extract/jev.py` | `JevClient`, `JevShadow`, `make_jev_shadow`, `build_same_entity_request`, `parse_noul_answers`, `entity_snapshot` |
| `src/claire/extract/same_entity_rule.py` | The one rule for "same entity": `SAME_ENTITY_RULE_VERSION`, `SAME_ENTITY_TRUE`, `SAME_ENTITY_FALSE` (Jev criteria, LLM judge prompt, pre-label, review) |
| `src/claire/extract/decisions_prelabel.py` | `prelabel`, `build_request`: pre-labels from the Gemini Decisions API |
| `src/claire/store/pair_review.py` | Entity pair review: `queue_reasons`, `enqueue_results`, `backfill_from_records`, `pending_items_for`, `set_verdict`, `consensus`, `report`, `insert_alias_collision_item`, `alias_collision_item` |
| `src/claire/ingest/pipeline.py` | Gives the store the judgement port with the Jev settings (`ProviderJudgements`) |
| `src/claire/ingest/extraction_store.py` | `apply_extraction`: calls the resolver, writes `resolution_log` and `heatmap_matrix` into `documents.meta`, sends the `heatmap_matrix` progress event |
| `src/claire/ops/graph_bundle.py` | `create_graph_bundle`, `import_graph_bundle`, `GRAPH_BUNDLE_FORMAT_VERSION`, `GRAPH_BUNDLE_TTL_SECONDS` |
| `src/claire/ops/graph_bundle_review.py` | `export_review_evidence`, `count_review_tables`, `REVIEW_SCHEMA_VERSION`, `REVIEW_TABLES` |
| `src/claire/api/server.py` | `rollback_resolution_route`, `resolution_decisions_route`, `create_graph_bundle_route`, `download_graph_bundle_route`, `pair_review_items_route`, `pair_review_verdict_route`, `pair_review_stats_route`, `admin_pair_review_report_route` |
| `src/bible/static/js/app.js` | `renderHeatmapMatrix`, `renderMiniMatrixBannerHtml`, `renderDecisionStreamCenter`, `triggerRollback`, `isDecisionStreamEnabledForActiveTheme` |
| `src/bible/static/js/reader.js` | `renderReader`: heatmap banner on top of a document |
| `scripts/verify_jev_system1.py` | Offline Jev benchmark on a golden set, with the Go / No-Go gate |

---

## 2. Resolution decision record

### 2.1 Storage [code]

- One `ResolutionDecision` for each resolved entity. `attach_resolution_meta` writes the list to `documents.meta["resolution_log"]` and sets `documents.meta["has_decision_stream"]`. There is no separate table.
- Fields: `entity`, `stage`, `decision`, `candidate`, `score`, `reason`, `target_entity_id`, `source_entity_id`, `rollback_payload`, `timestamp`, and the optional review fields `candidates`, `input_snapshot`, `gate_params`, `shadow` (Jev), `decisions_shadow` (Gemini Decisions, §5.6).
- `stage` values that the resolver writes: `exact_match`, `alias_match`, `acronym_match`, `high_confidence_vector`, `borderline_llm_judge`, `no_match`. `_merge` (old helper) writes `merge`. Old records can have `jev_hybrid_auto_merge` (removed mode, §5.4).
- `decision` values: `MERGE`, `CREATE_NEW`. After a rollback, the route changes the stored item to `ROLLED_BACK` and adds `rolled_back: true`.

### 2.2 Gate order in `resolve_or_create` [code]

1. Gate 1, no embedding: normalized name, then each new alias, then acronym to full name (same type, `ACRONYM_MIN = 3`). Each hit must also pass `passes_hard_invariants`. A hit merges with score 1.0. These decisions have no `candidates` trace. Gate 1 does not match through an excluded alias of the candidate, and the alias step does not match a candidate through a new alias that is the name of another entity ([EXTRACTION.md](EXTRACTION.md) §4.7).
2. Candidate collection: one embedding, vector search (limit 16) and FTS (limit 8). Vector hits at or above the borderline threshold are candidates. Lower hits go to the relational or multi-hop candidate lists. FTS hits have no cosine score.
3. Gate 2: `passes_hard_invariants` rejects a candidate (outcome `invariant_reject`).
4. Gate 3: score at or above the auto threshold merges (outcome `auto_merge`, stage `high_confidence_vector`).
5. Gate 4: the System 2 judge, at most `MAX_JUDGE = 3` calls for each entity. `judge_same` merges (stage `borderline_llm_judge`). `judge_different` keeps the candidate as a relational candidate. Over the limit, the outcome is `judge_cap`. Without a judge function, the outcome is `no_judge`. The judge calls of one entity run at the same time on worker threads (`judge_workers`, the `max_concurrency` of the provider, else `MAX_JUDGE`; owner decision 2026-12-07). The decision and its record are those of the calls in sequence: the first `judge_same` in candidate order merges, the candidates after it are `not_reached`, and an error of a call after it is not raised. With `judge_workers=1` the calls are in sequence and stop at the merge.
6. No merge: a new entity, stage `no_match`, decision `CREATE_NEW`.

Thresholds come from settings `sim_tier_auto_merge` (0.93), `sim_tier_borderline` (0.72), `sim_tier_relational` (0.70), `sim_tier_multihop` (0.55), and `vector_adaptive_centering` (`_get_tier_thresholds`). Values in parentheses are the defaults in `src/claire/core/config.py`.

### 2.3 Candidate trace [code]

When the candidate loop starts, `_finish` writes:

- `candidates`: one entry for each candidate (at most 16 vector + 8 FTS). Keys: `id`, `origin` (`vector`, `fts`, or `reference`: the agent payload names the candidate by `entity_id` and the searches did not find it), `score` (`null` for FTS and `reference`), `outcome`, `name`, `type`, `cand_obs_count`, `judge_ms` (judge calls only), `jev_noul` (when Jev answered), `decisions_noul` and `decisions_noul_context` (when the Gemini Decisions shadow answered, §5.6). Candidates after the deciding one get `not_reached`; they keep `name` and `type` (before 2026-11-20 they had none).
- Outcome values: `invariant_reject`, `auto_merge`, `judge_same`, `judge_different`, `agent_unanswered` (agent path: the payload has no answer to the same-entity request; the resolver does what it does with `judge_different`), `judge_cap`, `no_judge`, `not_reached`. Old records can have `jev_filtered` and `jev_hybrid_auto_merge` (removed modes, §5.4).
- `input_snapshot`: `name`, `type`, `aliases`, `observations`, `provisional` of the new entity.
- `gate_params`: `auto`, `borderline`, `relational`, `max_judge`, `adaptive_center`, `embedding_dim`, `embedding_hash_fallback`.
- A judge merge of an FTS-only candidate stores `score=None` and the reason "Judge confirmed SAME (FTS candidate, no vector score)".

### 2.4 Rollback [code]

- `_execute_reversible_merge` stores `rollback_payload` with `target_entity_id`, `added_aliases`, `added_observations`, `added_source`, `prev_type`. It does not store moved relations or a snapshot of a removed entity.
- When they are not empty, the payload also has `excluded_aliases` (the aliases that an alias exclusion kept out) and `refused_aliases` (a list of `{"alias", "other_id"}`: the aliases that the admission check kept out because they are the name of entity `other_id`). The create step writes `refused_aliases` in the payload of its `CREATE_NEW` decision. These aliases were never added, thus `rollback_resolution` does not remove them, and `Provenance` (`decision.py`) does not count a refused alias as given to the entity. Keys: `EXCLUDED_ALIASES_KEY`, `REFUSED_ALIASES_KEY`.
- The alias correction has its own rollback of one action (`rollback_action` in `src/claire/extract/alias_correction.py`; `POST /api/v1/kbs/{kb}/alias-correction/actions/{id}/rollback`, `claire alias-correction rollback`): it restores the alias of the action and removes its exclusion. A removed alias comes back only when a remaining source of the entity gave it.
- `rollback_resolution` removes the added aliases, observations, and source from the target entity and restores `prev_type`.
- `POST /resolution/rollback` (role `owner`, `src/claire/api/security.py`) takes `document_id` and `entity`, rolls back the first matching `MERGE` decision, and marks it `ROLLED_BACK`.
- The web UI does not call it. The rollback button in the decision stream is disabled, and `triggerRollback` shows the message `ws.stream.rollback_off_hint` ("The atomic rollback is not tested, thus it is off for safety.").
- Document merge (`merge_documents` in `src/claire/store/db.py`) deletes the loser documents. It writes no tombstone.

### 2.5 Relation judgement record [code]

- The cross-link step ([EXTRACTION.md](EXTRACTION.md) §6) writes `documents.meta["relation_log"]` for the jobs of all accounts: one entry for each evaluated pair. A new run of the document replaces the list.
- Entry: `a_id`, `a_name`, `a_type`, `b_id`, `b_name`, `b_type`, `score`, `timestamp`, `judge`, `edge_added`, and optional `edge_reject` and `shadow`.
- `judge`: `status` (`ok`; `error` when the judge call raised; `agent_unanswered` on the agent path when the payload has no answer to the cross-link request, and then no edge is added) and `judge_ms`; with `ok` also `has_relation`, `relation_type`, `direction`, `confidence`, `reason` (at most 300 characters), and `relation_class` (the result of `classify_relation_type`) when the judge gave a relation.
- `edge_added`: the edge is in the graph. `edge_reject`: the code of the TBox check that refused the edge (`tbox_domain_violation`, `tbox_cycle_detected`, ...), or `entity_missing`.
- `shadow`: the answer of the Gemini Decisions shadow for the pair (§5.6): `rel_noul`, and `type`, `type_confidence`, `direction`, `direction_confidence` when present. `documents.meta["relation_shadow"]` has the record of the request: `engine`, `role`, `model`, `status`, `questions`, `answered`, `latency_ms`, `input_tokens`.

---

## 3. Heatmap matrix [code]

- After resolution, the pipeline calls `evaluate_decision_matrix`. It always returns `build_fallback_matrix`: rows are the extracted entity names; columns are at most 30 candidates (decision candidates first, then relational and multi-hop candidates, then other entities). Cell values come from the recorded decision scores, then name equality, containment, token overlap, and `difflib` ratio. `generated_by` is always `fallback_vector`.
- Jev never makes the heatmap. Old documents can have `generated_by: "jev"`; those came from a removed local stub, not from Jev (`HEATMAP_GENERATOR_NOTES` in `src/claire/ops/graph_bundle_review.py`).
- Storage: the pipeline writes the matrix to `documents.meta["heatmap_matrix"]` and sends a progress event with `stage: "heatmap_matrix"`.
- Active ingest: the active ingest record (`src/claire/ingest/active.py`) also holds the matrix while the ingest runs.
- Browser: `app.js` keeps the matrix in `sessionStorage` key `doc_matrix_<id>` and shows it during ingest (`renderHeatmapMatrix`). `reader.js` shows a banner above the document until the user confirms it. The banner also reads the matrix from the document data when the session key is absent.
- Confirmation (`confirmPurgeMatrix`): a user who can write calls `POST /document/matrix/purge` (role `owner`, body `{id}`). The route removes `heatmap_matrix` from `documents.meta` (`purge_document_matrix` in `src/claire/store/db.py`) and from the active ingest record (`purge_active_matrix`). The browser removes the session key and sets the flag `doc_matrix_confirmed_<id>` in `sessionStorage`, the account storage, and `localStorage`. The document purge route also calls `purge_active_matrix` for the purged documents.
- Thus the matrix stays in the database from the end of the ingest until the first confirmation by a writer. A reader without write permission only hides it in the browser.

---

## 4. Decision stream view [code]

- `GET /resolution/decisions` (role `read`): query `limit` (1 to 500, default 100) and `offset`. `get_all_resolution_decisions` reads the 200 newest documents that have a `resolution_log`, flattens their decisions, and sorts them newest first.
- The center view `stream` (`#streamwrap`, `renderDecisionStreamCenter`) lists the decisions with filters `ALL`, `MERGE`, `CREATE_NEW`, `ROLLED_BACK`. The document context panel opens it when the document has decisions.
- The home card "recent decisions" (`renderHomeDecisions`) shows only when the theme has `decision_stream_enabled === true` (`isDecisionStreamEnabledForActiveTheme`). No server code sets this field, thus the card never shows.
- [decision] [`IMPLEMENTATION_STATUS.md`](IMPLEMENTATION_STATUS.md) §2 says that the decision stream pages are off for all themes and can be removed.

---

## 5. TypeSafe AI Jev evaluation

### 5.1 Activation [code]

- `make_jev_shadow` returns an evaluator only when all are true: the job is of the server administrator account (`is_admin` or `server_admin`: with the server credentials or with the personal key of the administrator; members get `None`), `enable_jev` is on, and `jev_api_key` is not empty. `settings_for_context` keeps the Jev settings only for a context with `server_admin=True`; a member copy has `enable_jev=False` and no Jev key. Settings: `CLAIRE_ENABLE_JEV`, `CLAIRE_JEV_API_KEY`, `CLAIRE_JEV_BASE_URL`, `CLAIRE_JEV_TIMEOUT` ([`ENVIRONMENT_VARIABLES.md`](ENVIRONMENT_VARIABLES.md)), and the `jev` block of `data/providers.json` (`enabled`, `api_key`, `base_url`, `timeout`, `model`; `ProviderManager`).
- The old keys `mode`, `filter_threshold`, and `auto_merge_threshold` of the `jev` block (`RETIRED_JEV_KEYS`) have no effect: a stored value stays in the file, and a value in a `PATCH /providers` request is not stored. [decision] owner, 2026-11-20.
- `jev_model` default `jev-latest`. The model is set only in the web UI ([`PROVIDERS.md`](PROVIDERS.md)).
- One evaluator is kept for the current settings, thus the circuit state stays across documents.

### 5.2 Request and response [code]

- `JevClient.systemone`: `POST {base_url}/systemone` with `Authorization: Bearer <key>`, body `{model, state, questions}`. No retry.
- `build_same_entity_request`: one `noul` question for each candidate (keys `c1`, `c2`, ...), at most `SHADOW_MAX_CANDIDATES = 24`. `entity_snapshot` keeps at most 10 aliases and 6 observations of 280 characters.
- `parse_noul_answers` reads `answers.<key>.noul`, skips missing and non-finite values, and clamps to 0..1.
- Status values in the record: `ok`, `partial`, `http_<code>`, `timeout`, `network`, `bad_response`, `circuit_open`, `no_candidates`, `error`. `error` keeps at most 200 characters of the response body.
- Circuit: after 3 failures in sequence, calls stop for 600 s (`CIRCUIT_FAILURE_THRESHOLD`, `CIRCUIT_COOLDOWN_S`).
- Calls run in a shared pool of 4 threads. The threads do HTTP only; they do not touch the database. `collect` waits at most `timeout + 1` s and never raises.
- Jev calls are not written to `telemetry.db`. Latency and tokens are only in the decision record.

### 5.3 Shadow role (the only role) [code]

- The resolver reads all candidates before the loop, so that a merge does not change the Jev input.
- It submits all candidates in one request before the loop (also the candidates that Gate 2 rejects later), and collects the result in `_finish`. The call runs at the same time as the judge.
- The result changes no decision. It goes to `decision.shadow` (with `role: "shadow"`) and `candidates[].jev_noul`.
- A candidate that the loop did not reach (`not_reached`) keeps its name and type in the trace (pre-merge state).

### 5.4 Removed filter and hybrid modes [decision]

- Owner decision 2026-11-20: Jev has no decision role, whatever the administrator selects. The filter and hybrid modes (2026-11-15) are removed from the code and from the console. Reason: the evaluation of 2026-11-20 ([`JEV_EVALUATION.md`](JEV_EVALUATION.md)) did not show the precision for a decision role.
- [measured] The filter mode was used in production from 2026-11-16 to 2026-11-18. Records of that time keep the outcome `jev_filtered`; their `shadow` record has no `role`. The bundle gives them `jev_role = "filter"` (§6.2).

### 5.5 Entity pair review (schema v38, v72) [code]

Design: [`JEV_SHADOW_EVALUATION_DESIGN.md`](../design/JEV_SHADOW_EVALUATION_DESIGN.md) section "Routine evaluation". The backend is ready; the frontend (a page and a request in a popup) comes later.

- **One rule** (`same_entity_rule.py`, version `2026-11-20`). The Jev criteria, the LLM judge prompt (`judge_same_entity_prompt`, rules 3 and 4), the pre-label, and the rule text of the review API use the same text. [decision] owner, 2026-11-20.
- **Queue** (`queue_reasons`). A candidate pair of a decision with a shadow record (Jev or Gemini Decisions) goes to `pair_review_items` for one or more reasons, in this order: `disagree` (the probability of one shadow engine ≥ 0.5 and judge different, or < 0.5 and judge same), `invariant` (one engine ≥ 0.5 and Gate 2 rejected the pair), `merged` (the decision merged the pair), `near_variant` (the words of one name contain the words of the other, the names share at least half of their words, or they differ only in a version or edition mark), `sample` (about 5% of the other pairs with a probability of one engine, by a hash of the key). The engines are Jev, and the `plain` and `context` requests of Gemini Decisions. The pipeline adds the items after it writes `resolution_log`, only when the Jev shadow or the Gemini Decisions shadow ran; the item keeps the pre-merge snapshot of the candidate (`ResolutionResult.candidate_snapshots`, in memory only, not in `resolution_log`; `snapshot_source='decision'`). The step v38 makes items once from the old records with the candidate state of that time (`snapshot_source='current'`).
- **Who gives a verdict.** Each signed-in account, for the items of the knowledge bases that it can read (`_kb_decide(..., "read")`). [decision] owner, 2026-11-20: the verdicts of the administrator and the moderators alone are too few. A member never sees an item of a private knowledge base of another account.
- **Pre-label from the shadow** (schema v72). For a pair with a `plain` answer of the Gemini Decisions shadow, the item gets that answer as its pre-label at insert (`prelabel_noul`, `prelabel_confidence = max(p, 1 - p)`, `prelabel_status = 'ok'`): the `plain` request and the pre-label request are one builder (`decisions_prelabel.build_pair_request`). The item also keeps `decisions_noul_context`. `report` has the block `decisions_context` (items, the cells against the consensus label, the agreement with the judge).
- **Pre-label** (`decisions_prelabel.prelabel`). When `GET /api/me/pair-review/items` gives an item without a pre-label, the server asks the Gemini Decisions API (`gemini-decision-1`, `client.decisions.create`, server Gemini key of the live settings) first: one request for each decision, one `noul` question for each item, criteria of the one rule. The answer goes to the item (`prelabel_noul`, `prelabel_confidence`, `prelabel_status` `ok`, `no_key`, `error:no_answer`, or `error:<type>`). An API error or a network error of the call gives `error:<type>` and does not stop the answer; any other error is a fault and the request fails. No paid-tier rule: [decision] owner, 2026-11-20 — the data is public information, and the use of the inputs to improve the products is acceptable.
- **Blind share** (`is_blind`). For 3 of 10 pairs of item and account (a hash), the item has `prelabel: null` and `prelabel_hidden: true` until the account gives a verdict. [decision] owner, 2026-11-20.
- **Verdicts** (`set_verdict`, `delete_verdict`). `same`, `different`, or `unsure`, an optional note of up to 500 characters, one for each item and account; a new verdict replaces the old one. The row keeps the blind flag and the rule version.
- **Consensus** (`consensus`). An item has a label when it has at least 2 verdicts `same` or `different` and at least 2/3 of them agree; `unsure` does not count. An item with a label does not go to more accounts. Order of the items for an account: items one verdict short of a label first, then the reason order above, then the oldest.
- **Report** (`report`; `GET /api/admin/pair-review/report`, `claire pair-review report`). Only labels by consensus count. Items (by reason, with label, positives), verdicts (accounts, blind), Jev for each model version (TP, FP, FN, TN, precision with the 95% Wilson lower bound, recall, false-positive rate at 0.5, 0.7, 0.9; latency p95), the LLM judge on the same items, false merges of the pipeline, the pre-label against the label and its agreement with the judge, and the agreement of single verdicts with the pre-label for blind and shown items (anchoring check). The gate part gives the positives now against the 150 that the gate needs. The report changes no role.
- **Duplicate judgements of the alias correction** (reason `alias_collision`). A sweep proposal `duplicate` makes one item (`insert_alias_collision_item`): `new_entity` is the snapshot of the holder X and `candidate_id` is Y, as they are now (`snapshot_source='current'`); `document_id` is the latest source document of X; `seq` is the negative case ID, thus it never collides with a decision of a resolution log. When X has no stored source document, there is no item, and the next sweep tries again. The item has no Jev score. Verdicts and consensus are as above; the case view shows the label (`alias_collision_item`). Nothing merges.
- **Report of `alias_collision` items.** `report` keeps these items out of all Jev numbers, the gate count, and the pre-label comparison. They have a separate block `alias_collision` (`total`, `with_consensus`, `positives`); `claire pair-review report` prints it in one line.
- **Deletion.** An item goes with its document and its knowledge base (foreign keys); a verdict goes with its item and, in the data cleanup of a removed account, with its account (`accounts._gc_account_disk_artifacts`).
- [unverified] The calibration of the pre-label probabilities (vendor claim). The share of the 5% sample that has positives.

### 5.6 Gemini Decisions shadow (schema v72) [code]

Design: [`DECISIONS_SHADOW_DESIGN.md`](../design/DECISIONS_SHADOW_DESIGN.md). Module `src/claire/extract/decisions_shadow.py`.

- **Activation** (`make_decisions_shadow(conn, settings)`). The switch is the server setting `decisions_shadow.enabled` (`server_settings`, read at use time; the step v72 writes `0`). The key is `Settings.server_gemini_api_key`: the Gemini key of the server, also on the settings copy of a member job (`settings_for_context`). Thus the shadow runs for the jobs of all accounts and never with the key of a member. [decision] owner, 2026-12-07. Without the switch or without the key there is no evaluator. One evaluator for each key keeps the circuit state.
- **No decision effect.** The calls run on a shared pool of 4 threads that do HTTP only. `collect` waits at most `timeout + 1` s (timeout 15 s) and never raises. No retry. After 3 failures in sequence the calls stop for 600 s (`circuit_open`); a safety block is not a failure.
- **Status values**: `ok`, `partial`, `blocked:<reason>`, `http_<code>` (for example `http_429`), `error:<type>`, `timeout`, `circuit_open`, `no_candidates`, `no_context`, `no_pairs`. A failed call also records `error`: at most 200 characters of the exception text.
- **SDK client.** `decisions_prelabel._client_create` returns a function that holds its `genai.Client`: `Client.__del__` closes the HTTP client, thus a bound method alone fails after a garbage collection. The pre-label, the alias correction sweep, and the shadow use this one factory. [measured] Before the fix (production 2026-12-07 to 2026-12-11) each call failed with `RuntimeError` "Cannot send a request, as the client has been closed." ([`JEV_EVALUATION.md`](JEV_EVALUATION.md) §3).
- **Entity judgement.** `resolve_or_create` submits two requests where it submits the Jev request (pre-merge candidates, at most 24): `plain` (new entity and candidates) and `context` (the same and `source_document`: the title and at most 3 windows of at most 400 characters of `raw_text` around the name or an alias of the new entity; without an occurrence the status is `no_context`). `_finish` writes `decision.decisions_shadow` (`engine`, `role`, `model`, and for `plain` and `context`: `status`, `questions`, `answered`, `latency_ms`, `input_tokens`; `context` also `windows`) and the two probabilities of each candidate. `model_lineage.decisions_shadow` has `enabled`, `role`, `evaluated`, `status`, `model`.
- **Relation judgement.** The cross-link step submits one request for each document before the judge calls: for each pair `p<n>_rel` (`noul`), `p<n>_type` (`choice`), `p<n>_dir` (`choice`: `forward`, `backward`, `bidirectional`). The type options are the TBox relation types without `related_to` that `validate_relation` permits for the two entity types in one direction or the other, with the TBox descriptions; with fewer than 2 options the type question is left out. The input has the context text of the judge. The answers go to `relation_log[].shadow` and the request record to `documents.meta["relation_shadow"]` (§2.5).
- **Console.** Card `#lab-decisions` on `/laboratory/shadows` (`GET`, `PUT /api/admin/laboratory/decisions-shadow`, `admin_audit` `decisions_shadow_settings`). `/support/pipeline` has one row for each account that tells what goes to Google.

---

## 6. Graph bundle

### 6.1 Bundle [code]

- Create: `./cb-manuscript app export-graph [-t THEME] [-o PATH] [--json]` (`uv run claire export-graph ...` for dev) or `POST /support/graph-bundle` (scope `owner`, capability `settings`). Personal KB owners and shared KB moderators or admins can call it (Section 6.3). Alternatively, call `POST /api/me/data-bundles` on `/support/bundles` for own personal KBs, moderated shared KBs, or all KBs (admin). `create_graph_bundle` reads from the unified `settings.db_file` even when legacy `knowledge_bases.db_path` rows hold retired per-theme paths. Download: `GET /support/graph-bundle/…` (token only). A bundle expires after 24 hours (`GRAPH_BUNDLE_TTL_SECONDS`).
- Archive: `.tar.zst` with `manifest.json` and `graph_export.db`. `graph_export.db` has `entities`, active `relations` (`superseded_at IS NULL`, including `origin`, `rule_id`, `valid_from`, `valid_to`, and `recorded_at`), `documents` (`id`, `title`, `url`, `source_type`, `created_at`), and `review_*` tables. When the source database has `propositions` and `proposition_evidence`, `src/claire/ops/graph_bundle.py::create_graph_bundle` also exports active (`superseded_at IS NULL`) KB-scoped `propositions` and matching `proposition_evidence`. For shared knowledge bases, `src/claire/ops/graph_bundle.py::create_graph_bundle` filters `entities.observations` to visible provenance, limits `propositions` and `proposition_evidence` to visible documents and exported relations and observations, and recomputes exported `relations.origin`, `relations.rule_id`, `relations.valid_from`, and `relations.valid_to` from the exported visible `propositions`. It also has `contributions` (Section 6.3; empty for a personal KB) and `kb_metadata` (`kb_id`, `is_personal`, `knowledge_type`, `effective_knowledge_type`; the two types are NULL for a personal KB, which has no knowledge type). `entities`, `relations`, `propositions`, and `proposition_evidence` have the column `worldview` (`real`, `fictional`, or NULL for a unit that is not judged; KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 9). The worldview of an exported proposition with exported evidence rows (not `rule_inferred`) is the summary of these rows (`src/claire/ontology/inference.py::summary_worldview`); for a shared KB the worldview of an exported relation is the summary of its exported propositions.
- `manifest.json`: `bundle_version` (`src/claire/ops/graph_bundle.py::GRAPH_BUNDLE_FORMAT_VERSION` = `7`). Version `3` added `kb_id`, and `4` added `contributions`. Version `5` added `kb_metadata` plus `knowledge_type` and `effective_knowledge_type` in `manifest.json` and `src/claire/ops/graph_bundle.py::GraphBundleInfo`. Version `6` added `kb_layer_subscriptions` and `cross_layer_bridges`. Version `7` adds the column `worldview` of each unit; `knowledge_type` and `effective_knowledge_type` are null for a personal KB. It also has `kb_id`, counts, `shared` (true for a shared KB), and `contributions_count`. It ends with `graph_export_sha256` (hash of `graph_export.db`) and `review` (summary from `export_review_evidence`).
- Import: `./cb-manuscript app import-graph <bundle> [-t THEME] [--target-db PATH] [--json]` (`uv run claire import-graph ...` for dev; `src/claire/cli.py::cmd_import_graph`, `src/claire/ops/graph_bundle.py::import_graph_bundle`). `-t` defaults to `None` and stays optional for bundles of format `5` and later (the target is the `kb_id` of the manifest). For `v1`–`v4` bundles, the caller must pass `-t` because the bundle has no `kb_metadata`. `import_graph_bundle` enables `PRAGMA foreign_keys = ON`. It updates `documents` with `INSERT ... ON CONFLICT(id) DO UPDATE SET` (`Invariant T1`). On `entities` `id` conflicts in the target KB, `import_graph_bundle` merges `sources`, `observations`, `aliases`, and `props` (preserving `same_as` to `based_on` normalization for `"fictional"` targets via `src/claire/ops/graph_bundle.py::_merge_entity_props`), preserves `created_at` and non-provisional state, and rebuilds `entities_fts`. On `relations`, it resolves both `id` conflicts and `UNIQUE(kb_id, type, source_id, target_id)` natural-key conflicts in the target KB by merging `sources`, `props`, `confidence`, `provisional`, and temporal bounds (`src/claire/store/db.py::_merge_temporal_summary`) while enforcing `"asserted" > "cross_linked" > "rule_inferred"` origin precedence (clearing `rule_id` for `"asserted"` and `"cross_linked"`). Thus existing `propositions` and `proposition_evidence` rows survive bundle imports. It restores `relations` columns (`origin`, `rule_id`, `valid_from`, `valid_to`, `recorded_at`) when present in `graph_export.db`, and restores exported `propositions` (recomputing target-KB `src/claire/store/db.py::deterministic_proposition_id` via `src/claire/store/db.py::upsert_proposition` and clearing stale `contradiction_group_id`) and matching `proposition_evidence` (via `src/claire/store/db.py::add_proposition_evidence`). When `propositions` exists on the target DB, `import_graph_bundle` calls `src/claire/store/inference.py::reconcile_kb` atomically before commit to backfill older bundles that omit these columns or tables and to recompute inference and contradiction tags. A bundle without `kb_metadata` (format `4` or earlier) fails closed when `target_kb_id` is absent or the target KB row does not exist. A bundle with `kb_metadata` makes a target KB row that does not exist: a personal KB without a knowledge type, or a shared KB with the declared type.
- Import firewall (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 9; `src/claire/ops/graph_bundle.py::_import_worldview_plan`, before a write). The declared type of a bundle is the knowledge type of a shared source KB (`kb_metadata.is_personal = 0`). A personal source and a bundle without `kb_metadata` declare no type; the value of a bundle of format `5` or `6` for a personal KB is a derived value of the old model and is not a declaration. A unit of a bundle of format `6` or earlier has no worldview: it is not judged. The effective worldview of a unit of the bundle is its worldview, else the declared type (U9).
  - Shared source and shared target: `src/claire/collaboration/worldview.py::check_shared_transfer` (`fictional -> real` raises `WorldviewFirewallError`, `worldview_firewall_blocked`).
  - Target `real`: an entity, a relation, or a proposition (not `rule_inferred`) without an effective worldview refuses the bundle (`worldview_unjudged`). Each proposition, relation, and evidence row with the effective worldview `fictional` is dropped. A `fictional` entity stays only when a kept proposition or a kept relation names it. The observation texts that only dropped propositions give leave `entities.observations` (for a `fictional` entity also each text without a kept proposition). When the bundle has statements (propositions, else relations) and none stays: `worldview_no_real_statement`.
  - Target `fictional`: each unit passes with its own worldview.
  - Personal target: each unit that is not judged takes the declared type when the bundle declares one; else each unit keeps its own worldview (also None).
  - The import writes the worldview of each kept unit. An entity that the target has keeps its first judgement (U8, `worldview.merged_entity_worldview`; the same ID for a `real` and a `fictional` entity is `ValueError`, I1). The result has `dropped_statements`. A bridge whose source entity has no effective worldview in the target, or that `check_bridge_worldview` refuses, is removed (`bridges_scrubbed`).
- When the effective worldview of an entity in the target is `"fictional"`, `src/claire/ops/graph_bundle.py::_normalize_fictional_entity_props` removes `entities.props["same_as"]` and stores valid authority IDs under `entities.props["based_on"]` (I2). Import skips the `review_*` tables and `contributions`. The result reports `bundle_version` (1 when absent) and `review_tables` (row counts). Format `v1`–`v4` bundles import when the caller specifies an existing target KB.
- The procedure that uses a bundle for graph checks in development mode: [`GRAPH_ENGINE.md`](GRAPH_ENGINE.md) §11.2.
- The review evidence has only the decisions and heatmaps of the exported documents (`_export_decisions_and_heatmaps`). The source database has the documents of all knowledge bases of the server, thus a document of another knowledge base never goes into the bundle.

### 6.2 Review evidence tables (`REVIEW_SCHEMA_VERSION = 6`) [code]

| Table | Content | Source |
| :--- | :--- | :--- |
| `review_meta` | Key-value JSON: `review_schema_version`, `generated_at`, `thresholds`, `pipeline` (schema 6 adds `decisions_shadow_enabled`), `coverage`, `embeddings`, `candidate_pairs`, `judge_calls`, `shadow`, `decisions_shadow` and `relation_judge` (schema 6), `pair_review` (the §5.5 report of the exported items), `alias_correction` (schema 5) | Settings and the sections below |
| `review_decisions` | One row for each `resolution_log` item: all record fields; JSON for `rollback_payload`, `candidates`, `input_snapshot`, `gate_params`, `shadow`, `decisions_shadow` (schema 6) | `documents.meta` |
| `review_heatmaps` | `generated_by`, row and column counts, thresholds, `created_at` | `documents.meta["heatmap_matrix"]` |
| `review_candidate_pairs` | `entity_a < entity_b`, `score`, `band` | Stored entity embeddings |
| `review_judge_calls` | `judge_same_entity` and `judge_relationship` calls: time, document, provider, model, input size, duration, status | `telemetry.db` |
| `review_shadow_pairs` | One row for each traced candidate of a decision with a `shadow` record: names, types, origin, vector score, outcome, `judge_ms`, `jev_noul`, Jev status and model, final stage and decision, `merged`, and (schema 3) `decided_at`, `jev_role`, `jev_latency_ms` | `documents.meta` |
| `review_decisions_pairs` (schema 6) | One row for each traced candidate of a decision with a `decisions_shadow` record: names, types, origin, vector score, outcome, `judge_ms`, `decisions_noul`, `decisions_noul_context`, `jev_noul`, the status and latency of the two requests, model, final stage and decision, `merged`, `decided_at` | `documents.meta` |
| `review_relation_judgements` (schema 6) | One row for each relation judgement (§2.5) whose two entities are in the bundle, without the reason text: the pair, score, judge status, answer and latency, `edge_added`, `edge_reject`, the shadow answer, and the status, model, and latency of the shadow request | `documents.meta["relation_log"]` |
| `review_pair_items` (schema 4) | The entity pair review items of the exported documents, all columns (§5.5; schema 6 adds `decisions_noul_context`) | `pair_review_items` |
| `review_pair_verdicts` (schema 4) | Their verdicts without the account and without the note: `item_id`, `contributor` (a number for each account in this bundle: 1, 2, ...), `verdict`, `blind`, `rule_version`, times | `pair_review_verdicts` |
| `review_alias_correction_cases` (schema 5) | The alias correction cases whose holder entity is in the bundle, all columns. `other_ids` and the snapshot keep only the entities of the bundle. `evidence` keeps, for each document of the bundle, the ID, the title, the extracted entity, and the count of the text windows, never the text | `alias_correction_cases` |
| `review_alias_correction_queries` (schema 5) | The requests of these cases: engine, model, status, answers, input tokens, latency, sweep | `alias_correction_queries` |
| `review_alias_correction_actions` (schema 5) | The actions of these cases. A `target_entity_id` outside the bundle becomes NULL; `before` and `after` keep only the entities and the source documents of the bundle; an account in `actor` or `rolled_back_by` becomes `contributor:<n>` | `alias_correction_actions` |
| `review_alias_correction_verdicts` (schema 5) | Their verdicts without the account and without the note: `case_id`, `contributor` (the same numbers as the actors), `verdict`, `action`, `target_entity_id` (NULL outside the bundle), times | `alias_correction_verdicts` |

Rules:

- **Failure isolation.** `_guarded` runs each section (decisions, candidate pairs, judge calls, alias correction). A failure writes `{"status": "error", "error": <exception type>}` and the bundle continues.
- **Secrets.** `pipeline` has only presence flags for `jev_api_key` and `gemini_api_key`. `_safe_url` removes user information, query, and fragment from `jev_base_url`. `raw_text` and embedding vectors are not exported.
- **Candidate pairs** (`_export_candidate_pairs`): only exported entities. Hash fallback vectors are removed (`looks_like_hash_fallback`) and counted. Only the most frequent dimension is used; the other dimensions are counted as `excluded_other_dim`. With adaptive centering, the group mean is removed. For each entity, the top 10 neighbours at or above the multi-hop threshold are kept, without duplicates. `band` is `auto_merge`, `borderline`, `relational`, or `multihop`. Back end: numpy in blocks of 256 rows; without numpy, pure Python up to 400 entities. More than 20,000 entities or a matrix over 128 MiB gives `status: "skipped"` with a reason.
- **Judge calls** (`_export_judge_calls`): `telemetry.db` opens read-only. Only rows whose `document_id` is in the exported documents are copied (theme isolation). Columns such as `output_snippet` and `error_message` are not copied. Successful calls without `document_id` are only aggregated in `unattributed_success` (count, duration p50/p95/max, input size p50/p95). Only the host CLI providers write telemetry rows; the Google AI Studio provider (also a personal key) writes none, thus its judge calls are not in this table (`judge_calls.coverage_note`). The judge latency of every provider is in `coverage.judge_latency_from_trace` (judged candidates, `judge_ms` p50 and p95 from the trace).
- **Jev role of a decision** (`_shadow_role`): the recorded `role`; else `filter` when a candidate has a filter-mode outcome (`jev_filtered`, `jev_hybrid_auto_merge`); else `unrecorded`.
- **Shadow summary** (`_shadow_summary`): decisions with a shadow record, decisions by role (`decisions_by_role`), counts by status and model, latency p50/p95/max, total input tokens, agreement with the System 2 judge at thresholds 0.5 and 0.9 (cells `both_same`, `both_different`, `jev_same_llm_different`, `jev_different_llm_same`), and the Jev "same" rate for each outcome.
- **Decisions shadow summary** (`_decisions_shadow_summary`): decisions with the record, models, and for `plain` and `context`: counts by status, latency p50/p95/max, input tokens, scored pairs, the agreement cells with the System 2 judge at 0.5, 0.7, and 0.9, the agreement cells with Jev at 0.5, and the "same" rate for each outcome.
- **Relation summary** (`_relation_summary`): the judge (counts by status, relations by class, edges added, edges refused by code, latency p50/p95) and the shadow (documents, counts by status, latency, input tokens, answered pairs, the presence agreement cells at 0.5, and the type and direction matches where the two say "relation"). The manifest `review` has `decisions_shadow_decisions` and `relation_judgements`.
- `coverage.heatmap_generator_notes` marks old `jev` heatmaps as stub output.
- **Alias correction** (`_export_alias_correction`): `review_meta.alias_correction` has `status` (`ok`, or `missing` for a database without the tables), the counts of cases, queries, actions, and verdicts, and the cases by status; the manifest `review` has `alias_correction_cases`. The scope is the scope of the bundle: for a shared knowledge base, only the visible documents and their entities (§6.3).

### 6.3 Bundle of a shared knowledge base [code]

Design: [SHARED_KNOWLEDGE_BASES_AND_THEMES_DESIGN.md](../design/SHARED_KNOWLEDGE_BASES_AND_THEMES_DESIGN.md) Section 13.2 ("a data bundle of a shared knowledge base: moderators and the admin").

- Routes: `POST /kb/{number}/support/graph-bundle` (scope `owner`, capability `settings` in `ROUTE_POLICY`; a member and a collaborator get 403 `kb_capability_required`), and `POST /api/me/data-bundles` (on `/support/bundles`, allowing active moderators for their shared knowledge bases and the server administrator for every knowledge base on the server). The registry records the account that made the bundle (`create_graph_bundle_route` / `data_create`), thus the bundle is in `GET /api/me/data-bundles` of that account (and the administrator lists and deletes all active data bundles across the server). The console controls are the card "Data bundle" (`#kb-bundle-card`) on the settings tab of `/moderation/kb/{number}` (`console_kb.js`) and the card "Data bundle" (`#data-bundles-card`) on `/support/bundles` (`console_features.js`).
- Content (`_shared_kb_scope`): a document is in the bundle when it is not hidden and its contribution is `visible`. This is the rule of a fork (design Section 9.8 rule 5): pending, hidden, rejected, removed, failed, and merging copies are not in the bundle. A moderator also sees the pending and hidden copies in the console, but the bundle has only the content that each reader sees.
- An entity is in the bundle when one of its source documents is in it; a relation when its two entities and one of its source documents are in it. `sources` keeps only the documents of the bundle.
- The table `contributions` (`_contribution_rows`) has one row for each document of the bundle: `number` (public number of the contribution), `document_id`, `origin`, `contributor_account` (the public number of the account with the credit; NULL for a deleted account and for an account of another server), `remote_credit` (the actor with the credit on another server), `remote_source`, `remote_source_kb`, `approved_at`, `contributed_at`, `revised_at`. It has no internal account ID, no display name, no reason of a decision, no reviewer, no curator, and no source document of a personal knowledge base.
- The CLI `./cb-manuscript app export-graph -t <kb>` (`uv run claire export-graph -t <kb>`) makes the same bundle for a shared knowledge base and prints the count of contributions.
- Tests: `tests/test_kb_bundle.py` (end-to-end: the roles, the content, the download, the registry; the bundle of a personal knowledge base has an empty table `contributions`), `e2e/kb_manage.spec.js` (the console control).

---

## 7. Limits for the reading of evidence

- [code] Decisions before the trace code have no `candidates`; `coverage.decisions_with_candidates` shows the coverage. Decisions before 2026-10-31 have no `shadow` record.
- [code] Candidate state in the bundle is the state at bundle time, not at decision time. `cand_obs_count` shows the observation count at decision time.
- [code] Offline candidate pairs compare stored entity embeddings, not the query embedding of the ingest. They only approximate the Gate 3 distribution.
- [code] A judge provider that fails returns `False`, so the trace cannot tell a failure from `judge_different`. Compare with `review_judge_calls.status`; for the Google AI Studio provider no such row exists.
- [code] `review_judge_calls` covers only the retention period of `telemetry.db` (about 30 days).
- [code] In one Jev request, all questions share one `state`. A single-candidate request (as in `scripts/verify_jev_system1.py`) can give different scores. [unverified] The size of this difference.
- [code] In one Gemini Decisions request the questions do not see each other, and Jev shares one `state`. A part of a score difference between the two engines can come from this.
- [code] The relation judge prompt lists 10 relation types with its own words; the shadow uses the TBox descriptions and only the types that the TBox permits for the pair.
- [code] Relation judgements before the record (2026-12-07) have no `relation_log`.
- [decision] The System 2 judge is not ground truth. People label pairs from this pool.

---

## 8. Tests

| Test | Scope |
| :--- | :--- |
| `tests/test_graph_bundle_review.py` | Review tables, hash fallback removal, dimension groups, pair bands, telemetry theme isolation and column list, secrets, import skips review tables, section failure isolation, shadow pairs and agreement cells, schema v3 manifest, `decided_at`, `jev_role`, `jev_latency_ms`, judge latency from the trace, role of a decision |
| `tests/test_safe_gating_resolver.py` | Gate order and candidate trace outcomes, `input_snapshot`, `gate_params`, judge calls of one entity at the same time with the decision of the calls in sequence |
| `tests/test_jev_shadow.py` | Request contract, `noul` parsing, error status, circuit, settings gate, accounts that get Jev (administrator with server credentials and with a personal key; no member), resolver integration (no decision change, pre-merge candidate state, Gate 1 makes no call, FTS merge `score=None`) |
| `tests/test_feature_routing_and_lineage.py` | Jev never changes a decision (low and high scores), Jev gets the candidates that Gate 2 rejects, `not_reached` keeps the name |
| `tests/test_schema_v38.py` | Entity pair review: queue reasons, one-time fill from old records, pre-merge snapshots from the resolver, verdicts, consensus, report, blind share, deletion with an account |
| `tests/test_decisions_prelabel.py` | Gemini Decisions pre-label: one request for each decision with the one rule, answers, failures, SDK resource |
| `tests/test_decisions_shadow.py` | Gemini Decisions shadow: the `plain` request is the pre-label request, the `context` request, relation types from the TBox, failure status and circuit, the evaluator for all accounts with the server key, no decision change, the ingest of a member end to end (decision record, relation record, pre-label of the review item, bundle tables), judge error and TBox refusal in the relation record |
| `tests/test_e2e_pair_review.py` | Members get items with pre-labels, give verdicts, consensus, private knowledge base, admin report, CLI report, bundle tables without accounts |
| `tests/test_alias_correction_resolver.py`, `tests/test_alias_correction_core.py`, `tests/test_alias_correction_sweep.py`, `tests/test_kb_bundle.py` | Exclusions and the admission check in the resolver and the rollback payload; actions, rollback, verify; duplicate judgement items and their report block; bundle tables of the alias correction and their scope |
| `tests/test_decision_stream_and_heatmap.py` | Decision record round trip, `fallback_vector` heatmap regardless of Jev settings, matrix purge from the document and the active ingest, purge route authorization |
| `tests/test_resolution_benchmark.py`, `tests/eval_resolution_benchmark.py` | Resolution benchmark harness (`src/claire/extract/benchmark.py`) |
