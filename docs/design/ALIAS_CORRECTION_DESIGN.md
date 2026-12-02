# Alias Correction (별칭 교정) and the Graph Maintenance Console

- **Status**: Implemented, units AC1 to AC8 (2026-12-01; owner, 2026-12-01: "적재 시 진입 검사 적용하지요. 바로 구현하세요."). Owner decisions of 2026-12-01 are in Section 2. The admission check is Section 15. This document keeps the intent and the principles. The current state is in [`EXTRACTION.md`](../implementation/EXTRACTION.md) §4.7, [`GRAPH_BUNDLE_REVIEW.md`](../implementation/GRAPH_BUNDLE_REVIEW.md) §2.4, §5.5, §6.2, [`ACCOUNTS.md`](../implementation/ACCOUNTS.md) §5.9, [`API_HTTP_CONTRACT.md`](../implementation/API_HTTP_CONTRACT.md) §2.2, [`COMMANDS.md`](../implementation/COMMANDS.md) §3.20, [`SCHEMA_VERSIONING.md`](../implementation/SCHEMA_VERSIONING.md) v63, [`NOTIFICATIONS.md`](../implementation/NOTIFICATIONS.md) §4, [`GLOSSARY.md`](../implementation/GLOSSARY.md) §3, and the limits in [`IMPLEMENTATION_STATUS.md`](../implementation/IMPLEMENTATION_STATUS.md) §4.3.
- **Date**: 2026-12-01 (first version `e14ae3fd` as `ALIAS_SELF_REPAIR_DESIGN.md`; this version applies the owner answers of the same day)
- **Owner request**: "별칭 오염을 LLM이 셀프 힐링하여 시도하는 기능을 만들고자 합니다. Decisions API 참조하여 워크플로우 그래프 및 데이터 그래프 통해 설계해보세요." Then (Q1): "각 기능을 서버 관리자 콘솔에서 한 번에 볼 수 있도록 기능을 이동 및 통합하세요. 각 기능의 표현도 Claude가 새롭게 정의하세요."
- **Basis**: commit `752a3ed4`. Production build `c2fd1fd6`. Graph bundle `gb_20261201_035907_a3699a67` (knowledge base 0: 3,376 entities, 4,380 aliases, 486 documents). Support bundle `sb_20261201_035854_6e1f5cce`. AI Studio documentation of the Decisions API, read on 2026-12-01 (`/docs/decisions-api`, `/docs/models/gemini-decision-1`, `/api-reference/decisions/create-decision.md`, `/docs/rate-limits`, `/docs/pricing`, `/docs/logs-policy`). TypeSafe AI documentation, read on 2026-12-01 (`docs.typesafe.ai/models`, `/api/system-one.md`, `/api/errors.md`, `typesafe.ai/legal/data-processing`). Installed SDK `google-genai` 3.6.1.
- **Related**: [`DECISION_STREAM_AND_HEATMAP_MATRIX_DESIGN.md`](DECISION_STREAM_AND_HEATMAP_MATRIX_DESIGN.md) (asymmetric risk, reversible write), [`JEV_SHADOW_EVALUATION_DESIGN.md`](JEV_SHADOW_EVALUATION_DESIGN.md), [`LABORATORY_DESIGN.md`](LABORATORY_DESIGN.md) (LB4), [`SHARED_KNOWLEDGE_BASES_AND_THEMES_DESIGN.md`](SHARED_KNOWLEDGE_BASES_AND_THEMES_DESIGN.md) Section 6 (capabilities), [`WORLDVIEW_ISOLATION_AND_CONTAMINATION_CONTROL_DESIGN.md`](WORLDVIEW_ISOLATION_AND_CONTAMINATION_CONTROL_DESIGN.md) (Phase 1 `SCHEMA_VERSION = 65`: KB worldview scope, `based_on` vs `same_as`), [`DECLARATIVE_TBOX_AND_RULE_INFERENCE_DESIGN.md`](DECLARATIVE_TBOX_AND_RULE_INFERENCE_DESIGN.md) (Phase 2 `SCHEMA_VERSION = 66`: proposition provenance and `upsert_entity` safety), [`GRAPH_BUNDLE_REVIEW.md`](../implementation/GRAPH_BUNDLE_REVIEW.md) §2.4, §5.5, [`EXTRACTION.md`](../implementation/EXTRACTION.md) §4, [`GEMINI_DECISIONS_API_IDEAS.md`](../ideas/GEMINI_DECISIONS_API_IDEAS.md), [`REVERSIBLE_MERGE_IDEAS.md`](../ideas/REVERSIBLE_MERGE_IDEAS.md)

---

## 1. Problem

An alias of an entity is a second name that the resolver uses for an exact match (Gate 1a and 1b, `resolve_or_create` in `src/claire/extract/resolver.py`). A wrong alias is "pollution": each later document that uses that name goes to the wrong entity, and its aliases go there too. Thus one wrong alias grows.

Example from document `doc_b724d067301f` (2026-12-01): the extraction gave `VMware` (Org). The entity `Broadcom` (Org) has the alias `VMware` since 2026-09-28, thus Gate 1a merged `VMware` into `Broadcom`. `Broadcom` also has the aliases `VMware Cloud Foundation` and `VCF`, which are names of a product.

### 1.1 Reference measurements [measured]

These values are reference data for the design only (owner decision D2). They are not a plan for a one-time cleanup.

Graph bundle `gb_20261201_035907_a3699a67`, knowledge base 0. Normalization: NFKC, trim, lower case.

| Class | Definition | Count | Examples |
| :--- | :--- | :--- | :--- |
| C1 name collision | An alias of entity X is the name of another entity Y. | 62 pairs, 53 entities; 36 pairs have different types | `Broadcom` [Org] has `VMware Cloud Foundation` [Tool]; `vSphere` has `vCenter`; `PostgreSQL` has `pgvector`; `Minisforum MS-A2` has `AMD Ryzen 9 9955HX`; `Claude` has `Claude Code`; `VMware Workstation` has `VMware Fusion`; `MCP` [Framework] has `Model Context Protocol` [Framework] |
| C2 shared alias | One alias is on two or more entities (not as a name). | 53 aliases | `vcf` on 4 entities; `k8s` on `Kubernetes` [Tool] and `Kubernetes` [Framework] |
| C3 version alias | An alias has a version token that is not in the name (`_VERSION_RE`). | 246 aliases on 140 entities | `VMware Cloud Foundation` has 16 (`VCF 9.0`, `VCF 9.1`, ...); `vSphere` has 14; `Mythos` has `Claude Mythos 5.1` |

