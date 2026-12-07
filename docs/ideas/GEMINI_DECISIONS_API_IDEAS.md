# Ideas: Gemini Decisions API for Closed-Set Judgements

- **Status**: Ideas only. They have no design for implementation. Do not implement from this document. A design starts only after an owner decision.
- **Date**: 2026-11-18
- **Basis**: commit `1632885b` (the production build has the same commit, schema v36). A graph bundle and an account-scope support bundle of 2026-11-18 from the owner. The Google blog post of 2026-11-11 and the AI Studio documentation of the Decisions API.
- **Related**: [`JEV_SHADOW_EVALUATION_DESIGN.md`](../design/JEV_SHADOW_EVALUATION_DESIGN.md), [`GRAPH_BUNDLE_REVIEW.md`](../implementation/GRAPH_BUNDLE_REVIEW.md), [`PROVIDERS.md`](../implementation/PROVIDERS.md), [`EXPANSION.md`](../implementation/EXPANSION.md)

---

## 1. Summary

The Gemini Decisions API can replace or support some LLM judgements of Claire. The order from the production data:

| Order | Target | Assessment |
| :--- | :--- | :--- |
| 1 | Relation judgement `judge_relationship` | Largest opportunity. No second engine exists. p50 is 15.7 s for each call. The shape (`noul` and `choice`) fits. The code does not keep the reason text, thus nothing is lost. The relation judgement has no decision record yet; that record must come first. |
| 2 | Entity resolution `judge_same_entity` | Best fit of shape, but Jev already removes the latency (p50 209 ms). Gemini is an alternative engine to compare with Jev. For each engine, only 2 positive pairs exist for an accuracy evaluation. |
| 3 | Watch classification `classify_watch` | p50 16.9 s for each new ingest. `noul` and `choice` can replace it. A wrong answer has a small effect. |
| — | Expansion gate `judge_gate`, `select_followups` | The shape fits, but the bundles have no data for them. Assessment is on hold. |
| — | Generation, theme judgement, content guard | Not applicable (Section 6). |

---

## 2. The API

The performance and price values are vendor claims. They are not verified.

- An endpoint for closed-set decisions. Model `gemini-decision-1`. The model scores the options in one forward pass and returns probabilities. It does not generate text.
- `POST https://generativelanguage.googleapis.com/v1beta/decisions`, header `x-goog-api-key`. Python: `client.decisions.create(...)`, `google-genai` 3.2 or later (the project has 3.3 or later).
- Request: `model`; `input` (one shared input: text, image, audio, video, PDF); `questions` (a map of 1 to 1,000 questions).
- Question types:

| Type | Use | Answer |
| :--- | :--- | :--- |
| `noul` | yes or no | `noul` (0.01 to 0.99), `confidence` |
| `choice` | one of 2 to 255 options | `choice`, `probabilities` for each option, `confidence` |
| `score` | ordered levels (2 to 255, 2 to 10 recommended) | weighted `score`, `probabilities` for each level, `confidence` |

- Context limit: 262,144 tokens for the shared input and all questions together. A limit for each question is not stated.
- **No reason text.** Output tokens are always 0.
- Latency (claim): 150 to 250 ms end to end, almost the same from 1 to 100 questions.
- Price: USD 0.10 for each 1M input tokens, output free. The shared input is billed one time for each request.
- Rate limits: free tier 200 RPM, 50,000 TPM, 10,000 RPD. Tier 1: 1,500 RPM, 1M TPM, 50,000 RPD.
- Not supported: Batch API, context caching, Flex and Priority inference.
- Errors: HTTP 400 for safety blocks (`safety`, `prohibited_content`, and others), 429 `RESOURCE_EXHAUSTED` for limits.
- Not stated: determinism, version pinning policy, data region.

### 2.1 Relation to Jev

The request format is almost the same as the Jev format. Thus the change is one more engine adapter, not a new function.

| Item | Jev (`src/claire/extract/jev.py`) | Gemini Decisions |
| :--- | :--- | :--- |
| Endpoint | `POST {base_url}/systemone` | `POST /v1beta/decisions` |
| Authentication | `Authorization: Bearer` | `x-goog-api-key` |
| Shared input | `state` | `input` |
| Yes or no criteria | `criteria.true`, `criteria.false` | `criteria.true_description`, `false_description` |
| Answer | `answers.<key>.noul` | `answers.<key>.noul`, `confidence` |
| Question types | `noul` (in the current client) | `noul`, `choice`, `score` |

---

## 3. Production Measurements

