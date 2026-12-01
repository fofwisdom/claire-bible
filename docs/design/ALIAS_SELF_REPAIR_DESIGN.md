# Alias Self-Repair with the Gemini Decisions API

- **Status**: Design. Not implemented. Open owner questions are in Section 13. The owner asked for this design on 2026-12-01 ("별칭 오염을 LLM이 셀프 힐링하여 시도하는 기능").
- **Date**: 2026-12-01
- **Basis**: commit `752a3ed4`. Production build `c2fd1fd6` (schema 60 in the support bundle). Graph bundle `gb_20261201_035907_a3699a67` (knowledge base 0: 3,376 entities, 4,380 aliases, 486 documents). Support bundle `sb_20261201_035854_6e1f5cce` (document `doc_b724d067301f`). AI Studio documentation of the Decisions API, read on 2026-12-01 (`/docs/decisions-api`, `/docs/models/gemini-decision-1`, `/api-reference/decisions/create-decision.md`, `/docs/rate-limits`, `/docs/pricing`, `/docs/logs-policy`). Installed SDK `google-genai` 3.6.1.
- **Related**: [`DECISION_STREAM_AND_HEATMAP_MATRIX_DESIGN.md`](DECISION_STREAM_AND_HEATMAP_MATRIX_DESIGN.md) (asymmetric risk, reversible write), [`JEV_SHADOW_EVALUATION_DESIGN.md`](JEV_SHADOW_EVALUATION_DESIGN.md) (roles, gate, routine evaluation), [`GRAPH_BUNDLE_REVIEW.md`](../implementation/GRAPH_BUNDLE_REVIEW.md) §2.4 (rollback), §5.5 (pair review and the Decisions pre-label), [`EXTRACTION.md`](../implementation/EXTRACTION.md) §4 (gates), [`GEMINI_DECISIONS_API_IDEAS.md`](../ideas/GEMINI_DECISIONS_API_IDEAS.md), [`REVERSIBLE_MERGE_IDEAS.md`](../ideas/REVERSIBLE_MERGE_IDEAS.md)

---

## 1. Problem

An alias of an entity is a second name that the resolver uses for an exact match (Gate 1a and 1b, `resolve_or_create` in `src/claire/extract/resolver.py`). A wrong alias is "pollution": each later document that uses that name goes to the wrong entity, and its aliases go there too. Thus one wrong alias grows.

Example from document `doc_b724d067301f` (2026-12-01): the extraction gave `VMware` (Org). The entity `Broadcom` (Org) has the alias `VMware` since 2026-09-28, thus Gate 1a merged `VMware` into `Broadcom`. `Broadcom` also has the aliases `VMware Cloud Foundation` and `VCF`, which are names of a product.

### 1.1 Measurements [measured]

Graph bundle `gb_20261201_035907_a3699a67`, knowledge base 0. Normalization: NFKC, trim, lower case.

| Class | Definition | Count | Examples |
| :--- | :--- | :--- | :--- |
| C1 name collision | An alias of entity X is the name of another entity Y. | 62 pairs, 53 entities; 36 pairs have different types | `Broadcom` [Org] has `VMware Cloud Foundation` [Tool]; `vSphere` has `vCenter`; `PostgreSQL` has `pgvector`; `Minisforum MS-A2` has `AMD Ryzen 9 9955HX`; `Claude` has `Claude Code`; `VMware Workstation` has `VMware Fusion`; `MCP` [Framework] has `Model Context Protocol` [Framework] |
| C2 shared alias | One alias is on two or more entities (not as a name). | 53 aliases | `vcf` on 4 entities (two `VMware Cloud Foundation` nodes [Tool] and [Framework], `VMware Private AI Foundation with NVIDIA`, `Broadcom`); `k8s` on `Kubernetes` [Tool] and `Kubernetes` [Framework] |
| C3 version alias | An alias has a version token that is not in the name (`_VERSION_RE`). | 246 aliases on 140 entities | `VMware Cloud Foundation` has 16 (`VCF 9.0`, `VCF 9.1`, ...); `vSphere` has 14; `Mythos` has `Claude Mythos 5.1` |

C1 has two kinds, and the repair is different for each:

- **C1a wrong alias.** X and Y are different referents. The alias names Y, not X. Repair: remove the alias from X.
- **C1b duplicate nodes.** X and Y are one referent (for example `MCP` and `Model Context Protocol`, `GEAR SONIC` and `GEAR-SONIC`). The alias is correct. Repair: merge Y into X (Section 8.4).

Origin of the 62 C1 pairs: 20 have the decision record that added the alias (`exact_match` 17, `alias_match` 2, `borderline_llm_judge` 1). 42 have no such record: the entity got the alias when it was created, or before the decision record existed. [measured]

### 1.2 Not the cause

The abbreviation rule of the rendition templates (`'정식 명칭(이하 약어)'`, `rendition_templates.py`, since `2771ab49` on 2026-11-27) is not a cause. The extraction reads `doc.raw_text` (`doc_to_prompt`) before the body render, and the body prompt is a separate model call. No entity name, alias, observation, or relation of the bundle has the text `(이하`. The pollution of C1 dates from 2026-08 and 2026-09. [measured]

## 2. Causes in the code [code]

| # | Cause | Place |
| :--- | :--- | :--- |
| R1 | A merge adds all aliases of the extracted entity to the target, with no check against other entities. | `_execute_reversible_merge` (`aliases + [name]`) |
| R2 | A new entity keeps all its extracted aliases, also an alias that is the name of another entity. | `resolve_or_create`, end (create) |
| R3 | Gate 1b accepts a match when the alias passes the invariants **or** the name passes them. | `resolve_or_create`, step 2 |
| R4 | When an alias is on more than one entity, the first entity that passes the invariants wins. Nothing records the ambiguity. | `find_entities_by_name_or_alias`, Gate 1a and 1b loops |
| R5 | The extraction prompt asks for "canonical full/short names when known from the text or domain context". Domain knowledge gives aliases that the text does not have (for example `VCF` for `Broadcom`). | `_SYS` in `src/claire/extract/prompts.py` |
| R6 | No operation removes or moves one alias. The rollback removes only what one document added (`_apply_rollback_to_entity`), and a later document can add the same alias again. | `src/claire/extract/decision.py` |

## 3. Goals and non-goals

Goals:

1. Find suspect aliases with deterministic rules (no model call).
2. Ask the Decisions API about each suspect alias, with the shared rule of "same entity" (`same_entity_rule.py`).
3. Propose a repair. Apply it only with an approval, or automatically for an action class that passed the gate (Section 9).
4. Make each repair reversible, and record it.
5. Stop the same alias from coming back (a ban, Section 8.3).
6. Make labels from the approvals, so that each action class can be measured.

Non-goals:

- Split of an entity that absorbed the observations of another referent. The observations of one alias are not separable now. The detector reports it as "split suspected" only.
- Version entities (C3). This needs an owner policy (Q2).
- A change of the extraction prompt (R5). The repair makes the evidence for that change first.
- The relation judge and the other targets of [`GEMINI_DECISIONS_API_IDEAS.md`](../ideas/GEMINI_DECISIONS_API_IDEAS.md).

## 4. Fit of the Decisions API

What the API gives (documentation of 2026-12-01; values are vendor claims, not measured with Claire data):

- One stateless call: `POST https://generativelanguage.googleapis.com/v1beta/decisions`, model `gemini-decision-1`, Beta. SDK: `client.decisions.create(model=, input=, questions=)` (`google-genai` 3.2 or later; the project has 3.6.1 and uses it in `decisions_prelabel.py`).
- `input`: one shared input (text, or text and media). JSON goes in as text. Not empty.
- `questions`: a map of 1 to 1,000 questions. Key: `[A-Za-z0-9_-]+`, at most 64 characters. Types:
  - `noul`: answer `noul` (probability of yes, 0.01 to 0.99) and `confidence` (`max(p, 1-p)`). Optional `criteria.true_description`, `criteria.false_description`.
  - `choice`: `criteria` is a map of 2 to 255 options (key to description). Answer `choice`, `probabilities` (sum 1), `confidence` (top probability). The probabilities sum to 1 also when no option fits. A tie goes to the option key that is first in UTF-8 byte order.
  - `score`: ordered levels. Not used here.