C1 has two kinds:

- **C1a wrong alias.** X and Y are different referents. The alias names Y. Correction: remove the alias from X.
- **C1b duplicate nodes.** X and Y are one referent (for example `MCP` and `Model Context Protocol`). The alias is correct. The first version only judges this (D5).

Origin of the 62 C1 pairs: 20 have the decision record that added the alias (`exact_match` 17, `alias_match` 2, `borderline_llm_judge` 1). 42 have no such record: the entity got the alias when it was created, or before the decision record existed.

### 1.2 Not the cause

The abbreviation rule of the rendition templates (`'정식 명칭(이하 약어)'`, since `2771ab49`) is not a cause. The extraction reads `doc.raw_text` (`doc_to_prompt`) before the body render, in a separate model call. No entity name, alias, observation, or relation of the bundle has the text `(이하`.

### 1.3 Causes in the code [code]

| # | Cause | Place |
| :--- | :--- | :--- |
| R1 | A merge adds all aliases of the extracted entity to the target, with no check against other entities. | `_execute_reversible_merge` (`aliases + [name]`) |
| R2 | A new entity keeps all its extracted aliases, also an alias that is the name of another entity. | `resolve_or_create`, create step |
| R3 | Gate 1b accepts a match when the alias passes the invariants **or** the name passes them. | `resolve_or_create`, step 2 |
| R4 | When an alias is on more than one entity, the first entity that passes the invariants wins. Nothing records the ambiguity. | `find_entities_by_name_or_alias`, Gate 1a and 1b loops |
| R5 | The extraction prompt asks for "canonical full/short names when known from the text or domain context". Domain knowledge gives aliases that the text does not have. | `_SYS` in `src/claire/extract/prompts.py` |
| R6 | No operation removes or moves one alias. The document rollback removes only what one document added, and a later document can add the same alias again. | `src/claire/extract/decision.py` |

## 2. Owner decisions (2026-12-01)

| # | Question | Decision | Effect in this design |
| :--- | :--- | :--- | :--- |
| D1 | Name; the collision with `heal_graph` | "각 기능을 서버 관리자 콘솔에서 한 번에 볼 수 있도록 기능을 이동 및 통합하세요. 각 기능의 표현도 Claude가 새롭게 정의하세요." | Section 3 (terms), Section 11 (the console section "그래프 정비"). |
| D2 | Version aliases (C3) | "지금 수집한 정보는 새 기능을 만드는 참조 자료로만 사용합니다. 프로덕션 서버에 새 기능이 도입되었을 때 해결할 문제입니다." | Section 1.1 is reference data only. No cleanup now. C3 is a case class of the feature (Section 6); the feature solves C3 on the production server. Agent reading of the answer; the owner can correct it. |
| D3 | Source text windows to the Google API | Recommendation (a): yes, for all knowledge bases. | Section 8.1. |
| D4 | Gate of automatic correction | "60건은 많아요. 10건으로 줄여서 시작하고 이후 늘려가며 데이터를 수집해서 재판단해야할 거 같아요. 이를 위해 서버 관리자가 웹 유저인터페이스에서 이 숫자를 조정할 수 있도록 합시다." | Section 10.3: the required streak, initial value 10, set by the server administrator in `/admin/graph`. |
| D5 | Merge of duplicate nodes | Accepted: the first version judges only. | `duplicate` is a judgement and a pair review label. No merge operation (Section 9.4). Removal and move of an alias are applied with approval. |
| D6 | Admission check at ingest | The owner asked for a review: value of a server batch request against Jev System One, under per-request billing. | Review in Section 4.3. The Ask step runs only in the server batch (sweep). Then (2026-12-01): "적재 시 진입 검사 적용하지요. 바로 구현하세요." The admission check is in Section 15. |
| D7 | Engine for personal knowledge bases of members | (a): yes, with the server key, as the pre-label. | Section 8, Section 11.4. |

## 3. Terms (D1)

The owner asked the agent to define the expression of each feature. One concept has one name. "셀프 힐링" is the word of the request; it is the loop of Section 7, not a UI word. The current Korean text of `heal_graph` ("지식그래프 수복") goes away, because "수복" and "힐링" both read as "repair" and would name two concepts.

| Concept | Korean (UI) | English (UI, CLI, docs) | Code and storage | Definition |
| :--- | :--- | :--- | :--- | :--- |
| Console section for the work that changes the knowledge graph | **그래프 정비** | Graph Maintenance | `/admin/graph`, slug `graph` | The server administrator sees and runs each maintenance work of the knowledge graph in one place. The capability `maintain` has the same meaning ("graph maintenance"). The laboratory (`/laboratory`) only measures and never changes the graph (LB4); the graph maintenance changes it. |
| `heal_graph` | **끊긴 참조 정리** | Broken Reference Cleanup | `heal_graph` (code name stays), `ws.purge.graph_repair` (text changes) | Removes relations to missing entities, sources that name missing documents, entities with no source, embeddings with no entity, and builds the entity search index again. It makes no decision about content. |
| This feature | **별칭 교정** | Alias Correction | `alias_correction` | Finds aliases that can name a different thing, asks Gemini Decisions, and removes or moves the alias, or judges that two entities are duplicates. |
| One suspect alias of one entity | **교정 건** | correction case | `alias_correction_cases` | One (knowledge base, entity, alias) with its snapshot, evidence, answers, and status. |
| The record that an alias does not name an entity | **별칭 제외** | alias exclusion | `alias_exclusions` | Resolution does not match the entity through this alias and does not add the alias to the entity again. Not "ban" or "block" (the domain block list uses "block"). |
| The action that removes an alias | **별칭 제거** | alias removal | action `remove_alias` | The alias goes from X, and an exclusion is made. |
| The action that moves an alias | **별칭 이전** | alias move | action `move_alias` | The alias goes from X to Y, and an exclusion is made for X. |
| The action that adds an alias that the admission check refused | **별칭 인정** | alias admission | action `admit_alias`, proposal `admit` | Section 15 rule 5. Only with a verdict; no `auto`. |
| The judgement that two entities are one referent | **중복 판정** | duplicate judgement | proposal `duplicate` | Gemini Decisions and the entity pair review say "same". No merge in the first version (D5). |
| The decision of a person on a case | **판정** | verdict | `alias_correction_verdicts` | `apply`, `reject`, or `unsure`. Same word as in the entity pair review. |
| The role that applies without a person | **자동 교정** | automatic correction | role `auto` | An action class with this role is applied at once, while its required streak holds. |
| The role that waits for a person | **제안** | proposal | role `propose` | The case waits for a verdict. |
| The count of correct labels in a row that automatic correction needs | **연속 확인 건수** | required streak | setting `required_streak` | The latest N labels of the action class must all be correct. Initial value 10 (D4). |
| The run that asks Gemini Decisions about open cases | **일괄 점검** | sweep | `alias-correction sweep` | A server batch. It never runs inside an ingest (Section 4.3). |
| Entity pair review | **엔티티 쌍 검토** (stays) | Entity Pair Review (stays) | `pair_review_*` (stays) | Already exact (`GLOSSARY.md`). |
| Near-duplicate merge | **근사 중복 병합** (stays) | Near-Duplicate Merge (stays) | `dedup-scan`, `dedup-merge`, `/dedup/*` (stays) | Already exact (`GLOSSARY.md`). Documents, not entities. |