Production settings in the bundle: provider `antigravity` (administrator host CLI), model `gemini-3.8-flash` and later `gemini-4-hydrogen-medium`. A Gemini API key is set. Jev is on, model `jev-1.14.0`, role `shadow` at bundle time; the filter mode was used from 2026-11-16 to 2026-11-18 (331 `jev_filtered`).

### 3.1 Judge calls (graph bundle, 2026-09-27 to 2026-11-18)

| Call | Count | Daily median (max) | p50 | p95 | p99 | Total | Sum for each document p50 / max |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `judge_same_entity` | 1,963 | 35.5 (143) | 9.8 s | 12.9 s | 16.6 s | 5.6 h | 114 s / 532 s (sequential) |
| `judge_relationship` | 1,179 | 23 (79) | 15.7 s | 21.3 s | 28.0 s | 5.3 h | 139 s / 552 s (parallel) |

- Input size p50: 1,645 characters (same entity), 3,217 characters (relation).
- Failures: same entity 3 (2 CLI errors, 1 timeout); relation 6 (3 timeouts, 2 blocks, 1 CLI error).

### 3.2 One day of telemetry (support bundle, 12 documents)

| Call | Count | p50 |
| :--- | :--- | :--- |
| `extract_json`, `extract_summary` | 12, 12 | 47.5 s |
| `render_detail` | 13 | 44.4 s |
| `judge_relationship` | 22 | 18.3 s |
| `classify_paper` | 2 | 18.7 s |
| `classify_watch` | 6 | 16.9 s |
| `judge_same_entity` | 6 | 11.0 s |

### 3.3 Entity resolution

- 1,998 decision records: `no_match` 1,165, `exact_match` 759, `alias_match` 50, **LLM judge merge 20**, `acronym_match` 4. Thus about 1.0% of the 1,963 judge calls merged.
- Candidate outcomes: `invariant_reject` 607, `judge_different` 496, `judge_cap` 418, `jev_filtered` 331, `not_reached` 4, `judge_same` 2.

### 3.4 Jev shadow (2026-10-30 to 2026-11-18)

- 283 decisions, 1,795 candidate pairs, 0 failures, 1,653 pairs scored. Latency p50 209 ms, p95 509 ms, max 1,780 ms. Input tokens 610,996 (about 2,160 for each decision).
- Agreement with the LLM judge (477 judged pairs):

| Threshold | Both same | Both different | Only Jev same | Only Jev different |
| :--- | :--- | :--- | :--- | :--- |
| 0.5 | 2 | 473 | 2 | 0 |
| 0.9 | 1 | 475 | 0 | 1 |

- Filter simulation: below 0.2 (the current default), 460 of 475 `judge_different` pairs skip the judge and 0 of 2 `judge_same` pairs are lost. Below 0.5: 473 skip, 0 lost. Two positives give no evidence of recall.
- All 403 scored `judge_cap` candidates have a Jev score below 0.10.

---

## 4. Assessment of Each Target

### 4.1 Relation judgement (order 1)

- No second engine. Each call is an LLM call of 15 to 20 s. The total time is near the total of the same-entity judge.
- No loss of reason text: the cross-link step in `src/claire/ingest/pipeline.py` keeps type, direction, and confidence only.
- Shape: relation present → `noul`; 10 relation types → `choice`; 3 directions → `choice`. At most 10 candidates for each document (`max_relation_judges_per_doc`), thus one request with 30 questions.
- A calibrated probability can go to `relations.confidence`. Now the LLM writes its own number (mostly 0.85, 0.92, 0.95).
- Gap: no decision record for the relation judge (0 `cross_link` records). The count of "no relation" answers is unknown. Relations with confidence other than 1.0 after the first relation judge: 397. Bidirectional relations count two times and 1.0 values are not counted, thus the positive rate is only an estimate of about 30%.

### 4.2 Entity resolution (order 2)

- One `noul` question for each candidate. The Jev evaluation frame can be used again: shadow, filter, hybrid, circuit breaker, `review_shadow_pairs`, the agreement summary in bundles.
- Jev already removes the latency, thus the comparison is Gemini against Jev.
- Reasons for Gemini: the Jev p95 (509 ms) is a little above the gate of the design (p95 below 500 ms); one vendor (Google, key exists) makes the scope of Jev decision 11 (data goes to a third party in the United States) smaller; cost is very small (the Jev input of 611k tokens at the Gemini price is about USD 0.06 for all 283 decisions; tokenizers differ).
- Limit: only 2 positive pairs. A labeled sample of near variants (versions, editions, product and vendor) is necessary before a role grows.