- The questions do not see each other. Each answer is independent of the other questions in the request.
- No text output, no reason, no tools, no grounding, no batch, no caching, no run identifier, no audit object, no human review function.
- Errors: the guide gives HTTP 400 with a code (`safety`, `prohibited_content`, `blocklist`, `image_safety`, `content_blocked`). The API reference gives an empty `answers` with `prompt_feedback.block_reason`. The two pages do not agree; the client handles both.
- Limits: 262,144 input tokens for the input and all questions. Free tier 200 requests a minute, 10,000 a day; Tier 1 1,500 and 50,000.
- Price: USD 0.10 for each 1M input tokens on the paid tier; output free. Free tier: free, and the input can be used to improve the products.

Consequences for the design:

1. The API is a **router**, not a workflow. The workflow graph (Section 5), the state, the records, and the human review are Claire code.
2. The API has no memory. All evidence goes into the shared input of each request (Section 7.1). The data graph (Section 6) is the source of that evidence.
3. The API gives no reason. A reviewer sees the probabilities and the evidence, as in the pair review (`GRAPH_BUNDLE_REVIEW.md` §5.5). No generative call writes a reason.
4. One request for each case. All questions of a case share one input; the input is billed one time.
5. Cost: about 115 cases (C1 and C2) at about 3,000 tokens each is about 0.35M tokens, or USD 0.035 on the paid tier. The free-tier daily limit is sufficient.

## 5. Workflow graph

```mermaid
flowchart TD
    T1["Trigger: ingest done<br/>(entities that the document touched)"] --> D
    T2["Trigger: sweep of a knowledge base<br/>(CLI or console)"] --> D
    D["Detect<br/>deterministic rules C1, C2<br/>(no model call)"] -->|suspect alias| B
    D -->|nothing| X0((end))
    B["Build case<br/>snapshot of X and each Y,<br/>provenance, evidence windows"] --> A
    A["Ask<br/>one Decisions request<br/>for each case"] -->|answers| R
    A -->|error or block| E["Record engine error<br/>no action; ask again<br/>at the next sweep"]
    R{"Route<br/>decision table<br/>(Section 7.3)"} -->|keep| K["Close: kept<br/>(or kept ambiguous)"]
    R -->|remove / move| G{"Role of the<br/>action class"}
    R -->|duplicate| P2["Proposal: merge<br/>(label only until H6)"]
    R -->|unsure| P1["Proposal: people decide"]
    G -->|propose| P1
    G -->|auto| CAP{"Run cap and<br/>circuit breaker"}
    CAP -->|within limits| AP
    CAP -->|over limit| P1
    P1 --> H["Verdict of an editor<br/>apply / reject / unsure"]
    P2 --> PR["Pair review item<br/>reason alias_collision<br/>(consensus label)"]
    H -->|apply| AP["Apply<br/>journal row + ban<br/>(one transaction)"]
    H -->|reject| K2["Close: rejected<br/>(label)"]
    AP --> V{"Verify<br/>detect again on X and Y"}
    V -->|clean| L["Close: applied<br/>(label when approved)"]
    V -->|new suspect or invariant fails| RB["Roll back the action<br/>status verify_failed"]
    L --> EV["Evaluation report<br/>for each action class"]
    RB --> EV
    K2 --> EV
    PR --> EV
    EV --> O["Owner: change the role<br/>of an action class (gate)"]
    O -.-> G
```

| Node | What it does | Model call |
| :--- | :--- | :--- |
| Detect | Rules C1 and C2 of Section 1.1 on the entities of one knowledge base. After an ingest: only the entities that the document merged or created. A sweep: all entities. A case that is open for the same (entity, alias) is not made again. | No |
| Build case | Reads X, each Y, the provenance of the alias (`Provenance` in `decision.py`: which documents gave the alias to X), and the evidence (Section 7.1). Stores the snapshot in the case. | No |
| Ask | One request with the questions of Section 7.2. Records the answers, the model, the tokens, and the latency. No retry in the same run (Jev decision 6). | Yes |
| Route | The decision table of Section 7.3. Deterministic. | No |
| Role | Each action class has a role: `propose` or `auto` (Section 9). | No |
| Run cap and circuit breaker | Section 9.2. | No |
| Verdict | An editor of the knowledge base gives `apply`, `reject`, or `unsure` (Section 10.3). | No |
| Apply | Writes the change, the journal row, and the ban in one transaction (Section 8). | No |
| Verify | Runs Detect again on X and Y. Checks that X keeps its name and that no new C1 or C2 case comes from the change. | No |
| Evaluation report | Labels and measures each action class (Section 9.3). | No |