At implementation, `GLOSSARY.md` gets these rows (work unit AC7).

## 4. Engines

### 4.1 Gemini Decisions API

Documentation of 2026-12-01; values are vendor claims.

- One stateless call: `POST https://generativelanguage.googleapis.com/v1beta/decisions`, model `gemini-decision-1`, Beta. SDK: `client.decisions.create(model=, input=, questions=)` (`google-genai` 3.2 or later; the project has 3.6.1 and uses it in `decisions_prelabel.py`).
- `input`: one shared input. JSON goes in as text. Not empty.
- `questions`: 1 to 1,000. Key `[A-Za-z0-9_-]+`, at most 64 characters. Types used here:
  - `noul`: answer `noul` (probability of yes, 0.01 to 0.99) and `confidence` (`max(p, 1-p)`). Optional `criteria.true_description`, `criteria.false_description`.
  - `choice`: `criteria` is a map of 2 to 255 options (key to description). Answer `choice`, `probabilities` (sum 1), `confidence` (top probability). The probabilities sum to 1 also when no option fits. A tie goes to the option key that is first in UTF-8 byte order.
- The questions do not see each other.
- No text output, no reason, no tools, no grounding, no batch mode, no caching, no run identifier, no audit object, no human review function.
- Errors: the guide gives HTTP 400 with a code (`safety`, `prohibited_content`, `blocklist`, `image_safety`, `content_blocked`). The API reference gives an empty `answers` with `prompt_feedback.block_reason`. The two pages do not agree; the client handles both.
- Limits: 262,144 input tokens for the input and all questions. Free tier 200 requests a minute and 10,000 a day; Tier 1 1,500 and 50,000.
- Billing: **per input token, not per request.** Paid tier USD 0.10 for each 1M input tokens; output free; the shared input is billed one time for each request, and each question adds its own tokens. Free tier: free, and the input can be used to improve the products.

### 4.2 TypeSafe AI Jev (System One)

Documentation of 2026-12-01; values are vendor claims.

- `POST https://api.typesafe.ai/v1/systemone`, body `model`, `state`, `questions`. Question types `noul`, `choice`, `score`, `box`. No limit on the number of questions; 64k tokens for each request and 32k for each question by default.
- Billing: **per input token, not per request.** `jev-1.14.0`: USD 42 for each 1B input tokens (USD 0.042 for each 1M); output free. No free tier is published. Early access.
- Data: "not trained on customer requests or responses"; retention "as long as necessary"; no region stated.
- Measured in Claire (`JEV_EVALUATION.md` §1.4): p50 209 ms, p95 509 ms.

### 4.3 Review: a server batch against Jev System One at ingest (D6)

The question of the owner: with per-request billing, does a batch request of the server have more value than Jev System One?

1. **Billing.** Both engines bill input tokens, not requests. Each case needs its own evidence, thus the token total is the same for one request at ingest and for one request in a batch. The number of requests changes only the use of the rate limits (Gemini free tier: 10,000 requests a day). Size: about 3,000 tokens for each case. The reference backlog (C1 and C2, about 115 cases) is about 0.35M tokens: USD 0.035 with Gemini on the paid tier, USD 0.015 with Jev, 0 on the Gemini free tier. C3 adds about 246 cases. Cost does not decide the engine or the timing.
2. **Timing.** An Ask at ingest gives no extra value: the alias is already in the graph, and a person or the streak decides later in either case. Thus the Ask step runs **only in the sweep** (one server batch, on a schedule or on demand). The ingest only detects and makes cases, with no model call (Section 7). This also keeps the ingest time unchanged.
3. **What Jev System One sees at ingest.** The Jev shadow asks about the candidates of the candidate loop only, after Gate 1 misses (`JEV_SHADOW_EVALUATION_DESIGN.md` decision 3). It does not ask about `exact_match`, `alias_match`, `acronym_match`, or a new entity. But the pollution comes in exactly there: of the 20 recorded C1 origins, 19 are `exact_match` or `alias_match`, and 42 came at creation or before the record. Jev records start on 2026-10-30; most C1 pollution is from 2026-08 and 2026-09. Jev has the shadow role only and runs for the administrator account only (decision 9), thus not for the personal knowledge bases of members (D7). Result: **the sweep finds and corrects what Jev at ingest cannot see.** The two do not replace each other.
4. **Engine of the sweep.** Gemini Decisions: the owner chose it for this feature, the free tier is sufficient, and its data scope is already accepted for all knowledge bases (pre-label, 2026-11-20; D3, D7). Jev can answer the same questions (`noul`, `choice`) at a lower token price and without training use, but its scope is the administrator account. A Jev adapter for the sweep is not in this design.

## 5. Goals and non-goals

Goals:

1. Find suspect aliases with deterministic rules (no model call).
2. Ask Gemini Decisions about each case in a sweep, with the shared rule of "same entity" (`same_entity_rule.py`).
3. Propose a correction. Apply it after a verdict, or at once for an action class with the role `auto` while its required streak holds.
4. Make each correction reversible, and record it.
5. Stop the same alias from coming back (alias exclusion).
6. Show and run all graph maintenance work in one console section of the server administrator (D1).

