# Jev Evaluation Results

Basis: graph bundle `gb_20261120_111718_209fa41d` (2026-11-20, production, knowledge base 0) for §1; graph bundles `gb_20261207_040216_79bed5ef` (knowledge base 0), `gb_20261207_040228_28200361` (2), `gb_20261207_040234_fcade2e8` (1), `gb_20261207_040241_f193ca37` (3) and support bundle `sb_20261207_040110_06be1bdb` (2026-12-07, production, build `ae811160`) for §2 · Process: [`JEV_SHADOW_EVALUATION_DESIGN.md`](../design/JEV_SHADOW_EVALUATION_DESIGN.md) section "Evaluation" · Code: [`GRAPH_BUNDLE_REVIEW.md`](GRAPH_BUNDLE_REVIEW.md) §5

This document records the result of each run of the Jev evaluation process. Evidence tags follow [`PRINCIPLES.md`](../PRINCIPLES.md) F1: [measured], [decision], [unverified].

---

## 1. Run of 2026-11-20

### 1.1 Data [measured]

- Window: 2026-10-30 to 2026-11-18 (first and last decision with a Jev record).
- 283 decisions with a Jev record, all with status `ok`. 1,795 candidate pairs; 1,653 have a Jev probability. The other 142 pairs were not sent to Jev (in filter mode, only the borderline candidates go to Jev).
- Model: the setting is `jev-latest` (not pinned, design decision 8), but all 283 records show `jev-1.14.0`. Thus the run has one model version.
- Mode: shadow, then filter from 2026-11-16 to 2026-11-18 (331 `jev_filtered` pairs). Hybrid mode was not used (0 `jev_hybrid_auto_merge` decisions).
- No Jev record after 2026-11-18. Since 2026-11-19 the jobs of the administrator account use the personal key of the administrator, and that context does not call Jev (commit `b73e3ec`). Thus no new evaluation data comes in now.

### 1.2 Step 1: pairs [measured]

| Outcome | Pairs with a Jev probability |
| :--- | :--- |
| `judge_different` | 475 |
| `judge_same` | 2 |
| `invariant_reject` | 438 |
| `judge_cap` | 403 |
| `jev_filtered` | 331 |
| `not_reached` | 4 |

477 pairs have a judge answer (the design asks for at least 200). 1,176 pairs did not go to the judge.

### 1.3 Step 2: labels

- Labeler: an agent. Labels are not yet confirmed by the owner.
- Rule: the shared rule of the Jev criteria (`SAME_ENTITY_CRITERIA` in `src/claire/extract/jev.py`). SAME: the same referent with a different spelling, alias, abbreviation, translation, or name. DIFFERENT: different versions, releases, editions, or variants; a product and its vendor; a broad concept and a narrower one.
- Scope: all 1,653 pairs with a Jev probability (a full count, more than the design asks for). 541 pairs got a check of names, types, aliases, and observations: all pairs with Jev ≥ 0.2 (18), the pairs that the judge merged (2), the pairs with similar names (403), and a random sample (120, seed 20261120). The other 1,112 pairs got a check of names; no pair needed more data.
- Result: 3 SAME, 1 UNSURE, 1,649 DIFFERENT.

| Pair (new → candidate) | Jev | Outcome | Label |
| :--- | :--- | :--- | :--- |
| Antrea CNI (Tool) → Antrea (Framework) | 0.97 | `invariant_reject` | SAME |
| Orchestrator → Orchestrator in Google Antigravity | 0.90 | `judge_same` (merged) | SAME |
| 3.8 Flash → Gemini 3.8 Flash | 0.79 | `judge_same` (merged) | SAME |
| Data Center Investment → Data Center | 0.65 | `judge_different` | DIFFERENT |
| atenet-egress → Agent Gateway | 0.62 | `judge_different` | DIFFERENT |
| Astra (Tool, alias "GPT 아스트라") → GPT-6 Astra (Model) | 0.09 | `invariant_reject` | UNSURE (owner check) |

- Known suspect merges: the bundle has 21 merge decisions by the judge or by the vector gate. Only 2 of them have a Jev probability (the 2 rows `judge_same` above). Section 1.6 lists the others.

### 1.4 Step 3: measurements [measured]

Jev on all 1,653 pairs (3 positives):

| Threshold | TP | FP | FN | Precision (95% Wilson lower bound) | Recall |
| :--- | :--- | :--- | :--- | :--- | :--- |
| 0.5 | 3 | 2 | 0 | 0.60 (0.23) | 1.00 |
| 0.7 | 3 | 0 | 0 | 1.00 (0.44) | 1.00 |
| 0.9 | 2 | 0 | 1 | 1.00 (0.34) | 0.67 |