Rules for the graph:

- A failure records a status and stops that case. Nothing goes to another engine in silence (principle C2, `GEMINI_DECISIONS_API_IDEAS.md` §6).
- A case whose snapshot is old (X or Y changed after Build case) becomes `stale` before Apply, and Detect makes a new case.
- The ingest trigger runs after the ingest is complete. It does not make the ingest slower and a failure does not fail the ingest.

## 6. Data graph

```mermaid
erDiagram
    KNOWLEDGE_BASE ||--o{ ENTITY : has
    KNOWLEDGE_BASE ||--o{ DOCUMENT : has
    DOCUMENT ||--o{ EXTRACTION : "raw model response"
    DOCUMENT ||--o{ RESOLUTION_DECISION : "documents.meta resolution_log"
    RESOLUTION_DECISION }o--|| ENTITY : "target_entity_id"
    ENTITY ||--o{ ALIAS : "entities.aliases (JSON)"
    EXTRACTION ||--o{ ALIAS : "gave (Provenance)"
    ENTITY ||--o{ ALIAS_BAN : "never again"
    KNOWLEDGE_BASE ||--o{ ALIAS_REPAIR_CASE : has
    ALIAS_REPAIR_CASE }o--|| ENTITY : "holder X"
    ALIAS_REPAIR_CASE }o--o{ ENTITY : "others Y (JSON)"
    ALIAS_REPAIR_CASE ||--o{ ALIAS_REPAIR_RUN : "asked"
    ALIAS_REPAIR_CASE ||--o{ ALIAS_REPAIR_VERDICT : "people"
    ALIAS_REPAIR_CASE ||--o{ ALIAS_REPAIR_ACTION : "journal"
    ALIAS_REPAIR_ACTION ||--o| ALIAS_BAN : "made"
    ALIAS_REPAIR_CASE ||--o| PAIR_REVIEW_ITEM : "duplicate question"
```

Existing parts (no change): `entities` (with `aliases` as JSON), `documents` (with `meta.resolution_log`), `extractions` (`raw_response`), `pair_review_items`, `pair_review_verdicts`. `ALIAS` is a value in `entities.aliases`, not a table.

New tables in the knowledge database (the next schema version). The decision record of the resolver stays in the document metadata (`DECISION_STREAM_AND_HEATMAP_MATRIX_DESIGN.md` decision 2). A repair acts on entities, not on one document, thus it needs its own tables, as the pair review does (v38). Each table has `kb_id` with `ON DELETE CASCADE`, thus the purge of a knowledge base removes its rows.