Non-goals:

- A merge of two existing entities (D5).
- A split of an entity that absorbed the observations of another referent. The case shows "split suspected" only.
- Version entities. C3 cases remove or keep a version alias; a separate design makes version entities.
- A change of the extraction prompt (R5).

## 6. Case classes

| Class | Detect rule | `others` in the request |
| :--- | :--- | :--- |
| `name_collision` (C1) | The normalized alias of X is the `norm_name` of another entity Y of the same knowledge base. | Each such Y. |
| `shared_alias` (C2) | The normalized alias of X is an alias (not the name) of another entity of the same knowledge base. | Each other holder. |
| `version_alias` (C3) | The alias has a token of `_VERSION_RE` that the name of X does not have, and the alias is not in C1 or C2. | None. |

An alias equal to the name of X is never a case. One open case for each (`kb_id`, `entity_id`, `norm_alias`).

## 7. Workflow graph

```mermaid
flowchart TD
    T1["Ingest done<br/>(entities that the document<br/>merged or created)"] --> D
    T2["Sweep<br/>(schedule, console button, CLI)"] --> D
    D["Detect<br/>rules of Section 6<br/>(no model call)"] -->|new suspect| C["Case: open"]
    D -->|nothing| X0((end))
    C -->|waits for the sweep| B
    T2 --> B
    B["Build case<br/>snapshot of X and each Y,<br/>provenance, evidence windows"] --> A
    A["Ask Gemini Decisions<br/>one request for each case"] -->|answers| R
    A -->|error or block| E["Status engine_error<br/>no action; next sweep asks again"]
    R{"Route<br/>decision table (8.3)"} -->|keep| K["Close: kept<br/>or kept ambiguous"]
    R -->|remove / move| G{"Role of the<br/>action class"}
    R -->|duplicate| P2["Duplicate judgement<br/>pair review item<br/>(no merge)"]
    R -->|unsure| P1["Proposal: a person decides"]
    G -->|propose| P1
    G -->|auto| S{"Required streak holds?<br/>Run cap? Circuit closed?"}
    S -->|yes| AP
    S -->|no| P1
    P1 --> H["Verdict<br/>apply / reject / unsure"]
    H -->|apply| AP["Apply<br/>change + log row + exclusion<br/>(one transaction)"]
    H -->|reject| K2["Close: rejected (label)"]
    AP --> V{"Verify<br/>detect again on X and Y"}
    V -->|clean| L["Close: applied (label)"]
    V -->|new suspect or name missing| RB["Roll back<br/>status verify_failed"]
    L --> EV["Report and streak<br/>for each action class"]
    K2 --> EV
    RB --> EV
    P2 --> EV
    EV -->|wrong label or rollback| STOP["Streak back to 0<br/>auto stops until N again"]
    EV --> ADM["Server administrator<br/>sets roles, N, thresholds<br/>in /admin/graph"]
    ADM -.-> G
    STOP -.-> S
```

| Node | What it does | Model call |
| :--- | :--- | :--- |
| Detect | The rules of Section 6. After an ingest: only the entities that the document merged or created, after the ingest is complete; a failure does not fail the ingest. A sweep: all entities of the knowledge bases in the sweep. | No |
| Build case | Reads X, each Y, the provenance of the alias (`Provenance` in `decision.py`), and the evidence (Section 8.1). Stores the snapshot in the case. A case whose X or Y changed after the snapshot becomes `stale`, and Detect makes a new case. *(Phase 1 & Phase 2 note: alias cases stay inside one `kb_id` worldview and respect `based_on` vs `same_as`. Alias `Provenance` governs alias attribution, while `propositions` governs observations and relations.)* | No |
| Ask | One request for each case, only in a sweep. Records the answers, the model, the tokens, and the latency. No retry in the same sweep. At most 100 requests a minute (below the free-tier limit of 200). | Yes |
| Route | The decision table of Section 8.3. Deterministic. | No |
| Role, streak, run cap, circuit | Section 10. | No |
| Verdict | An editor of the knowledge base (Section 11.4). | No |
| Apply | Section 9. | No |
| Verify | Detect again on X and Y. A new case from the change, or a missing name, rolls the action back (`verify_failed`). | No |
| Report and streak | Section 10.3. | No |

A failure records a status and stops that case. Nothing goes to another engine in silence (principle C2).

## 8. The request

### 8.1 Shared input

One JSON text (`ensure_ascii=False`):

- `task`: an alias of a knowledge-graph entity can name a different thing; the questions ask which thing the alias names.
- `rule`: `SAME_ENTITY_TRUE` and `SAME_ENTITY_FALSE` of `same_entity_rule.py`.
- `alias`: the suspect alias.
- `holder`: snapshot of X with the limits of `jev.entity_snapshot` (at most 10 aliases without the suspect alias, 6 observations of at most 280 characters).
- `others`: `other_1` ... `other_k`, snapshots of each Y with the same limits. At most 8; more than 8 makes the case `unsure` without a request.
- `evidence`: for at most 3 documents that gave the alias to X (newest first): the title, the extracted entity of that document (name, type, aliases), and at most 2 windows of at most 400 characters of `raw_text` around the alias (D3: all knowledge bases).

The server Gemini key of the live settings is used for all knowledge bases (D7), as for the pre-label. Without a key the case status is `engine_error:no_key`.

### 8.2 Questions

| Key | Type | Instructions | Criteria |
| :--- | :--- | :--- | :--- |
| `alias_names_holder` | `noul` | Does `alias` name `holder` itself? | true: `alias` is a spelling or case variant, an abbreviation or acronym, a translation, or a rename of `holder`. false: `alias` names a different referent: a version, release, or edition; the vendor or a product; a part; a broader or narrower concept; a related or rival thing. |
| `alias_owner` | `choice` | Which entity does `alias` name in the evidence? | `holder`: the entity `holder`. `other_1` ... `other_k`: that entity of `others` (none for `version_alias`). `unlisted`: a thing that is not in `holder` or `others`. |
| `same_other_<n>` | `noul` | Are `holder` and `other_<n>` the same referent? (one for each Y; none for `version_alias`) | `SAME_ENTITY_TRUE`, `SAME_ENTITY_FALSE` |