Jev and the judge on the same 477 judged pairs (2 positives):

| Engine | TP | FP | FN |
| :--- | :--- | :--- | :--- |
| Judge | 2 | 0 | 0 |
| Jev at 0.5 | 2 | 2 | 0 |
| Jev at 0.9 | 1 | 0 | 1 |

If the Astra pair is SAME, Jev recall on all pairs at 0.5 becomes 0.75. The judged pairs do not change.

| Item | Jev | Judge (`judge_same_entity`) |
| :--- | :--- | :--- |
| Latency | p50 209 ms, p95 509 ms, max 1,780 ms (one request for each decision) | p50 10.2 s, p95 13.0 s (each candidate) |
| Input | 610,996 tokens, 2,159 for each decision | 519 calls in the window, 966,938 characters, 1,863 for each call |

### 1.5 Step 4: gate

| Gate item | Result |
| :--- | :--- |
| Zero false merges | Fail at 0.5 (2 FP). Pass at 0.7 and 0.9. |
| Precision ≥ 98% | Not shown. With 3 positives and 0 errors, the 95% lower bound is 0.44. With zero errors, about 150 positives are necessary for a lower bound of 98% (rule of three). |
| p95 < 500 ms | Fail (509 ms). |

Result: **No-Go** for a role that decides a merge.

### 1.6 Step 5: role

- (a) Replace the judge: not supported. The positives are too few to show precision.
- Hybrid automatic merge (≥ 0.90): not supported, for the same reason. Hybrid mode was not used.
- (b) Filter before the judge: supported, with weak evidence.

| Filter threshold x | Judge calls skipped (of 477) | Positives lost |
| :--- | :--- | :--- |
| 0.1 | 448 | 0 |
| 0.2 (default) | 460 | 0 |
| 0.3 | 470 | 0 |
| 0.5 | 473 | 0 |

The lowest Jev probability of a positive is 0.79. Thus 0.20 keeps a large margin. A filter error causes a missing merge (a duplicate node that a later merge can repair), not a false merge. The evidence is 2 positives in the judged population.

### 1.7 Other findings

1. **Jev finds false invariant rejects.** Antrea CNI (Tool) and Antrea (Framework) are one thing (Jev 0.97), but the type check rejected the pair before the judge. In filter and hybrid modes the resolver does not ask Jev about invariant rejects, so this signal is lost there (design decision 3 is true only in shadow mode).
2. **The judge rule and the Jev rule are not the same.** The Jev criteria say that versions, editions, and broad and narrow concepts are DIFFERENT. The judge prompt (`judge_same_entity_prompt` in `src/claire/extract/prompts.py`) has no such rule. Under the Jev rule, these merges are suspect (owner check):
   - a different product: Gorgon Halo → Strix Halo; VMware Telco Cloud Infrastructure → VMware Telco Cloud Platform (vector gate, 0.932, 2026-11-19);
   - an edition or a narrower concept: Microsoft Outlook → Outlook for Windows; Modern Authentication → AD FS Modern Authentication;
   - a version into its family: Claude Mythos 5.1 → Mythos, Claude Mythos Preview → Mythos, Kimodo-SOMA-RP-v1.1 → Kimodo, CWE-bench v1 → CWE-Bench, Bones Rigplay 1 → Bones Rigplay.
   If the owner confirms them, the current pipeline also fails the gate item "zero false merges".
3. **Positives are rare.** 3 of 1,653 pairs (0.18%). One more evaluation of the same size does not change the gate result. A gate on precision needs a labeled set of near variants (design: versions, editions, product and vendor) of about 150 positives.

### 1.8 Open items for the owner

- Confirm the labels: the Astra pair, and the suspect merges in section 1.7 item 2. The step v38 puts the pairs of the shadow records into the entity pair review queue (the Astra pair with the reason `near_variant`), where a pre-label and the verdicts of people give the label ([`GRAPH_BUNDLE_REVIEW.md`](GRAPH_BUNDLE_REVIEW.md) §5.5). The nine suspect merges have no shadow record (they are older than the shadow, or from 2026-11-19 when the personal key context had no Jev) and do not go to the queue; the owner checks them in the decision stream.

### 1.9 Decisions after this run [decision]