| Table | Columns | Notes |
| :--- | :--- | :--- |
| `alias_repair_cases` | `id`, `kb_id`, `entity_id` (X), `alias`, `norm_alias`, `case_class` (`name_collision`, `shared_alias`), `other_ids` (JSON: Y list), `snapshot` (JSON: X and each Y at Build case), `evidence` (JSON: Section 7.1), `detector_version`, `rule_version` (`SAME_ENTITY_RULE_VERSION`), `status`, `proposal` (`keep`, `keep_ambiguous`, `remove`, `move`, `duplicate`, `unsure`), `created_at`, `updated_at` | Unique open case for each (`kb_id`, `entity_id`, `norm_alias`). `status`: `open`, `asked`, `engine_error:<type>`, `proposed`, `applied`, `rejected`, `kept`, `stale`, `verify_failed`, `rolled_back`. |
| `alias_repair_runs` | `id`, `case_id`, `engine` (`gemini-decisions`), `model`, `status` (`ok`, `blocked:<reason>`, `error:<type>`), `answers` (JSON: each key with `noul` or `choice`, `probabilities`, `confidence`), `input_tokens`, `latency_ms`, `asked_at` | One row for each request. A new model version gives a new row; the old rows stay for comparison. |
| `alias_repair_verdicts` | `case_id`, `account_id`, `verdict` (`apply`, `reject`, `unsure`), `action` (the action that the editor applies, can differ from the proposal), `note` (at most 500 characters), `created_at`, `updated_at` | One for each case and account. The data cleanup of a removed account removes its rows, as for `pair_review_verdicts`. |
| `alias_repair_actions` | `id`, `case_id`, `kb_id`, `action` (`remove_alias`, `move_alias`, `merge_entities`), `entity_id`, `target_entity_id`, `alias`, `before` (JSON: the alias lists of the changed entities), `after` (JSON), `actor` (`account:<id>` or `engine:auto`), `applied_at`, `rolled_back_at`, `rolled_back_by` | The journal. Rollback uses `before` (Section 8.2). |
| `alias_bans` | `kb_id`, `entity_id`, `norm_alias`, `alias`, `action_id`, `created_at`; primary key (`kb_id`, `entity_id`, `norm_alias`) | Foreign key to `entities` with `ON DELETE CASCADE`. The rollback of the action removes the ban. |

The graph bundle exports the new tables as review evidence (`review_alias_repair_cases`, `review_alias_repair_runs`, `review_alias_repair_actions`; verdicts without account and note, as `review_pair_verdicts`). `REVIEW_SCHEMA_VERSION` goes up by one.

## 7. The request

### 7.1 Shared input

One JSON text (`ensure_ascii=False`):

- `task`: one sentence: an alias of a knowledge-graph entity can name a different thing; the questions ask which thing the alias names.
- `rule`: `SAME_ENTITY_TRUE` and `SAME_ENTITY_FALSE` of `same_entity_rule.py`.
- `alias`: the suspect alias.
- `holder`: snapshot of X with `jev.entity_snapshot` limits (at most 10 aliases without the suspect alias, 6 observations of at most 280 characters).
- `others`: `other_1` ... `other_k`, snapshots of each Y with the same limits. At most 8; more than 8 makes the case `unsure` without a request.
- `evidence`: for at most 3 documents that gave the alias to X (newest first): the title, the extracted entity (name, type, aliases) of that document, and at most 2 windows of at most 400 characters of `raw_text` around the alias. Windows only with Q3 answered "yes".

### 7.2 Questions

| Key | Type | Instructions | Criteria |
| :--- | :--- | :--- | :--- |
| `alias_names_holder` | `noul` | Does `alias` name `holder` itself? | true: `alias` is a spelling or case variant, an abbreviation or acronym, a translation, or a rename of `holder`. false: `alias` names a different referent: a version, release, or edition; the vendor or a product; a part; a broader or narrower concept; a related or rival thing. |
| `alias_owner` | `choice` | Which entity does `alias` name in the evidence? | `holder`: the entity `holder`. `other_1` ... `other_k`: that entity of `others`. `unlisted`: a thing that is not in `holder` or `others`. |
| `same_other_<n>` | `noul` | Are `holder` and `other_<n>` the same referent? (one for each Y) | `SAME_ENTITY_TRUE`, `SAME_ENTITY_FALSE` |

A C2 case with no Y as a name uses the holders of the shared alias as `others`.

The option keys are in UTF-8 byte order `holder` < `other_1` < ... < `unlisted`. Thus a tie gives `holder`, which keeps the alias (the safe result).

### 7.3 Decision table (Route)

`p_h` = `alias_names_holder.noul`; `o` = `alias_owner.choice`, `c` = its `confidence`; `p_n` = `same_other_<n>.noul`. Thresholds `T_same`, `T_keep`, `T_drop`, `T_c` are server settings without a default; they must be set before the first run (no fallback defaults). They come from the labels (Section 9.3).