Option keys in UTF-8 byte order: `holder` < `other_1` < ... < `unlisted`. A tie gives `holder`, which keeps the alias (the safe result).

### 8.3 Decision table (Route)

`p_h` = `alias_names_holder.noul`; `o` = `alias_owner.choice`, `c` = its `confidence`; `p_n` = `same_other_<n>.noul`. The thresholds `T_same`, `T_keep`, `T_drop`, `T_c` are settings of `/admin/graph` (Section 11.3). They have no initial value: while one is empty, Route gives `unsure` and the case shows the probabilities.

| Order | Condition | Proposal |
| :--- | :--- | :--- |
| 1 | any `p_n ≥ T_same` | `duplicate` with the Y of the highest `p_n` |
| 2 | `p_h ≥ T_keep` and `o = holder` and `c ≥ T_c` | `keep`; for `name_collision` and `shared_alias` `keep_ambiguous` |
| 3 | `p_h ≤ T_drop` and `o = other_n` and `c ≥ T_c` | `move` to that Y (for `name_collision`, the alias is the name of Y, thus the move is a removal from X) |
| 4 | `p_h ≤ T_drop` and `o = unlisted` and `c ≥ T_c` | `remove` |
| 5 | any other result | `unsure` |

## 9. Actions

### 9.1 Removal and move

- `remove_alias`: remove the alias from X. Make an exclusion (X, alias).
- `move_alias`: remove the alias from X, add it to Y when Y does not have it as a name or an alias. Make an exclusion (X, alias).
- The name of an entity never changes.
- After the change: `upsert_entity` (search index included) and `sync_entity_space_embeddings` when the knowledge base has a target space, as the resolver does.

### 9.2 Rollback

- One action is rolled back alone: restore the alias of the action in the entities of `before` (other later changes stay), remove the exclusion, set `rolled_back_at` and `rolled_back_by`, and set the case to `rolled_back`.
- When no remaining source of X gave the alias (`Provenance`), the rollback does not add it back and says so.
- Tests come before the control shows (the resolver rollback control is still off for this reason).

### 9.3 Alias exclusion

The resolver reads the exclusions of the knowledge base:

- Gate 1a and 1b do not match X through an excluded alias. A match by the name of X stays.
- `_execute_reversible_merge` and the create step do not add an excluded alias to X. The decision record lists it in `rollback_payload.excluded_aliases`.

With the admission check of Section 15, these are the only changes of the resolver. The invariants of Gate 2 stay in front of each merge path.

Limit: a version alias that is excluded from its family entity can still bring a document to the family through the vector gate; only the alias is not added again.

### 9.4 Duplicate judgement (D5)

A `duplicate` proposal makes an entity pair review item (reason `alias_collision`, `snapshot_source='current'`). People give "same" or "different"; the consensus is the label (`GRAPH_BUNDLE_REVIEW.md` §5.5). The case shows the label. Nothing merges. A merge operation needs the full reversible merge of [`REVERSIBLE_MERGE_IDEAS.md`](../ideas/REVERSIBLE_MERGE_IDEAS.md) and a later owner decision.

## 10. Roles, streak, and safety

### 10.1 Roles

The action classes `remove` and `move` each have a role, set in `/admin/graph`: `propose` (initial) or `auto`. `duplicate`, `keep`, and `unsure` never change the graph.

### 10.2 Safety

- **Run cap.** In `auto`, one sweep applies at most N actions for each knowledge base (setting of `/admin/graph`, no initial value; while empty, `auto` applies nothing). The rest go to `propose`.
- **Circuit breaker.** Three engine errors in a row stop the requests for 600 s (`CIRCUIT_FAILURE_THRESHOLD`, `CIRCUIT_COOLDOWN_S` of `jev.py`). The cases stay `open`.
- **Verify** after each action (Section 7).
- **Pinned model.** Each answer records the model. The streak counts labels of one model only; a new model starts a new streak.
- **Notification.** An automatic correction sends a notification with the link to the case: to the owner of a personal knowledge base; to the moderators and the server administrator of a shared knowledge base. A collaborator of a shared knowledge base gets none.

### 10.3 Labels and the required streak (D4)

- A label is a verdict on a proposal of the action class: `apply` with the proposed action is **correct**; `reject`, or `apply` with another action, is **wrong**; `unsure` is no label. On an automatic correction, the control "confirm" gives a correct label, and a rollback gives a wrong label.
- **Required streak** N (`required_streak`, one value for each action class): an integer from 1 to 1,000. Initial value **10** (D4). The server administrator changes it in `/admin/graph`.
- `auto` applies an action only while the latest N labels of the class (current model) are all correct. A wrong label sets the streak to 0, and `auto` stops at once until N correct labels in a row come again. When the administrator raises N above the current streak, `auto` waits until the streak reaches N.
- The report shows for each action class and model: the streak, N, all labels, the correct and wrong labels, the precision with the 95% Wilson lower bound, and the lower bound that N correct labels give (N = 10: about 0.72; N = 60: about 0.94). Thus the administrator sees the strength of each N.

## 11. Graph Maintenance console section (D1)

### 11.1 Place and access

- New console section `/admin/graph` ("그래프 정비"), area `admin`, group `admin_system`, an icon of the existing set. Server administrator only (`_system("admin")`; other callers get 404). It renders inside `console_shell.html`; server HTML with `console_ui.py`, client panels with `ClaireConsoleUI` inside `.console-host`; top-level `.console-subcard` elements without nested cards; native `input[type="checkbox"][switch]`; `.pref-btn` buttons (AGENTS.md "Console UI").
- The access matrix stays (`SHARED_KNOWLEDGE_BASES_AND_THEMES_DESIGN.md` Section 6.5): in the personal knowledge base of another account the administrator has no right, and a private one is not visible. Thus the section shows the **content** of cases only for the knowledge bases where the administrator has the capability `maintain` (each shared knowledge base, and the personal knowledge base of the administrator). For the personal knowledge bases of other accounts it shows **counts only** (one summed row, no names).
- The owner of a personal knowledge base decides its own cases in the panel "별칭 교정" in the tab of the personal knowledge base of `/settings/kb` (Section 11.4). The moderators of a shared knowledge base decide its cases in the same panel in the settings tab of `/moderation/kb/{n}`. A collaborator has `maintain` too, but has no such tab and uses the API.

