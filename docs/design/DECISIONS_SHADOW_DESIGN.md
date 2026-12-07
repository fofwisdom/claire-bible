# Gemini Decisions Shadow for the Entity Judgement and the Relation Judgement

- **Status**: Design. Not implemented.
- **Date**: 2026-12-07
- **Basis**: commit `08ab25c7`, schema 71. Review: [`GEMINI_DECISIONS_API_IDEAS.md`](../ideas/GEMINI_DECISIONS_API_IDEAS.md) §9. Measurements: [`JEV_EVALUATION.md`](../implementation/JEV_EVALUATION.md) §2.
- **Related**: [`JEV_SHADOW_EVALUATION_DESIGN.md`](JEV_SHADOW_EVALUATION_DESIGN.md), [`LABORATORY_DESIGN.md`](LABORATORY_DESIGN.md) (LB3, LB4), [`ALIAS_CORRECTION_DESIGN.md`](ALIAS_CORRECTION_DESIGN.md) §4.1 (the API), [`GRAPH_BUNDLE_REVIEW.md`](../implementation/GRAPH_BUNDLE_REVIEW.md) §2, §5, §6.2

## 1. Problem

- The same-entity judge uses 22 calls and 84 s for each document of the administrator account (2026-11-24 to 2026-12-07). The relation judge uses at most 10 calls for each document. [measured] and [code]
- `gemini-decision-1` answers many closed questions in one request, but it has no measurement with Claire data.
- The Jev shadow gave No-Go two times for a merge role. Jev does not get the source document; some positives are the same thing only in the context of the document.
- The relation judgement has no record. Thus a comparison of the relation judge with a second engine is not possible now.

## 2. Decisions

Owner decision, 2026-12-07: make a shadow for the entity judgement and a shadow for the relation judgement with Gemini Decisions.

The other items are decisions of the agent for this design. The owner can change them.

| ID | Decision | Reason |
| :--- | :--- | :--- |
| DS1 | The shadow has no decision effect. Merge or create, candidate order, judge calls, and edges are the same with or without it. | Same as Jev decision 2. |
| DS2 | HTTP only on worker threads, no database access there, no retry, no exception to the resolver or the pipeline. A circuit breaker of its own: 3 failures in sequence stop the calls for 600 s. A failure records a status. | Same as Jev decision 6. |
| DS3 | Only the jobs of the server administrator account (server credentials and the personal key of the administrator). | Same as Jev decision 9; the laboratory takes no member data (`LABORATORY_DESIGN.md` §3). See Q1. |
| DS4 | Key: the server Gemini key of the live settings (`gemini_api_key`), as the pre-label. Model `gemini-decision-1`. The record keeps the model of the response. | No new credential. |
| DS5 | Switch: the server setting `decisions_shadow.enabled` (`server_settings`, read at use time). The schema step writes the initial value off. The card is on `/laboratory/shadows`. | The pattern of the alias correction settings; LB3. |
| DS6 | Entity shadow: two requests for each decision. `plain` has the same input as the pre-label (`decisions_prelabel.build_request`: new entity and candidates). `context` has the same input and text windows of the source document. | `plain` against Jev compares the engines on the same input. `context` against `plain` shows the effect of the document. |
| DS7 | The `plain` answer is the pre-label of the entity pair review item of that pair. | Same engine, same input, same question. No second call; the new items get a pre-label without a reader. |
| DS8 | Each relation judgement gets a record, for all jobs. The record keeps a judge failure as its own status. | The record is local data. Design R7 of the Jev shadow: a failure is not an answer. |
| DS9 | Relation shadow: one request for each document, three questions for each pair (presence, type, direction). | The questions share one input; at most 30 questions. |
| DS10 | One rule text for relations in one place, for the judge prompt and for the shadow. | Else the comparison measures the rule difference (Jev design R6). |
| DS11 | A request that the API refuses for a rate limit records `http_429` and counts as a failure of the circuit. | The gaps show in the status counts. No queue, no wait. |

## 3. Entity shadow

### 3.1 Requests

- Time: where the Jev shadow submits now (`resolve_or_create`, before the candidate loop, with the pre-merge candidate snapshots, at most `SHADOW_MAX_CANDIDATES`). Collect in `_finish`.
- `plain`: `input` is the JSON `{task, new_entity, candidates}` and one `noul` question for each candidate, with the instructions and the criteria of `decisions_prelabel` (`PRELABEL_TASK`, `PRELABEL_INSTRUCTIONS`, `SAME_ENTITY_TRUE`, `SAME_ENTITY_FALSE`). Use one builder for the pre-label and the shadow.
- `context`: the same, and the key `source_document` in `input`: `{title, windows}`. `windows`: at most 3 windows of at most 400 characters of `raw_text` around the first occurrences of the name or an alias of the new entity (the window rule of `ALIAS_CORRECTION_DESIGN.md` §8.1). The instructions get the sentence "Use source_document as the context of new_entity." Without an occurrence there is no `context` request (status `no_context`).
- The resolver gets the windows from a function that the pipeline gives (`context_fn(name, aliases) -> list[str]`); the resolver does not read documents.