| Order | Condition | Proposal |
| :--- | :--- | :--- |
| 1 | any `p_n ≥ T_same` | `duplicate` with the Y of the highest `p_n` |
| 2 | `p_h ≥ T_keep` and `o = holder` and `c ≥ T_c` | `keep`; for C1 and C2 `keep_ambiguous` (the alias stays on more than one entity) |
| 3 | `p_h ≤ T_drop` and `o = other_n` and `c ≥ T_c` | `move` to that Y (for C1 the alias is the name of Y, thus `move` is "remove from X") |
| 4 | `p_h ≤ T_drop` and `o = unlisted` and `c ≥ T_c` | `remove` |
| 5 | any other result | `unsure` |

A result against itself (for example `o = holder` with `p_h ≤ T_drop`) is row 5.

## 8. Actions

### 8.1 Remove and move

- `remove_alias`: remove the alias from X. Add a ban (X, alias).
- `move_alias`: remove the alias from X, add it to Y when Y does not have it as a name or an alias. Add a ban (X, alias).
- The name of an entity never changes. An alias equal to the name of X is never a case.
- After the change: write the entity with `upsert_entity` (FTS body included) and sync the entity embedding as the resolver does (`sync_entity_space_embeddings`) when the knowledge base has a target space.

### 8.2 Rollback

- One action is rolled back alone: restore the alias lists in `before` for each entity of the action, but only for the alias of the action (a later change to other aliases stays). Remove the ban. Set `rolled_back_at` and `rolled_back_by`, and the case `rolled_back`.
- When no remaining source of X gave the alias (`Provenance`), the rollback does not add it back and reports this.
- The rollback is available in the console and in the CLI. Tests come before the control is shown (the resolver rollback control is still off for this reason, `DECISION_STREAM_AND_HEATMAP_MATRIX_DESIGN.md` status).

### 8.3 Ban

A ban (X, alias) means: this alias does not name X. The resolver reads the bans of the knowledge base:

- Gate 1a and 1b do not match X through a banned alias. (A match by the name of X stays.)
- `_execute_reversible_merge` and the create step do not add a banned alias to X. The decision record lists it in `rollback_payload.banned_aliases` (the rollback payload already records what was added; this records what was not).

This is the only change of the resolver in phases H1 to H4. The invariants of Gate 2 stay in front of each merge path.

### 8.4 Merge of duplicate nodes

A `duplicate` proposal needs a merge of two existing entities: aliases, observations, sources, relations, and embeddings move from Y to X, and Y goes. The code has no such operation now, and a reversible form needs the full reversible merge of [`REVERSIBLE_MERGE_IDEAS.md`](../ideas/REVERSIBLE_MERGE_IDEAS.md). Until the owner decides Q5:

- A `duplicate` proposal makes a pair review item (reason `alias_collision`, `snapshot_source='current'`), so that people give the label "same" or "different" by consensus (`GRAPH_BUNDLE_REVIEW.md` §5.5).
- The case shows the label. No merge happens.

## 9. Roles, safety, and gate

### 9.1 Roles

Each action class (`remove`, `move`, `merge`) has a role. The role is a server setting of the administrator.

| Role | Effect |
| :--- | :--- |
| `propose` | The case waits for an editor. Initial role of `remove` and `move`. |
| `auto` | The case is applied at once (`actor = engine:auto`). The editors of the knowledge base get a notification with the rollback control. Only after the gate (Section 9.3) and an owner decision. |

`merge` has only `propose` until H6. `keep` and `unsure` never change the graph.

### 9.2 Safety

- **Run cap.** In `auto`, one sweep applies at most N actions for each knowledge base (server setting, no default). The rest go to `propose`. Reason: a systematic error of the engine stays small.
- **Circuit breaker.** Three engine errors in a row stop the requests for 600 s (as `jev.py`, `CIRCUIT_FAILURE_THRESHOLD`, `CIRCUIT_COOLDOWN_S`). The cases stay `open`.
- **Verify.** After Apply, Detect runs on X and Y. A new C1 or C2 case from the change, or a missing name, rolls the action back (status `verify_failed`).
- **Pinned model.** The run records the model. An evaluation uses one model version (Jev decision 8).
- **No engine, no action.** Without a Gemini key the case status is `engine_error:no_key`. A manual repair by an editor (Section 10) works without the engine.

### 9.3 Labels and gate