### 11.2 Cards of `/admin/graph`

| Card | Content | Moved from |
| :--- | :--- | :--- |
| 개요 (Overview) | One row for each knowledge base where the administrator has `maintain`: entities, relations, broken references (count), open correction cases by class, automatic corrections in the last 7 days. One summed row "다른 계정의 개인 지식 베이스" with counts only. | New |
| 끊긴 참조 정리 (Broken Reference Cleanup) | "점검" (check: counts without a change) and "정리" (run) for one knowledge base or for all. The result shows the counts of `heal_graph`. For all knowledge bases the result is counts only; no content shows. Each run writes `admin_audit` (`graph_reference_cleanup`). | CLI (`claire doctor --heal`, `claire audit --check graph --heal`) and the side effect of a purge |
| 별칭 교정 (Alias Correction) | Settings: sweep switch (`input[switch]`, initial off), sweep interval in hours, the thresholds `T_same`, `T_keep`, `T_drop`, `T_c`, and for each action class the role, the required streak N (initial 10), and the run cap. State: last sweep, engine status, circuit, requests and tokens of the last sweep. Button "지금 점검" (sweep now). Case list with filters (knowledge base, class, status, proposal) and the case view of Section 11.4. Report of Section 10.3. Each settings change and each manual sweep writes `admin_audit`. | New |
| 엔티티 쌍 검토 현황 (Entity Pair Review status) | The report of `pair_review.report` (labels, positives against the 150 of the gate, Jev, judge, pre-label), read-only. The duplicate judgements of Section 9.4 are in it with the reason `alias_collision`. | API and CLI only (`GET /api/admin/pair-review/report`, `claire pair-review report`) |
| 근사 중복 병합 (Near-Duplicate Merge) | For one knowledge base where the administrator has `maintain`: "찾기" (`POST /dedup/scan`) shows the clusters; "병합" (`POST /dedup/merge`) asks for a confirmation in a dialog first (the losers are deleted permanently). | API without UI and CLI |
| Link: 실험실 shadow | A link to `/laboratory/shadows` (Jev). It stays in the laboratory: it never changes the graph (LB4). | — |

`claire recanonicalize` stays in the CLI: it changes addresses of documents, not the graph.

### 11.3 Settings storage

The settings of the card "별칭 교정" are server settings (`server_settings`, read at use time). Initial values written by the schema step: sweep switch off, interval 24 hours, roles `propose`, required streak 10 for each class. The thresholds and the run caps have no initial value (Section 8.3, Section 10.2).

### 11.4 Case view and the card in `/settings/kb`

The three places (`/admin/graph`, `/settings/kb`, `/moderation/kb/{n}`) use one client panel (`ClaireConsoleUI`) and the routes of Section 12.2.

- Each case: the alias; X and each Y (name, type, aliases, short observations); the evidence windows with their document titles; the answer of each question (probabilities, confidence, model); the proposal; the controls `적용` (apply, with a choice of action and of Y for a move; for a refused alias the actions are `별칭 제외` and `별칭 인정`), `거부` (reject), `보류` (unsure). An applied action has `되돌리기` (rollback); an automatic correction also has `확인` (confirm).
- The card in `/settings/kb` shows the cases of the personal knowledge base of the account, and the automatic corrections in it. The settings are only in `/admin/graph`.
- All text through en and ko catalog keys from the start.

## 12. Data and interfaces

### 12.1 Data graph

```mermaid
erDiagram
    KNOWLEDGE_BASE ||--o{ ENTITY : has
    KNOWLEDGE_BASE ||--o{ DOCUMENT : has
    DOCUMENT ||--o{ EXTRACTION : "raw model response"
    DOCUMENT ||--o{ RESOLUTION_DECISION : "documents.meta resolution_log"
    RESOLUTION_DECISION }o--|| ENTITY : "target_entity_id"
    ENTITY ||--o{ ALIAS : "entities.aliases (JSON)"
    EXTRACTION ||--o{ ALIAS : "gave (Provenance)"
    ENTITY ||--o{ ALIAS_EXCLUSION : "does not name"
    KNOWLEDGE_BASE ||--o{ ALIAS_CORRECTION_CASE : has
    ALIAS_CORRECTION_CASE }o--|| ENTITY : "holder X"
    ALIAS_CORRECTION_CASE }o--o{ ENTITY : "others Y (JSON)"
    ALIAS_CORRECTION_CASE ||--o{ ALIAS_CORRECTION_QUERY : "asked in a sweep"
    ALIAS_CORRECTION_CASE ||--o{ ALIAS_CORRECTION_VERDICT : "people"
    ALIAS_CORRECTION_CASE ||--o{ ALIAS_CORRECTION_ACTION : "log"
    ALIAS_CORRECTION_ACTION ||--o| ALIAS_EXCLUSION : "made"
    ALIAS_CORRECTION_CASE ||--o| PAIR_REVIEW_ITEM : "duplicate judgement"
    SERVER_SETTINGS ||--|| ALIAS_CORRECTION_SETTINGS : "roles, N, thresholds"
```

Existing parts (no change): `entities` (`aliases` as JSON), `documents` (`meta.resolution_log`), `extractions` (`raw_response`), `pair_review_items`, `pair_review_verdicts`, `server_settings`. `ALIAS` is a value in `entities.aliases`, not a table. *(Phase 2 note: [`DECLARATIVE_TBOX_AND_RULE_INFERENCE_DESIGN.md`](DECLARATIVE_TBOX_AND_RULE_INFERENCE_DESIGN.md) adds `propositions` and `proposition_evidence` and upgrades `upsert_entity` to `ON CONFLICT DO UPDATE`. Alias `Provenance` still reads `documents.meta.resolution_log` and `extractions.raw_response`.)*

New tables in the knowledge database (the next schema version). The decision record of the resolver stays in the document metadata (`DECISION_STREAM_AND_HEATMAP_MATRIX_DESIGN.md` decision 2); a correction acts on entities of many documents, thus it has its own tables, as the pair review (v38). Each table with `kb_id` has `ON DELETE CASCADE` on it. `alias_correction_sweeps` has `kb_scope`, not `kb_id`: one sweep can cover all knowledge bases.