### 4.3 Watch classification (order 3)

- One call for each new ingest, p50 16.9 s. Replacement: `noul` (watch) and `choice` (interval 1, 7, or 30 days).
- The short reason (`llm: ...`) is lost.
- Low risk: a wrong answer changes only the recheck schedule, and a failure does not stop the ingest (`ensure_watch_classification`).

### 4.4 Expansion gate (on hold)

- `judge_gate`: two `score` questions (relevance, quality) and one `noul` (same subject). `select_followups`: one `noul` for each link.
- The bundles have no data for these calls. The `same_subject_shadow` records with verdicts are in the production database only; they are good labeled data.
- The interpretation and reason of `judge_gate` show on the administrator review card and are lost on replacement. The `research` step before the gate uses most of the time, thus the latency gain is small.

### 4.5 Paper classification (low)

- Only `is_paper` can become `noul`. The author and title extraction is generation. Two calls instead of one give no gain.

---

## 5. Not Applicable

| Target | Reason |
| :--- | :--- |
| `extract`, `summarize`, `render_detail`, `compose_presentation`, `research` | Generation, not a closed-set decision. |
| Theme judgement (`theme_judgement.py`), automatic contribution (`auto_contribution.py`) | The design makes no LLM call on purpose. Results must be reproducible across federation. |
| Content guard (`ingest/fetchers/guard.py`) | Deterministic heuristics (principle A2). No reason to add a network call to each fetch. |
| Embeddings | Not a judgement. |

---

## 6. Constraints and Risks

1. **No reason text.** Where people read the reason (expansion review card, `interpretation`), use the API only as a filter or a shadow.
2. **Principle C2.** In the filter and hybrid modes, a failure records a status and the judge decides, as with Jev. If the API decides alone, a failure must fail the step and must not go to the LLM silently.
3. **Thresholds.** `noul` is in 0.01 to 0.99. The hybrid defaults (0.90 merge, 0.20 filter) are for Jev. Calibrate each engine.
4. **Data and tier.** The pricing summary says that free-tier input is used to improve products (not seen in the page text). Production needs a paid tier (Tier 1 or higher). The data region is not stated. A notice at the level of Jev decision 11 is necessary.
5. **Version pinning.** Only `gemini-decision-1` exists and the pinning policy is not stated. Check Jev decision 8 (pin the model during an evaluation).
6. **Account scope.** Jev is for administrators only. Gemini Decisions can run on the BYOK Gemini key of a member. Access for members is an owner decision.
7. **Capacity.** The free-tier limit (10,000 requests a day) is sufficient for the current load (max 143 + 79 calls a day).
8. **AGENTS.md.** The rule about instructions to an agent of another vendor applies to agents. A model API call from product code is in the same category as `GeminiProvider` now.

---

## 7. Possible Next Steps (owner decision for each)

1. **Relation judgement record.** For each cross-link judgement, keep an input summary, the LLM result (presence, type, direction, confidence), and the duration in the decision record and in the bundle. This gives evidence of relation quality, also without the Decisions API.
2. **Relation judgement shadow.** Send the same candidates to Gemini Decisions in one request, and keep the result next to the record. No decision effect.
3. **Second engine for entity resolution.** Add a Gemini adapter next to the Jev adapter. Ask Jev, Gemini, and the LLM judge about the same pairs and compare.
4. **Labeled sample.** Label near-variant pairs of entity resolution and pairs of the relation judge. The verdict method of the same-subject shadow is a model.
5. **Role.** After the sample, use the Go / No-Go gate (zero false merges, precision at least 98%, p95 below 500 ms) to select replace, filter, or reject for each engine.

---

## 8. Limits of the Measurements

- The judge call values are the telemetry rows in the bundle (from 2026-09-27).
- The support bundle is one day of one account. It does not show the whole server.
- The positive rate of the relation judge is an estimate from the relation table.
- The latency, accuracy, and price of Gemini Decisions are vendor claims, not measured with Claire data.
- Side finding (not about this API): Jev gave 0.97 to `Antrea CNI [Tool]` and `Antrea [Framework]`, but the type invariant rejected the merge. The type rule can block a real same entity.

---

## 9. Review of 2026-12-07: many questions in parallel for speed, judgement, and cost

Question of the owner: can `gemini-decision-1` with large parallel processing lower the extraction time, the judgement, and the cost? Basis: the graph bundles and the support bundle of 2026-12-07 ([`JEV_EVALUATION.md`](../implementation/JEV_EVALUATION.md) §2), build `ae811160`, and the Google documentation read on 2026-12-07. This section is a review, not a design.