- Owner, 2026-11-20: Jev has only the shadow role; the filter and hybrid modes are removed ([`GRAPH_BUNDLE_REVIEW.md`](GRAPH_BUNDLE_REVIEW.md) §5.4).
- Owner, 2026-11-20: the jobs of the administrator account call Jev also with the personal key of the administrator, so that evaluation data comes in again (§5.1 there).
- Owner, 2026-11-20: one rule for "same entity" (the rule of the Jev criteria) for the judge, Jev, the pre-label, and people; a routine evaluation with verdicts from all users who can read the knowledge base of an item (§5.5 there).

---

## 2. Run of 2026-12-07

### 2.1 Data [measured]

- Knowledge base 0: 563 decisions with a Jev record, all with status `ok`, all with model `jev-1.14.0` (the setting is `jev-latest`, not pinned). 3,659 candidate pairs; 3,534 have a Jev probability.

| Period | Role in the record | Decisions | Pairs with a Jev probability |
| :--- | :--- | :--- | :--- |
| 2026-10-30 to 2026-11-15 | `unrecorded` (shadow) | 197 | 1,277 |
| 2026-11-17 to 2026-11-18 | `filter` | 75 | 317 |
| 2026-11-24 to 2026-12-07 | `shadow` | 291 | 1,940 |

- The data comes in again since 2026-11-24 (decision of §1.9). From that day, each decision of knowledge base 0 that has candidates has a Jev record, except one document of 2026-11-24 with the outcome `no_judge`.
- The period to 2026-11-18 has 272 decisions now (283 in §1). The two `judge_same` pairs of §1.3 (Orchestrator, 3.8 Flash) are not in this bundle.
- Knowledge base 2 (shared): 24 decisions of 2026-11-01, 131 pairs with a Jev probability, no merge. Knowledge base 1 (shared): no Jev record. Knowledge base 3 (personal): 33 decisions with candidates (2026-11-28 to 2026-12-07), no Jev record. [unverified] The account of knowledge base 3; a member account gets no Jev (design decision 9).
- This section measures the new period (2026-11-24 to 2026-12-07, 29 documents) of knowledge base 0. 250 of its 1,940 pairs are pairs of two CVE numbers from one document.

### 2.2 Step 1: pairs of the new period [measured]

| Outcome | Pairs with a Jev probability | Jev ≥ 0.2 | Jev ≥ 0.5 |
| :--- | :--- | :--- | :--- |
| `invariant_reject` | 730 | 1 | 0 |
| `judge_different` | 633 | 18 | 3 |
| `judge_cap` | 545 | 2 | 0 |
| `not_reached` | 25 | 0 | 0 |
| `judge_same` | 6 | 6 | 5 |
| `auto_merge` | 1 | 1 | 1 |

639 pairs have a judge answer. Merges in knowledge base 0 since 2026-11-19: 228; 221 are Gate 1 merges (208 `exact_match`, 12 `alias_match`, 1 `acronym_match`), which Jev does not see; 6 are judge merges and 1 is a vector gate merge.

### 2.3 Step 2: labels

- Labeler: an agent, with the one rule (`same_entity_rule.py`, version `2026-11-20`). Labels are not confirmed by a person. The entity pair review has no verdict (§2.7 item 1).
- Scope: 28 pairs with Jev ≥ 0.2 or with a merge got a check of names, types, aliases, and observations. 98 pairs where a name or an alias contains the other, and 269 pairs where the names share words, got a check of names, types, and aliases. The other pairs (Jev < 0.2, no shared word) got no check.
- Result: 6 SAME, 2 UNSURE, 1,932 DIFFERENT.

| Pair (new → candidate) | Jev | Outcome | Label |
| :--- | :--- | :--- | :--- |
| AWS Bedrock → Amazon Bedrock | 0.94 | `judge_same` (merged) | SAME |
| Theo → Theo Browne | 0.82 | `judge_same` (merged) | SAME |
| AI services in VCF → Private AI Services | 0.82 | `judge_different` | UNSURE (owner check) |
| vSAN Witness Appliance → vSAN Witness | 0.78 | `judge_same` (merged) | SAME |
| Jetpack Compose → Compose | 0.75 | `judge_same` (merged) | SAME |
| VMware Telco Cloud Infrastructure → VMware Telco Cloud Platform | 0.64 | `auto_merge` (merged, vector 0.939) | DIFFERENT (two products) |
| VMware AI Factory → Private AI Services | 0.58 | `judge_different` | DIFFERENT |
| Distributed Intrusion Detection and Prevention System → VMware vDefend IDPS | 0.54 | `judge_same` (merged) | SAME |
| AI Automation Exposure → AI Exposure Score | 0.51 | `judge_different` | DIFFERENT |
| Greg → Greg Heinrich | 0.49 | `judge_different` | DIFFERENT |
| Integrated Lifecycle Management → LCM | 0.39 | `judge_different` | UNSURE (owner check) |
| GenAI SDK → Google Gen AI SDK | 0.32 | `judge_same` (merged) | SAME |