| Table | Columns | Notes |
| :--- | :--- | :--- |
| `alias_correction_cases` | `id`, `kb_id`, `entity_id`, `alias`, `norm_alias`, `case_class` (`name_collision`, `shared_alias`, `version_alias`), `other_ids` (JSON), `snapshot` (JSON), `evidence` (JSON), `detector_version`, `rule_version`, `status`, `proposal`, `created_at`, `updated_at` | Unique open case for each (`kb_id`, `entity_id`, `norm_alias`). `status`: `open`, `asked`, `engine_error:<type>`, `proposed`, `applied`, `rejected`, `kept`, `stale`, `verify_failed`, `rolled_back`. `proposal`: `keep`, `keep_ambiguous`, `remove`, `move`, `duplicate`, `unsure`. |
| `alias_correction_queries` | `id`, `case_id`, `engine` (`gemini-decisions`), `model`, `status` (`ok`, `blocked:<reason>`, `error:<type>`), `answers` (JSON), `input_tokens`, `latency_ms`, `asked_at`, `sweep_id` | One row for each request. |
| `alias_correction_verdicts` | `case_id`, `account_id`, `verdict` (`apply`, `reject`, `unsure`, `confirm`), `action`, `target_entity_id`, `note` (at most 500 characters), `created_at`, `updated_at` | One for each case and account. The data cleanup of a removed account removes its rows. |
| `alias_correction_actions` | `id`, `case_id`, `kb_id`, `action` (`remove_alias`, `move_alias`), `entity_id`, `target_entity_id`, `alias`, `before` (JSON), `after` (JSON), `actor` (`account:<id>` or `engine:auto`), `applied_at`, `rolled_back_at`, `rolled_back_by` | The log. |
| `alias_exclusions` | `kb_id`, `entity_id`, `norm_alias`, `alias`, `action_id`, `created_at`; primary key (`kb_id`, `entity_id`, `norm_alias`) | No foreign key to `entities`: `upsert_entity` writes with `INSERT OR REPLACE`, and a cascading key would delete the exclusions at each upsert. An `AFTER DELETE ON entities` trigger removes the exclusions of the deleted entity and sets its open cases to `stale`. |
| `alias_correction_sweeps` | `id`, `started_at`, `finished_at`, `trigger` (`schedule`, `admin`, `cli`), `kb_scope`, `cases_asked`, `requests`, `input_tokens`, `errors`, `auto_applied` | One row for each sweep; the card shows the last one. |

Settings in `server_settings` (keys under `alias_correction.`): `sweep_enabled`, `sweep_interval_hours`, `t_same`, `t_keep`, `t_drop`, `t_c`, `role.remove`, `role.move`, `required_streak.remove`, `required_streak.move`, `run_cap.remove`, `run_cap.move`.

The graph bundle exports `review_alias_correction_cases`, `review_alias_correction_queries`, `review_alias_correction_actions`, and the verdicts without account and note (as `review_pair_verdicts`). `REVIEW_SCHEMA_VERSION` goes up by one.

### 12.2 HTTP

| Method and path | Access | Purpose |
| :--- | :--- | :--- |
| `GET /api/admin/graph/overview` | `admin` | Card "개요". |
| `GET /api/admin/graph/references?kb=<number>\|all` | `admin` | Counts of broken references (no change; `heal_graph(..., dry_run=True)`, new parameter). |
| `POST /api/admin/graph/references/cleanup` body `{"kb": <number> \| "all"}` | `admin` | Runs `heal_graph`; `admin_audit`. |
| `GET`, `PUT /api/admin/alias-correction/settings` | `admin` | Settings of Section 11.3; `PUT` checks the ranges; `admin_audit`. |
| `POST /api/admin/alias-correction/sweep` body `{"kb": <number> \| "all"}` | `admin` | Sweep now in a thread of the API process: 202 at the start; 409 `sweep_running` while a sweep of this process runs; 409 `invalid_stored_setting` when a stored setting is out of its range. |
| `GET /api/admin/alias-correction/report` | `admin` | Section 10.3. |
| `GET /api/admin/alias-correction/cases` | `admin` | Cases of the knowledge bases where the administrator has `maintain`, with filters. |
| `GET /api/v1/kbs/{kb}/alias-correction/cases` | `maintain` | Cases of one knowledge base (`/settings/kb` card and the case view). |
| `POST /api/v1/kbs/{kb}/alias-correction/cases/{id}/verdict` | `maintain` | `apply` (with the action `remove`, `move` and its target, `exclude`, or `admit`), `reject`, `unsure`. |
| `POST /api/v1/kbs/{kb}/alias-correction/actions/{id}/rollback` | `maintain` | Section 9.2. |
| `POST /api/v1/kbs/{kb}/alias-correction/actions/{id}/confirm` | `maintain` | Label of an automatic correction. |

Each route goes into `ROUTE_POLICY` (`src/claire/api/security.py`) and the API reference. `maintain` in a personal knowledge base is the owner (`personal_capability`).

### 12.3 CLI (ASD-STE100 English)

- `claire alias-correction scan [-t KB] [--record] [--json]`: Detect only; prints counts for each class. No model call, no graph change. With `--record`, each new suspect becomes an open case.
- `claire alias-correction sweep (-t KB | --all) [--limit N] [--json]`: one sweep.
- `claire alias-correction list [-t KB] [--status S] [--class C] [--limit N]`, `claire alias-correction show CASE`.
- `claire alias-correction apply CASE --action remove|move|exclude|admit [--to ENTITY]`, `reject CASE`, `rollback ACTION`, `confirm ACTION`.
- `claire alias-correction report`.
- Each subcommand takes `--json`.

### 12.4 Schedule

The refresh loop (`claire refresh-loop`, each `CB_REFRESH_INTERVAL` seconds) starts a sweep of all knowledge bases when `sweep_enabled` is on and the last sweep is older than `sweep_interval_hours`. No new service.

## 13. Work units