### 3.2 Record

- `ResolutionDecision.decisions_shadow` (new optional field):

```json
{"engine": "gemini-decisions", "role": "shadow", "model": "gemini-decision-1",
 "plain":   {"status": "ok", "questions": 8, "answered": 8, "latency_ms": 0.0, "input_tokens": 0},
 "context": {"status": "ok", "questions": 8, "answered": 8, "latency_ms": 0.0, "input_tokens": 0, "windows": 2}}
```

- `candidates[]` gets `decisions_noul` and `decisions_noul_context` when an answer exists.
- Status values: `ok`, `partial`, `http_<code>`, `timeout`, `network`, `bad_response`, `circuit_open`, `no_candidates`, `no_context`, `no_key`, `error`.
- `model_lineage` gets `decisions_shadow`: `{enabled, evaluated, status, model}`, as `set_jev`.

### 3.3 Entity pair review

- The pipeline adds review items when the Jev shadow or the Decisions shadow ran (now: only the Jev shadow). The queue reasons do not change.
- `pair_review_items` gets the column `decisions_noul_context REAL` (schema step 72).
- For a pair with a `plain` answer, the item gets `prelabel_noul`, `prelabel_confidence` (`max(p, 1 - p)`), and `prelabel_status = 'ok'` at insert. `GET /api/me/pair-review/items` then makes no call for it.
- `pair_review.report` gets a block `decisions_context` with the same cells as the pre-label block (against the consensus label, and the agreement with the judge).

## 4. Relation judgement

### 4.1 Record (all jobs)

`documents.meta["relation_log"]`: a list, one entry for each pair that the cross-link step evaluates (at most `max_relation_judges_per_doc`).

```json
{"a_id": "ent_…", "a_name": "…", "a_type": "…", "b_id": "ent_…", "b_name": "…", "b_type": "…",
 "score": 0.71, "timestamp": 0.0,
 "judge": {"status": "ok", "has_relation": true, "relation_type": "uses", "relation_class": "uses",
           "direction": "forward", "confidence": 0.9, "reason": "…", "judge_ms": 0.0},
 "edge_added": true,
 "shadow": {"rel_noul": 0.0, "type": "uses", "type_confidence": 0.0, "direction": "forward", "direction_confidence": 0.0}}
```

- `judge.status`: `ok`, or `error` when the call raised (now the pipeline changes an exception to "no judgement"). `relation_type` is the answer of the judge; `relation_class` is the result of `classify_relation_type`. `reason` keeps at most 300 characters.
- `edge_added` is false when the judge said no, when the type has no class, or when the edge was there.
- `shadow` is absent when the shadow did not answer for the pair.
- `documents.meta["relation_shadow"]`: `{engine, role, model, status, questions, answered, latency_ms, input_tokens}` when the shadow ran.

### 4.2 Shadow request

- Time: before the judge calls of the cross-link step start; collect after them.
- `input`: the JSON `{task, context, pairs}`. `context` is the context text that the judge gets (document title and the first 300 characters of the summary). `pairs.p<n>` is `{a, b}` with name, type, at most 5 aliases, and at most 5 observations for each entity (the fields of `RelationCandidate`). `task` has the sentence for the worldview (`real` or `fictional`) from the rule text.
- Questions for each pair:

| Key | Type | Instructions | Criteria |
| :--- | :--- | :--- | :--- |
| `p<n>_rel` | `noul` | Is there a direct and meaningful relationship between pairs.p<n>.a and pairs.p<n>.b? | True and false descriptions from rule 1 of the judge prompt (co-occurrence and a broad domain are not a relation). |
| `p<n>_type` | `choice` | Which relation type holds between pairs.p<n>.a and pairs.p<n>.b? | The 10 relation types with their descriptions. |
| `p<n>_dir` | `choice` | Which direction has the relation? | `forward` (a to b), `backward` (b to a), `bidirectional`. |

- The probabilities of a `choice` sum to 1 also when no option fits. Thus `type` and `direction` have a meaning only when `rel_noul` says yes.

### 4.3 Rule text

New module `src/claire/extract/relation_rule.py` (as `same_entity_rule.py`): `RELATION_RULE_VERSION`, the true and false descriptions of presence, the map of the 10 relation types to their descriptions, the 3 directions, and the worldview sentences. `judge_relationship_prompt` builds its rules 1 to 3 from these values; its text for the model does not change in meaning.

## 5. Bundle and report

- `REVIEW_SCHEMA_VERSION = 6`.
- `review_shadow_pairs` gets `decisions_noul`, `decisions_noul_context`, `decisions_status`, `decisions_context_status`, `decisions_model`, `decisions_latency_ms`, `decisions_context_latency_ms`.
- New table `review_relation_judgements`: one row for each `relation_log` entry of the exported documents: `document_id`, `seq`, the entity IDs, names, and types, `score`, `decided_at`, the judge fields without `reason`, `edge_added`, the shadow fields, and the status, model, and latency of the document shadow. A row whose entity is not in the bundle is left out.
- `review_meta.decisions_shadow`: decisions with the record; for `plain` and for `context`: counts by status, latency p50, p95, max, input tokens; the agreement cells with the LLM judge at 0.5, 0.7, 0.9; the agreement cells with Jev at 0.5; the "same" rate for each outcome.
- `review_meta.relation_judge`: evaluated pairs, judge status counts, relations by class, judge latency p50 and p95; for the shadow: counts by status, latency, input tokens, the presence agreement cells at 0.5, and the type match and direction match where the two say "relation".
- `_pipeline_snapshot` gets `decisions_shadow_enabled`.
- The manifest `review` gets `decisions_shadow_decisions` and `relation_judgements`.