### 2.4 Step 3: measurements [measured]

Jev on the 1,940 pairs of the new period (6 positives; UNSURE pairs are not counted):

| Threshold | TP | FP | FN | Precision (95% Wilson lower bound) | Recall |
| :--- | :--- | :--- | :--- | :--- | :--- |
| 0.5 | 5 | 3 | 1 | 0.62 (0.31) | 0.83 |
| 0.7 | 4 | 0 | 2 | 1.00 (0.51) | 0.67 |
| 0.9 | 1 | 0 | 5 | 1.00 (0.21) | 0.17 |

Jev and the judge on the same 639 judged pairs (6 positives):

| Engine | TP | FP | FN |
| :--- | :--- | :--- | :--- |
| Judge | 6 | 0 | 0 |
| Jev at 0.5 | 5 | 2 | 1 |
| Jev at 0.7 | 4 | 0 | 2 |
| Jev at 0.9 | 1 | 0 | 5 |

If the pair "AI services in VCF" is SAME, the judge has 1 FN and Jev has 1 more TP at 0.5 and 0.7. If it is DIFFERENT, Jev has 1 FP at 0.7.

With the 3 positives of §1 (agent labels in the two runs, 9 positives): at 0.7, TP 7, FP 0, FN 2, lower bound 0.65; at 0.5, TP 8, FP 5, FN 1, precision 0.62.

| Item | Jev | Judge (`judge_same_entity`) |
| :--- | :--- | :--- |
| Latency | p50 190 ms, p95 1,081 ms, max 3,634 ms (one request for each decision) | p50 3.6 s, p95 5.9 s (each candidate) |
| Input | 661,812 tokens, 2,274 for each decision (about USD 0.03 at the price of `jev-1.14.0`) | 2,436 s of judge time in the period, 84 s for each document |

- The Jev latency has two groups: about 190 ms, and about 1.0 s to 1.2 s (26 of 291 calls; 31 calls are above 500 ms). The slow calls are not the first call of a document and do not have a larger input. `JevClient.systemone` opens a new connection for each call. [unverified] The cause of the slow group.
- The judge is faster than in §1.4 (p50 10.2 s): the provider is the Gemini API now.

### 2.5 Step 4: gate

| Gate item | Result |
| :--- | :--- |
| Zero false merges | Fail at 0.5 (3 FP). Pass at 0.7 and 0.9. |
| Precision ≥ 98% | Not shown. At 0.7 the lower bound is 0.51 (0.65 with the positives of §1). |
| p95 < 500 ms | Fail (1,081 ms). |

Result: **No-Go** for a role that decides a merge. The result of §1.5 does not change.

### 2.6 Step 5: role

- (a) Replace the judge: not supported. On the same 639 pairs the judge has no error. Jev has 2 false merges at 0.5, and Jev loses 2 of 6 merges at 0.7.
- (b) Filter before the judge: supported, with weak evidence. The margin is smaller than in §1.6.

| Filter threshold x | Judge calls skipped (of 639) | `judge_same` lost | Judge time not used |
| :--- | :--- | :--- | :--- |
| 0.1 | 588 | 0 | 2,187 s |
| 0.2 | 615 | 0 | 2,283 s |
| 0.3 | 624 | 0 | 2,317 s |
| 0.5 | 631 | 1 | 2,349 s |

The lowest Jev probability of a positive is 0.32 now (0.79 in §1.6). The evidence is 8 judged positives in the two runs: with no loss in 8, the 95% upper bound of the loss rate is about 31%. The 545 `judge_cap` pairs have no positive that the agent found; their highest Jev probability is 0.42.

- (c) A check of the vector gate (not in the design): the one `auto_merge` of the period is a false merge (two products from one document, vector 0.939), and its Jev probability is 0.64. A rule "send an `auto_merge` candidate with Jev below 0.7 to the judge" stops this merge. The evidence is one pair.

### 2.7 Other findings