- Labels: the verdicts `apply` and `reject` of editors, and the consensus labels of the pair review items for `duplicate`. A verdict on an `auto` action is the rollback (a false action) or no rollback within 14 days (counted as not checked, not as correct).
- The evaluation report (`claire alias-repair report`, `GET /api/admin/alias-repair/report`) gives for each action class and model: proposals, labels, true and false actions, precision with the 95% Wilson lower bound, the result for each threshold, and the cases that went to `unsure`.
- Gate for `auto`: the gate of `DECISION_STREAM_AND_HEATMAP_MATRIX_DESIGN.md` decision 7 (zero false actions, precision 98% or more), unless the owner sets a different gate for `remove` and `move` (Q4). The report changes no role; the owner changes the role.

## 10. Interfaces

### 10.1 CLI (ASD-STE100 English)

- `claire alias-repair scan [-t KB] [--json]`: Detect only. Prints the counts of C1, C2, C3 and the cases. No model call. No change.
- `claire alias-repair ask [-t KB] [--limit N]`: Build case and Ask for the open cases.
- `claire alias-repair list [-t KB] [--status S]`, `claire alias-repair show CASE`.
- `claire alias-repair apply CASE --action remove|move [--to ENTITY]`, `claire alias-repair reject CASE`, `claire alias-repair rollback ACTION`.
- `claire alias-repair report`.

### 10.2 HTTP

- `GET /api/v1/kbs/{kb}/alias-repair/cases` (capability `read`), `POST /api/v1/kbs/{kb}/alias-repair/cases/{id}/verdict` and `POST /api/v1/kbs/{kb}/alias-repair/actions/{id}/rollback` (the capability that changes the graph of the knowledge base: the owner of a personal knowledge base; a moderator or the administrator of a shared knowledge base), `POST /api/v1/kbs/{kb}/alias-repair/sweep` (same capability).
- `GET /api/admin/alias-repair/report` (administrator).
- Each route goes into `ROUTE_POLICY` (`src/claire/api/security.py`) and the API reference.

### 10.3 Console

- A panel "별칭 수선" (name per Q1) on the page of each knowledge base that has the data bundle control. It renders inside `console_shell.html` with `ClaireConsoleUI` (AGENTS.md "Console UI").
- Each case: X and each Y (name, type, aliases, short observations), the alias, the evidence windows, the probabilities of each question, the proposal, and the controls `apply` (with the action), `reject`, `unsure`. The applied actions have `rollback`.
- All text through en and ko catalog keys from the start.

## 11. Phases

| Phase | Content | Model call | Graph change |
| :--- | :--- | :--- | :--- |
| H0 | Detect and `claire alias-repair scan`. Measure C1, C2, C3 on the production graph bundle. | No | No |
| H1 | Tables, journal, ban, `remove_alias`, `move_alias`, rollback, the ban check in the resolver (Section 8.3). Manual repair with the CLI. | No | Manual only |
| H2 | Build case, Ask, Route. Cases get proposals. Nothing is applied. | Yes | No |
| H3 | HTTP routes, console panel, verdicts. An approved case is applied. Graph bundle export. | Yes | With approval |
| H4 | Evaluation report. Role `auto` for a class that passed the gate (owner decision for each class). | Yes | Automatic for a class with the role `auto` |
| H5 | Admission check at ingest (Q6): the merge and create steps do not add an alias that is the name of another entity of the knowledge base; they make a case instead. | No | Prevention |
| H6 | Merge of duplicate nodes (Q5). | Yes | With approval |

H0 comes first: the counts on the whole production graph decide the size of H2 and H3 (data before decisions).

## 12. Tests

Unit tests only for interfaces, I/O, and external calls:

- Decisions client: the request shape (keys, option order, criteria text), the parse of `noul` and `choice` answers, both error shapes (HTTP 400 code and `prompt_feedback.block_reason`), no key. A fake `create` function, as in `tests/test_decisions_prelabel.py`.
- Store: write and read of each table, the unique open case, cascade on the purge of a knowledge base and on the delete of an entity.
- Resolver interface: a banned alias does not match and is not added; the decision record lists it.
- Rollback: an action and its rollback give the alias lists of before; the ban goes; no re-add when no source remains.
- Graph bundle: the new review tables and `REVIEW_SCHEMA_VERSION`.
- HTTP: `ROUTE_POLICY` entries; a member of another knowledge base gets 403.