## 6. Console

- `/laboratory/shadows`: card "Gemini Decisions shadow" below the Jev card (`console_card`, `console_toggle_row`, `console_ui.py`): the switch, the state of the server Gemini key (set or not), the counts (decisions with the record and relation judgements with the record in the last 14 days), and the notice of Section 7. A change writes `admin_audit`.
- `/support/pipeline`: one row for the shadow next to the pre-label row (`fixed.pair_prelabel`).
- All texts come from the en and ko catalogs.

## 7. Data that leaves the server

With the switch on, for the jobs of the administrator account: names, types, aliases, and short observations of the new entity and its candidates; text windows of the source document (at most 3 of 400 characters for each decision); for the relation shadow, the document title, the first 300 characters of the summary, and the two entities of each pair. The data goes to Google with the server Gemini key. On the free tier Google can use the input to improve its products (accepted for the pre-label, owner decision 2026-11-20). The card says this (LB4). With the switch off, nothing goes.

## 8. Rate limits

Vendor values of 2026-12-07 for each project: free tier 200 requests and 50,000 tokens a minute, 10,000 requests a day; Tier 1 1,500 requests and 1M tokens a minute. One document uses about 10 decisions with 2 requests each and 1 relation request, about 50,000 to 70,000 tokens in the time of its ingest. On the free tier a part of the requests can get `http_429` (DS11). The alias correction sweep uses the same project.

## 9. Work units

| Unit | Content |
| :--- | :--- |
| DSH1 | `relation_rule.py`; `judge_relationship_prompt` uses it; `relation_log` in the pipeline with the judge status and the reason. |
| DSH2 | `src/claire/extract/decisions_shadow.py`: the evaluator (`submit`, `collect`, circuit, shared executor of 4 threads, timeout 15 s), the builders of the three requests, `make_decisions_shadow(settings)` with the gate of DS3 to DS5; the server setting and schema step 72 (the setting and the column of Section 3.3). |
| DSH3 | Entity shadow in `resolve_or_create` and the pipeline (`context_fn`, `decisions_shadow`, the two `noul` fields, `model_lineage`); the pre-label from the shadow and the report block. |
| DSH4 | Relation shadow in the cross-link step. |
| DSH5 | Review schema 6: columns, table, summaries, manifest. |
| DSH6 | Laboratory card, `/support/pipeline` row, catalogs. |
| DSH7 | Documents: `GRAPH_BUNDLE_REVIEW.md` §2, §5, §6.2, §7, §8; `EXTRACTION.md` (cross-link step); `PROVIDERS.md`; `SCHEMA_VERSIONING.md`; `IMPLEMENTATION_STATUS.md`; `docs/README.md`; the status line of this document. |

## 10. Tests

- Unit (module interfaces, I/O, external library): the three request builders against the SDK types; the status of each failure and the circuit; the settings gate (administrator with server credentials and with a personal key; no member; switch off; no key); the resolver with a fake evaluator (no decision change with low and high scores, pre-merge candidate state, Gate 1 makes no call, no `context` request without an occurrence); `relation_log` with a judge answer, a judge error, and an edge that was there; the pre-label of an item from the shadow; review schema 6 tables and summaries.
- End-to-end (one for each feature): an ingest of the administrator with a fake `create` function gives `decisions_shadow` and `relation_log` in `documents.meta`, a review item with a pre-label, and the rows in a graph bundle; `e2e/` spec: the card on `/laboratory/shadows` turns the switch on and off.

## 11. Evaluation

After 14 days of data: one run in [`JEV_EVALUATION.md`](../implementation/JEV_EVALUATION.md) with Jev, `plain`, `context`, and the LLM judge on the same pairs (thresholds 0.5, 0.7, 0.9, the filter simulation), and for the relations the agreement cells and a labeled sample. The gate does not change. A role needs a new owner decision.

## 12. Open question for the owner

- Q1: only the jobs of the administrator account (DS3), or also the jobs of members with the server key? More accounts give more pairs (knowledge base 3 had 33 decisions with candidates and no shadow). The alias correction already sends data of all knowledge bases (its decisions D3 and D7), but that decision was for the alias correction only.

## 13. Limits

- A probability without a reason. People who label a pair see the evidence, not a reason.
- One model version exists, with no pinning policy. The record keeps the model name of each response.
- In one request the questions do not see each other; the `plain` scores can differ from the Jev scores also for this reason (Jev shares one `state`).
- The relation shadow sees the same short context as the judge, not the source document.