1. **The routine evaluation gives no label.** Knowledge base 0 has 598 review items (417 of the new period) and knowledge base 2 has 5. No item has a pre-label and no item has a verdict. The web UI has no page for a verdict (design R4: the frontend comes later), thus the gate count is 0 of 150.
2. **Positives stay rare.** 6 in 1,940 pairs (0.31%) in 14 days, 3 for each week. At this rate, 150 positives need about one year.
3. **Jev sees a small part of the merges.** 7 of 228 merges (3%) come from the candidate loop. The others are Gate 1 merges, as [`ALIAS_CORRECTION_DESIGN.md`](../design/ALIAS_CORRECTION_DESIGN.md) §4.3 item 3 says.
4. **The judge has no error in the period** (agent labels). The suspect merges of §1.7 item 2 are from before the one rule of 2026-11-20.
5. **Positives with a low Jev probability are names in a context**: "GenAI SDK" (0.32) and "Distributed IDS/IPS" (0.54) are the same thing only in the context of their documents. Jev gets names, types, aliases, and observations, not the source document.
6. The `jev` block of `data/providers.json` keeps `mode: "filter"`, `filter_threshold`, and `auto_merge_threshold`. They have no effect ([`GRAPH_BUNDLE_REVIEW.md`](GRAPH_BUNDLE_REVIEW.md) §5.1).

### 2.8 Open items for the owner

- Confirm the labels: the two UNSURE pairs of §2.3, and the false merge VMware Telco Cloud Infrastructure → VMware Telco Cloud Platform (document of 2026-11-30).
- Roles (b) and (c) need a new owner decision (design section "Decision role").
- The gate of 150 positives is not possible with the current collection (items 1 and 2 of §2.7).

---

## 3. Shadow data of 2026-12-11

Basis: graph bundles `gb_20261211_035344_3b3ce47c` (knowledge base 0), `gb_20261211_035409_43565df0` (5), `gb_20261211_035417_805a4b3a` (2), `gb_20261211_035430_e0d9c496` (1), `gb_20261211_035439_1a7be9e3` (3), production, 2026-12-11.

### 3.1 Gemini Decisions shadow [measured]

- The switch is on in production (`decisions_shadow_enabled: true`). 84 decisions of 9 documents have the record (knowledge base 0: 74 of 7 documents; knowledge base 3: 10 of 2 documents), 2026-12-07 11:01 to 2026-12-11 00:43.
- No request has an answer. Entity requests: `error:RuntimeError` 34 (17 decisions, two requests each), `circuit_open` 129, `no_context` 5. Relation requests: `circuit_open` for all 9 documents. Thus 0 scored pairs, 0 pre-labels from the shadow, and no comparison.
- Pattern in each document: the first two decisions fail in 5 to 30 ms (about 900 ms for the first call of a process), the circuit opens after 3 failures, and each later request of the document is `circuit_open`.
- Cause [code, reproduced]: `_client_create` returned `client.decisions.create` and did not keep the `genai.Client`. `Client.__del__` closes the HTTP client, thus each call raised `RuntimeError` "Cannot send a request, as the client has been closed." without a request to Google. The pre-label of the pair review and the alias correction sweep use the same factory. The bundles have 0 pre-labels and 0 alias correction queries: nobody called them, thus the failure did not show there, but each of their calls would fail in the same way. The record had only the type name of the error.
- Fix (2026-12-11): the factory returns a function that holds the client; a failed call records 200 characters of the error text; a test calls a closed local port after a garbage collection.

### 3.2 Relation judgement record [measured]

- 76 judgements (knowledge base 0: 65 in 7 documents; knowledge base 3: 11 in 2 documents), all with judge status `ok`. 8 have a relation (`uses` 5, `authored_by`, `implements`, `part_of` 1 each); 8 edges added, 0 refused by the TBox. Judge latency p50 7.8 s, p95 12.2 s (knowledge base 0).

### 3.3 Coverage [measured]

- Knowledge base 0: each document since the deploy (2026-12-07 11:48) has the shadow record on each decision with candidates. The two documents before it (01:52, 02:19) have Jev only.
- Knowledge base 3 (personal, member account): the two documents after the deploy have the shadow record; the four before it have none.
- Knowledge base 5 (shared, real, new): 46 decisions with candidates and no shadow record. Their outcomes are `invariant_reject` 23 and `no_judge` 111: a contribution copies a document without a judge (`collaboration/contributions.py` gives no judge and no shadow). This is the design, not a gap.
- Jev: 74 decisions since 2026-12-07, all `ok`, administrator account only (design decision 9).

### 3.4 Next

The evaluation of `DECISIONS_SHADOW_DESIGN.md` Section 11 starts after the fix is in production and 14 days of answers are recorded.