| Unit | Content | Model call | Graph change |
| :--- | :--- | :--- | :--- |
| AC1 | Detect (Section 6), `alias-correction scan`. | No | No |
| AC2 | Tables, settings keys, log, exclusions, removal, move, rollback, the exclusion check in the resolver (Section 9.3), CLI `apply`, `reject`, `rollback`. | No | Manual only |
| AC3 | Build case, Ask, Route, sweep (CLI, refresh loop), circuit breaker, `alias-correction sweep`. Proposals only. | Yes | No |
| AC4 | `/admin/graph` with the five cards and the link (Section 11.2); `heal_graph(dry_run=True)`; the routes of Section 12.2; the `/settings/kb` card; verdicts; notifications; graph bundle export. | Yes | With a verdict |
| AC5 | Labels, streak, role `auto`, run cap, report (Section 10). | Yes | Automatic while the streak holds |
| AC6 | Duplicate judgement into the entity pair review (Section 9.4). | Yes | No |
| AC8 | Admission check at ingest (Section 15). | No | Prevention |
| AC7 | Documents: `GLOSSARY.md` (Section 3 rows), `ACCOUNTS.md` and `API_HTTP_CONTRACT.md` (routes, `/admin/graph`), `EXTRACTION.md` §4 (exclusions), `GRAPH_BUNDLE_REVIEW.md` §6.2, `SCHEMA_VERSIONING.md`, `COMMANDS.md`, `IMPLEMENTATION_STATUS.md`; the text of `ws.purge.graph_repair` to "끊긴 참조 정리"; the printed text "Auto-Heal" and "Repair of the knowledge graph" of `claire doctor` and `claire audit` to "broken reference cleanup" (the flag `--heal` and the function `heal_graph` stay). | — | — |

## 14. Tests

Unit tests only for interfaces, I/O, and external calls:

- Decisions client: request shape (keys, option order, criteria), parse of `noul` and `choice`, both error shapes, no key. A fake `create` function, as in `tests/test_decisions_prelabel.py`.
- Store: each table, the unique open case, cascades (purge of a knowledge base, delete of an entity, removed account), settings ranges.
- Resolver interface: an excluded alias does not match and is not added; the decision record lists it.
- Rollback: an action and its rollback give the alias lists of before; the exclusion goes; no re-add when no source remains.
- Streak: a wrong label sets 0; a raised N stops `auto`; a new model starts a new streak.
- `heal_graph(dry_run=True)` changes nothing and gives the same counts as the run.
- HTTP: `ROUTE_POLICY` entries; a non-administrator gets 404 on `/admin/graph` and `/api/admin/*`; the administrator gets no content of a private personal knowledge base of another account; a member of another knowledge base gets 403.
- Console contract: `tests/test_console_ui_contract.py` and `e2e/console_ui_consistency.spec.js` include `/admin/graph`.

End-to-end (one Playwright spec through `scripts/e2e.sh`): the administrator opens `/admin/graph`, sets the thresholds and N, runs "지금 점검" with a fake engine on a shared knowledge base with a C1 pair, applies the case, sees the alias gone and the exclusion, rolls back, and sees the alias again; then "끊긴 참조 정리" check and run.

## 15. Admission check at ingest (D6, unit AC8)

Owner decision 2026-12-01: apply the admission check. Owner instruction of the same day: the project maintains its engine; the engine and each text that introduces or explains it (the `/about` pipeline, `/support/pipeline`, the catalog texts of the gates, the documents) are written again with respect for the intent of the earlier text.

Rules [design]:

1. **Collision.** At resolution time, an alias A (normalized) of an extracted entity is a collision for target X when A is the `norm_name` of another entity Y of the same knowledge base (`Y.id != X.id`). The extracted name itself is never a collision: a match by name comes first in Gate 1a.
2. **Merge and create do not add a collision alias.** `_execute_reversible_merge` and the create step leave A out of the aliases of X. The decision record lists it in `rollback_payload.refused_aliases` (a list of `{"alias", "other_id"}`). The exclusions of Section 9.3 come first: an excluded alias goes to `rollback_payload.excluded_aliases` and never to `refused_aliases`.
3. **Match.** Gate 1b does not match X through a collision alias of the new entity. (Gate 1a matches by the name or the existing aliases of X; that rule stays. An existing alias of X that is a collision is a C1 case of the sweep.)
4. **Case.** After the ingest is complete (Detect, Section 7), each refused alias makes an open case of class `name_collision` with `alias_present = 0` (the alias is not on X) and `other_ids = [Y]`. One open case for each (`kb_id`, `entity_id`, `norm_alias`), as for the other cases.
5. **Answers for an absent alias.** Route is the same. The effect of each proposal on an absent alias:
   - `remove` and `move`: an exclusion (X, A) only; the aliases of X do not change. Action `exclude_alias`.
   - `keep` and `keep_ambiguous`: proposal `admit` (별칭 인정). A verdict `apply` adds A to X (action `admit_alias`; rollback removes it). `admit` has the role `propose` only (no `auto`).
   - `duplicate`, `unsure`: as for a present alias.
6. **No model call, no request, no cost at ingest.** The check reads `norm_name` with the index `idx_entities_kb_norm` of `entities(kb_id, norm_name)`.
7. **The document rollback stays correct.** A refused alias was never added, thus `added_aliases` does not have it and the rollback does not remove it.

`alias_correction_cases` gets the column `alias_present` (1 for an alias on X, 0 for a refused alias). `alias_correction_actions.action` gets the values `exclude_alias` and `admit_alias`.

## 16. Rejected alternatives

- **Ask at ingest.** The same tokens as in a sweep, more requests against the rate limits, a longer ingest, and no extra value (Section 4.3).
- **A generative model as the engine.** About 10 s for each call, a self-reported probability, and an output to parse.
- **A workflow engine (for example LangGraph).** The graph of Section 7 is a state machine on the case status. No dependency is necessary.
- **Automatic correction from the start.** No labels exist yet.
- **Alias correction in the laboratory.** The laboratory never changes the graph (LB4).
- **Administrator access to the content of private personal knowledge bases.** It breaks the access matrix (Section 6.5 of the shared knowledge base design).
- **A change of the stored extractions.** `extractions.raw_response` is the raw model response and the source of `Provenance` *(for alias attribution; Phase 2 writes observations and relations into `propositions` without changing `extractions.raw_response`)*. The exclusion acts at resolution time.

## 17. Limits

- The counts are from one graph bundle of knowledge base 0 and are reference data only (D2).
- Accuracy, latency, calibration, and price of both engines are vendor claims, except the Jev latency measured in Claire. The data region of Gemini Decisions and its version policy are not stated.
- An outgoing federation payload uses the stored extraction, thus a wrong alias of an old extraction still goes to other servers. An exclusion acts only on this server.
- A wrong alias that is not a name or an alias of another entity and has no version token is not found.