End-to-end: one Playwright spec through `scripts/e2e.sh`: a knowledge base with a C1 pair, a sweep with a fake engine, the case in the console panel, `apply`, the alias gone, `rollback`, the alias back.

## 13. Owner questions

| # | Question | Options | Recommendation |
| :--- | :--- | :--- | :--- |
| Q1 | Name. "셀프 힐링" is the word of the request. The code already has `heal_graph` ("그래프 수복": dangling relations, ghost entities), a different concept. | (a) English `alias self-repair`, code `alias_repair`, Korean "별칭 수선". (b) Korean "별칭 자가 치유". (c) Other. | (a): no collision with `heal_graph`; "self" is the loop of Section 5, not a word in the UI. |
| Q2 | Version aliases (C3, 246 aliases). The rule of 2026-11-20 says that versions are different referents, but the graph keeps them as aliases of the family. | (a) Out of scope; Detect counts them only. (b) Cases for C3; the repair removes them and the next version gets its own entity. (c) A separate design for version entities. | (a) now, (c) later: a removal without version entities loses the lookup of 246 names. |
| Q3 | Evidence windows of `raw_text` go to the Google API. The pre-label sends entity snapshots only. | (a) Yes, for all knowledge bases (as the pre-label decision of 2026-11-20: public information, input use acceptable). (b) Only for public knowledge bases. (c) No windows. | (a): the question "which thing does the alias name" depends on the source text. |
| Q4 | Gate for `auto` of `remove` and `move`. A false removal makes a missing merge (low risk), not a false merge. | (a) The merge gate (zero false actions, precision 98% or more, about 150 positives). (b) Zero false actions in at least 60 positives (95% Wilson lower bound about 0.94). (c) Never `auto`. | (b): the error is of the low-risk kind (`DECISION_STREAM_AND_HEATMAP_MATRIX_DESIGN.md` "Asymmetric risk"). |
| Q5 | Merge of duplicate nodes (H6) needs the full reversible merge of `REVERSIBLE_MERGE_IDEAS.md`. | (a) Make that idea a design now. (b) Label only (pair review) for now. | (b): first see how many C1b pairs the labels confirm. |
| Q6 | Admission check at ingest (H5). It changes the resolver: an alias that is the name of another entity is not added. | (a) Yes, after H3. (b) No. | (a): without it each new document can bring the same kind of pollution. |
| Q7 | Engine use for the personal knowledge bases of members with the server key. | (a) Yes, as the pre-label. (b) Administrator account only, as Jev. | (a): same data scope as the pre-label. |

## 14. Rejected alternatives

- **A generative model as the repair engine.** It gives a reason, but each call is about 10 s (`judge_same_entity` p50, `GEMINI_DECISIONS_API_IDEAS.md` §3.1), its probability is self-reported, and the output must be parsed. The Decisions API gives calibrated probabilities in one call for all questions of a case.
- **A workflow engine (for example LangGraph).** The graph of Section 5 has ten nodes and no loop inside one run. A small state machine on the case status is sufficient and adds no dependency.
- **Automatic repair from the start.** No labels exist. The Jev evaluation showed that rare positives need a long label period (`JEV_EVALUATION.md` §1.5).
- **Repair records in the document metadata.** A repair acts on entities of many documents; it has no single document.
- **A change of the stored extractions.** `extractions.raw_response` is the raw model response and the source of `Provenance`. A ban acts at resolution time instead.

## 15. Limits

- The counts are from one graph bundle of knowledge base 0. Other knowledge bases are not measured.
- The accuracy, latency, calibration, and price of `gemini-decision-1` are vendor claims. The data region and the version policy are not stated.
- The two error descriptions of the documentation do not agree (Section 4).
- An outgoing federation payload uses the stored extraction, thus a wrong alias of an old extraction still goes to other servers. A ban acts only on this server.
- C1 by name only: a wrong alias that is not the name or alias of another entity (for example a vendor that has no entity) is found only through C2 or not at all.