### 9.1 What changed since Section 3

- The provider of the administrator jobs is the Gemini API, not the host CLI. The same-entity judge is faster: p50 3.6 s, p95 5.9 s (Section 3.1: 9.8 s). [measured]
- The same-entity judge is in sequence: 639 calls and 2,436 s in 29 documents of 14 days, thus 22 calls and 84 s for each document. [measured]
- The relation judge runs at most 10 pairs for each document with 2 workers (`max_concurrency` has no value in `GeminiProvider`). [code] Its time, and the time of `extract_graph`, `summarize`, and `render_detail` with the current provider, are in `documents.meta["model_lineage"]` only; no bundle has them. [unverified]
- `gemini-decision-1` has no measurement with Claire data. The two functions that use it have not run in production: 0 pre-labels for 603 review items, and 0 requests for 127 open alias correction cases. [measured]
- The Jev shadow gave No-Go again for a merge role, and the LLM judge had no error on the same 639 pairs ([`JEV_EVALUATION.md`](../implementation/JEV_EVALUATION.md) §2.5, §2.6). Jev and Gemini Decisions are engines of the same kind (a probability for a closed question, no reason).

### 9.2 The API on 2026-12-07 (vendor claims)

- Paid tier USD 0.10 for each 1M input tokens; free tier free, and its input is used to improve the products; no output tokens. The shared input is billed one time for each request.
- 1 to 1,000 questions in a request, 262,144 tokens for the input and all questions. The questions do not see each other. No reason text.
- "Latency stays nearly flat" with more questions. The pages give no number now (Section 2 had 150 to 250 ms).
- Rate limits for each project (RPM / TPM / RPD): free 200 / 50,000 / 10,000; Tier 1 1,500 / 1M / 50,000; Tier 2 5,000 / 4M / no limit. No Batch API, no context caching. Beta, one version, no pinning policy.
- Thus "parallel" has two parts. Many questions in one request are the function of the API. Many requests at the same time have the TPM limit: with a source document of 10,000 to 20,000 tokens as the shared input, the free tier permits 2 to 5 such requests a minute.

### 9.3 Assessment

| Target | Result |
| :--- | :--- |
| Extraction (`extract_graph`, `summarize`, `render_detail`) | Not applicable. These calls generate text; the API returns probabilities only. The extraction also writes observations and propositions with evidence. |
| Same-entity judge | The time can go from about 84 s to a few seconds for each document, with one request for each decision (the shape of the Jev shadow). The accuracy is not known. The source document can be the shared input, which Jev does not get; this can help the positives that are the same thing only in the context of the document (`JEV_EVALUATION.md` §2.7 item 5). [unverified] |
| Relation judge | One request with 3 questions for each pair (Section 4.1). The limit of 10 pairs for each document can then grow at almost no cost, but more pairs make more edges, and the relation judge has no decision record yet (Section 7 item 1). |
| `classify_watch`, `classify_paper` | One call for each ingest. A small gain. |
| Work on the whole graph, not at ingest | The best fit for many questions: the alias correction sweep and the pre-labels (implemented, not yet run), and a question for each stored candidate pair (`review_candidate_pairs`: 2,222 pairs in knowledge base 0; the limit of 262,144 tokens, not the limit of 1,000 questions, sets the number of requests: about 5 to 10 with the entity snapshots as the shared input) to find duplicates that the ingest did not merge. The answers go to the review queue; nothing merges. |

- Cost: the same-entity questions of the 14 days are about 0.66M tokens (the Jev count), thus about USD 0.07 on the paid tier and 0 on the free tier. The cost of the current LLM judge is not recorded (the Gemini API provider writes no token count). The judge prompts are short, thus the money is small in the two cases; the gain is time.
- Risk: a merge decision without a reason and without a measurement. The rule of Section 6 item 2 stays: when the API decides alone, a failure fails the step.

### 9.4 Possible order (owner decision for each)

1. Run the functions that exist in production (alias correction sweep, pre-labels). This gives the first measurements of `gemini-decision-1` with Claire data and needs no new code.
2. Add Gemini Decisions as a second shadow engine next to Jev (Section 7 item 3), with the source document as the shared input, and compare it with Jev and the judge on the same pairs. Positives are about 3 for each week, thus also replay the pairs that already have a label.
3. Record the relation judgements, then a shadow for them (Section 7 items 1 and 2).
4. A role (a filter before the judge first) only after these measurements.
