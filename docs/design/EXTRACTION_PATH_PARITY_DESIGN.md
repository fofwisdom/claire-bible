# One Extraction Policy for the API Path and the Agent Client Path

- **Status**: Decided, in implementation. The owner locked `PO1` to `PO7` on 2026-12-11 (Section 11.1). Work units `PP1` to `PP7` (Section 12) run under the subagent execution, audit, and verification protocol (Section 13). Section 14 records the progress of each unit.
- **Date**: 2026-12-11 (revised 2026-12-11 after design review: `D8` reclassified as deterministic/non-LLM, `D4`/`D5`/`D10`/Section 5 factual fixes, `PX3` embedding cache key and security/fallback contract, `PO2` predicate narrowing, `PO7` Layer 4 gate choice, and Section 13 subagent execution/audit/verification protocol)
- **Owner request** (2026-12-11, in order):
  1. "에이전트 클라이언트 통해 적재할 때 산출 차이가 발생하는 것처럼 보입니다. 팩트 엔지니어링 진행하세요."
  2. "API 호출 시에 적용되는 AsciiDoc 작성이 ChatGPT에서는 전혀 동작 안 하는 것처럼 보여요. 이러한 제 추론도 착시인지 감수해주세요."
  3. "같아야했는데 다른 점이 무엇인가요?"
  4. "에이전트 클라이언트는 Claude가 만든건데 왜 다르게 했지? 데이터 실측을 통한 결론인가? 왜 잘 만들어져 있는 서버 데이트와 설정을 따르지 않고 왜 별도의 소프트웨어를 만드는 거야. 일 좀 제대로 하자. API프로바이더 및 에이전트 클라이언트의 데이터 그래프 및 워크플로우 그래프 그려요. 그리고서 서로 다른다면 왜 다른지 API프로바이더의 정책을 따르지 않은 경위를 작성해요. 그리고 불필요하게 API프로바이더의 정책에 어긋나지 않도록 참조해서 관리하는 장기 유지보수 방안 설계하세요."
  5. "이번 설계 작성할 때 대화 세션에 기억해두는 요소 없이 모두 문서에 남기세요." and "대화 세션에 기억해두는 요소 없이 모두 문서에 남기는 이유는 Claude 성능 및 수준 평가를 위해서입니다."
- **Basis**: local code at commit `eb1b4796`. Server `claire.bible` ran `c5d1f6d5`. Server `claire.orbrium.net` ran `e222f7b3`. The 4 commits between `e222f7b3` and `c5d1f6d5` do not change extraction code (`git diff --stat e222f7b3 c5d1f6d5 -- src/` has no extraction file). Two support bundles and two Silvercord pages (Section 2.1).
- **Related**: [`AGENT_DRIVEN_EXTRACTION_AND_EMBEDDING_DESIGN.md`](AGENT_DRIVEN_EXTRACTION_AND_EMBEDDING_DESIGN.md) (`AED4-rev`, `AED9`), [`DECLARATIVE_TBOX_AND_RULE_INFERENCE_DESIGN.md`](DECLARATIVE_TBOX_AND_RULE_INFERENCE_DESIGN.md) Section 4.3, [`AGENT_CLIENT_COMMON_SPEC.md`](AGENT_CLIENT_COMMON_SPEC.md), [`DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md`](DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md), [`../implementation/EXTRACTION.md`](../implementation/EXTRACTION.md) Section 9.

Terms in this document:

- **API path**: an ingest with `extraction_mode = 'provider'`. The server calls its LLM provider (`src/claire/ingest/pipeline.py::_extract_resolve_store_impl`).
- **Agent path**: an ingest with `extraction_mode = 'client'`. An agent client (Codex, Claude, Antigravity) writes the extraction and the server stores it (`src/claire/ingest/client_extraction.py::submit_client_extraction`).
- **Reference policy**: the rules of the API path. The owner request 4 makes the API path the reference.
- **Path difference**: a difference in stored data that comes from the path (server code), not from the model. A model difference (two models write different text from the same prompt) is not a path difference.

---

## 1. Problem

The owner ingested the same YouTube video through the two paths and saw different results. The owner asked for the facts, then asked which differences should not exist.

The answer has two classes:

1. **Model differences.** The two runs used different models (`gemini-4-hydrogen-high` and `GPT-6`). Text, body length, entity names, and entity choice change with each generation. These differences are normal and are not the subject of this design.
2. **Path differences.** The server stores the same kind of data with different rules, and runs different steps, only because the path is different. Section 6 lists them (`D1` to `D10`). These differences should not exist unless the transport makes them necessary.

No document required that the two paths store the same graph from the same extraction. No test checks it. Thus the two implementations moved apart (Section 7).

---

## 2. Measured comparison [measured]

### 2.1 Sources

| Item | API path | Agent path |
| :--- | :--- | :--- |
| Server, commit | `claire.bible`, `c5d1f6d5` | `claire.orbrium.net`, `e222f7b3` |
| Silvercord page | `https://claire.bible/silvercord/xfz8mg8zk6ggsmr6` | `https://claire.orbrium.net/silvercord/gm3nfvej2t4pmvtp` |
| Support bundle | `sb3_9LCOZ8uu…` (archive folder `support_bundle_1bc60800`) | `sb3_7DnEzWGH…` (archive folder `support_bundle_126b0e3c`) |
| Document | `doc_84ec988ef484`, knowledge base 0 | `doc_bc36d058f197`, knowledge base 1 (personal) |
| Ingest | Telegram, `raw_inbox` 828, `extraction_mode = provider` | MCP `extract_stage`, `raw_inbox` 11, `extraction_mode = client` |
| Model | `gemini-4-hydrogen-high`, effort `high` | `GPT-6` through Codex (`oauth_client_id = https://chatgpt.com/oauth/codex/client.json`) |
| Extraction row | `extractions.id` 925 | `extractions.id` 10, `schema_version = agent-extract-v1` |

The support bundle links are capability links: a holder can download the bundle without login. The `claire.bible` bundle holds the raw text and logs. Thus this document gives only the first characters of each token. The owner has the full links.

Method: download of the 4 links with `curl`, `zstd -d` and `tar x` of each bundle, then a comparison of `tracked_document/*.json`, `telemetry/mcp_records.jsonl`, `diagnostics/system.json`, and the `docdata` JSON in each Silvercord page.

### 2.2 Equal input (not a cause)

| Check | Result |
| :--- | :--- |
| Source | Same URL `https://www.youtube.com/live/PIyWsfbS4oc`, same `content_hash` `86d7b610…`, 35,499 characters, `raw_truncated = false`. |
| Text given to the model | API path: `meta.full_content = true`, thus `doc_to_prompt` gives the full text (limit 100,000 characters). Agent path: 4 `extract_read` calls, 91,469 response bytes, against 84,961 UTF-8 bytes of raw text plus framing. Both outputs use the `[영상 설명]` part at the end of the text. |
| Prompt | Both `extract-v14` and body template `standard-v5`. The agent called `extract_spec` (36,661 bytes) at 00:40:35 UTC, before `extract_claim`. |
| Server code | No extraction change between the two server commits. |
| Grounding | Each claim that was checked has a source in the raw text (for example `3,000번 계정 코드에 예비비`, `2027년 1월 1일`, `120만 원`, `1월 4일`). |

### 2.3 Output

| Item | API path | Agent path | Class |
| :--- | :--- | :--- | :--- |
| Summary | 415 characters | 249 characters | model |
| Body (`detail`) | 7,474 characters; HTML: h2 5, h3 9, strong 40, li 24, NOTE/IMPORTANT 2, mark 2, xref 2, hr 4, code 8, `:toc:` | 3,215 characters; HTML: h2 7, h3 0, strong 9, li 2, no admonition, no mark, no xref | model (same prompt `standard-v5`, both valid AsciiDoc, see Section 3 step 4) |
| Entities stored | 17 (Tool 8, Concept 5, Org 2, Person 1, Event 1) | 22 (Concept 14, Tool 7, Article 1) | model |
| Entity names | Source form: 옴니이솔, 마켓플레이스, 시스코 듀오, Oracle | Latin forms that are not in the raw text: OmniEsol, Marketplace, Cisco Duo, Oracle Database | model |
| Relations in the model output | 19 | 28 | model |
| Relations stored | 22 (19 − 1 dropped + 4 symmetric `integrates_with`) | 30 (28 + 2 symmetric) | path (`D3`) |
| Relation confidence stored | 1.0 for all 22 | 0.9 for all 30 | **path (`D1`)** |
| Relation `fact` sentence | none | 28 of 28 relations from the model | **path (`D2`)** |
| Entity resolution | 17 × `CREATE_NEW`; `entity_judge` 35 calls | 22 × `CREATE_NEW`; no judge | **path (`D5`)** |
| Relation discovery | `relation_judge` 10 calls, 0 accepted (`meta.relation_log`) | none | **path (`D6`)** |
| Watch classification | `watch_enabled = 0`, `watch_reason = "llm: …"` | `watch_enabled = NULL`, `watch_reason = NULL` | **path (`D7`)** |
| Model lineage | `meta.model_lineage` with 7 stages | no `model_lineage`; `meta.client_extraction` | path (`D9`) |

`latest_summary` is `null` in the agent-path bundle because the bundle hides it for a private knowledge base (`src/claire/ops/support_bundle.py`, `target_is_admin`). This is not a data difference.

---

## 3. Investigation record

This section records the investigation steps and the answers in the session, also the answers that the owner rejected. The owner asked for this record (request 5).

1. **Download and unpack.** Section 2.1 method.
2. **First report (answer to request 1).** It gave the equal input, a full output table, and a split into "path structure" and "model judgement". Fault: it was long and mixed model differences with path differences in one list. It also claimed that "the server API path drops the invalid relation silently" and listed the Gemini aliases from speech-recognition errors (`VRLB`, `VLB`, `BRB`, `아이유`, `에지지 아이오`, `전기 청구`) as a finding. These are correct facts but not answers to the question.
3. **Check of the bundle-only fields.** `latest_summary = null` came from bundle redaction, not from the data.
4. **AsciiDoc review (answer to request 2).** Facts: the same template text (`rendition_template("standard").build_instructions`) goes to both paths. The same sanitizer (`sanitize_rendered_detail`) and the same renderer make the HTML. The agent body is valid AsciiDoc and passed `_validate_asciidoc_detail`. It uses few elements (table in Section 2.3). Rule check against `standard-v5`: the agent body breaks rule 9 (source form of proper nouns); the API body breaks rule 10 (abbreviations ERP, SSO, MFA, SI, BOM, CRM without the full name). Conclusion: "AsciiDoc does not work" is not correct; "AsciiDoc is used very little" is correct. Fault: the answer was long.
5. **First answer to request 3 (rejected).** It gave (a) body format, (b) entity names, (c) "the server gives a different schema for each path". The owner rejected it: (a) and (b) are model differences that change with each generation, and (c) was too vague. Correct class for (a) and (b): model differences (Section 1).
6. **Second answer to request 3 (accepted as the base of request 4).** It gave `D1`, `D2`, `D3`, `D7`, and `D5`/`D6` with code locations.
7. **Origin of 0.9 (request 4).** `git log -S'confidence: float = 0.9'` gives only `556b8318` (2026-11-21). The design document of that work and the implementation documents have no item about relation confidence or about a relation schema that differs from the API path. The commit message has no reason. There is no measurement record. Section 7 has the full history.
8. **Code comparison of the two store functions.** `_extract_resolve_store_impl` and `_ingest_core` (API path) against `_validate_and_normalize_payload` and `submit_client_extraction` (agent path). Section 6 has the result.

---

## 4. Workflow graph

Red nodes are steps where the two paths differ (Section 6). Grey nodes are the same code or the same rule in both paths.

```mermaid
flowchart TD
    classDef diff fill:#fde2e2,stroke:#c62828,color:#000
    classDef same fill:#eeeeee,stroke:#616161,color:#000

    subgraph API["API path: extraction_mode = provider"]
        A0["Ingest request<br/>(web UI, Telegram, CLI, feed)"] --> A1["Fetch and stage raw text<br/>full_content"]
        A1 --> A2["Call extract_graph<br/>extract_system_prompt (extract-v14)<br/>JSON schema: ExtractionResult"]
        A2 --> A3["Summary<br/>(same call, or summarize slot)"]
        A3 --> A4["Call render_detail<br/>template standard-v5"]
        A4 --> A5["Resolve each entity<br/>resolve_or_create + judge_fn (LLM)<br/>+ Jev shadow + Decisions shadow"]
        A5 --> A6["Observations to propositions"]
        A6 --> A7["Each relation: validate_edge_for_commit<br/>invalid: drop, count relations_rejected<br/>unknown type: provisional + proposal<br/>confidence = Relation default 1.0<br/>fact, valid_from: always empty"]
        A7 --> A8["Symmetric edges, contradiction tags"]
        A8 --> A9["relation_judge cross-links<br/>(max 3 per entity, 10 per document)"]
        A9 --> A10["Hooks: contribution revisions, theme match,<br/>alias correction detect, bridge suggestions,<br/>auto contribution"]
        A10 --> A11["classify_watch (LLM)"]
        A11 --> A12["Document merge candidate check"]
    end

    subgraph AG["Agent path: extraction_mode = client"]
        B0["extract_stage (MCP)"] --> B1["Stage raw text<br/>full_content"]
        B1 --> B2["extract_spec: same prompts<br/>JSON schema: ClientExtractionPayload"]
        B2 --> B3["extract_claim, extract_read (pages)"]
        B3 --> B4["Agent writes summary, entities, relations,<br/>detail (same template), in one payload<br/>entity_search for grounding"]
        B4 --> B5["extract_submit dry_run: gates<br/>summary verdict, AsciiDoc lint, evidence spans<br/>invalid relation: error<br/>unknown rel.type: error; seed type + proposed_type: provisional proposal"]
        B5 --> B6["Commit: server embeddings,<br/>entity named by entity_id: merge (Gate 5 only)<br/>else resolve_or_create without judge"]
        B6 --> B7["Observations to propositions<br/>(+ observation_metadata)"]
        B7 --> B8["Each relation: validate_edge_for_commit<br/>confidence = payload value (default 0.9)<br/>fact, valid_from, evidence: stored"]
        B8 --> B9["Symmetric edges, contradiction tags"]
        B9 --> B10["Hooks: contribution revisions, theme match,<br/>auto contribution, bridge suggestions,<br/>alias correction detect"]
        B10 --> B11["No document merge candidate check<br/>(deterministic, D8)"]
        B11 --> B12["No relation_judge<br/>No classify_watch (AED4-rev, D6–D7)"]
    end

    class A2,A5,A7,A9,A11,A12 diff
    class B2,B5,B6,B8,B11,B12 diff
    class A0,A1,A3,A4,A6,A8,A10,B0,B1,B3,B4,B7,B9,B10 same
```

---

## 5. Data graph

The graph shows which payload field each path can write, and where it goes. A field with "API: never" can not come from the API path, because the API schema does not have it.

```mermaid
flowchart LR
    subgraph IN_API["API schema: ExtractionResult<br/>src/claire/extract/provider.py"]
        PA_S["summary, worldview_hint, key_claims"]
        PA_E["entity: name, type, aliases,<br/>observations, proposed_type, bridge_targets"]
        PA_R["relation: source, target,<br/>type, proposed_type"]
    end

    subgraph IN_AG["Agent schema: ClientExtractionPayload<br/>src/claire/ingest/client_extraction.py"]
        PB_S["summary, worldview_hint, key_claims,<br/>detail, renditions, evidence, model, lang, focus"]
        PB_E["entity: same fields +<br/>entity_id, observation_metadata,<br/>based_on, evidence"]
        PB_R["relation: same fields +<br/>fact, confidence (default 0.9),<br/>valid_at, invalid_at, valid_from, valid_to,<br/>source_id, target_id, evidence"]
    end

    subgraph SERVER_ONLY["Server steps (API path only)"]
        J1["entity_judge answers"]
        J2["relation_judge answers"]
        J3["classify_watch answer"]
        J4["model_lineage"]
    end

    T_REL[("relations<br/>confidence, props.fact,<br/>valid_from, valid_to, provisional")]
    T_PROP[("propositions<br/>literal_text, confidence,<br/>valid_from, valid_to")]
    T_EV[("proposition_evidence<br/>quote, start, end")]
    T_ENT[("entities<br/>aliases, observations, props.based_on")]
    T_DOC[("documents<br/>watch_enabled, watch_reason,<br/>meta.resolution_log, meta.relation_log,<br/>meta.model_lineage, meta.client_extraction")]
    T_PROPOSAL[("proposals<br/>entity_type, relation_type")]

    PA_R -->|"confidence 1.0, fact empty"| T_REL
    PB_R -->|"confidence from payload, fact"| T_REL
    T_REL -->|"mirror"| T_PROP
    PB_R -->|"evidence (agent only)"| T_EV
    PA_E --> T_ENT
    PB_E -->|"+ based_on (agent only)"| T_ENT
    PB_E -->|"observation_metadata (agent only)"| T_PROP
    PB_E -->|"meta.resolution_log (when resolved, not entity_id)"| T_DOC
    PA_R -->|"unknown type: provisional"| T_PROPOSAL
    PB_R -.->|"rel.type unknown: rejected"| T_PROPOSAL
    PB_R -->|"seed rel.type + proposed_type: provisional"| T_PROPOSAL
    J1 -->|"entity_judge entries in meta.resolution_log"| T_DOC
    J2 --> T_REL
    J2 --> T_DOC
    J3 --> T_DOC
    J4 --> T_DOC
```

Effect of a stored value (code readers):

- `relations.confidence` is copied into `propositions.confidence` and into the symmetric edge (`materialize_symmetry_for_edge`). It goes out in graph queries (`src/claire/store/queries.py`, key `confidence`) and is shown on the contradiction console (`console_graph.js`). When two documents assert the same edge, `upsert_relation` keeps the maximum. Thus an edge first stored by the agent path stays 0.9 until an API-path document asserts it again.
- `relations.props.fact` becomes `propositions.literal_text` and is read again by rule inference (`src/claire/store/inference.py`).

---

## 6. Difference inventory

### 6.1 Path differences

| ID | What | API path (reference) | Agent path | Code |
| :--- | :--- | :--- | :--- | :--- |
| `D1` | Confidence of an asserted relation | 1.0 (`Relation.confidence` default, `src/claire/ontology/base.py:67`) | The payload value; the schema default is 0.9 (`ClientExtractedRelation.confidence`, `client_extraction.py:171`). In the measured run all 28 relations had 0.9. | `pipeline.py:2088`, `client_extraction.py:2270` |
| `D2` | Content fields that only one schema has | The schema has no `fact`, no time fields, no evidence, no `observation_metadata`, no `based_on`. The store code reads `fact`, `valid_from`/`valid_at`, `valid_to`/`invalid_at` with `getattr` (`pipeline.py:2076`–`2079`), but the values are always empty. | All these fields are accepted and stored. | `provider.py:72`–`85`, `client_extraction.py:107`–`200` |
| `D3` | Relation that breaks domain/range | Dropped; only `report.relations_rejected` counts it (measured: `임상민 part_of 더존비즈온`) | Dry run returns `tbox_domain_violation`; the agent must change the payload | `pipeline.py:2080`–`2083`, `client_extraction.py:1572`–`1574` |
| `D4` | Relation type that is not in the TBox | Stored as provisional; a `relation_type` proposal is logged (`TBoxRegistry.validate_relation` returns `ok=True, provisional=True`) | Dry run returns `unknown_relation_type` when `rel.type` is not a seed type (`client_extraction.py:1569–1570`); when `rel.type` is a seed type with `rel.proposed_type` set, it stores the edge as provisional and logs a `relation_type` proposal (`client_extraction.py:2257–2260`) | `tbox.py:486`–`487`, `client_extraction.py:1569`–`1570`, `2257`–`2260` |
| `D5` | Entity merge decision | `resolve_or_create` with the LLM judge (`judge_same_entity_prompt`) for candidates in the borderline band; Jev and Decisions shadows record | `resolve_or_create` without `judge_fn`: borderline candidates are not judged (trace `no_judge`) and a new entity is created. An entity that the agent names by `entity_id` runs `_build_merged_referenced_entity` (`client_extraction.py:1668–1707`), which enforces Gate 5 alias collision/exclusion rules and strips `same_as` in non-`real` worldviews, but skips similarity thresholds, `passes_hard_invariants` / `disjoint_with` class conflict checks, `judge_fn`, and `meta.resolution_log` recording. | `pipeline.py:1935`–`1947`, `client_extraction.py:1668`–`1707`, `2097`–`2116`, `resolver.py:805` |
| `D6` | Cross-link relation discovery | `relation_judge` for candidate pairs (`judge_relationship_prompt`) | Not run | `pipeline.py:2102`–`2210` |
| `D7` | Watch classification | `ensure_watch_classification` (`classify_watch_prompt`) sets `watch_enabled` and `watch_reason` | Not run; both stay `NULL` | `pipeline.py:688`, `pipeline.py:2736` |
| `D8` | Document merge candidate check | `_run_document_merge_candidate_check` after each ingest (calls `src/claire/extract/document_merge.py`, zero model calls per `PRINCIPLES A2`, takes no `provider` argument) | Not run (omitted deterministic hook) | `pipeline.py:706`, `pipeline.py:2395`–`2408`, `document_merge.py:1`–`4` |
| `D9` | Model lineage | `meta.model_lineage` (stages, models, effort, calls) | `meta.client_extraction` only | `pipeline.py:1620`–`1830`, `client_extraction.py:2300`–`2318` |
| `D10` | Summary verdict | `GeminiProvider` calls `clean_plain_summary` (`gemini_provider.py:646, 1047`) and `service.py` checks `is_corrupted_summary` / `is_preface_summary` only for repair or diagnostics (`service.py:1450, 1905`); `evaluate_summary_verdict` has no caller in the API path | A rejection gate in `_validate_summary` alongside `is_corrupted_summary` and `is_preface_summary` | `client_extraction.py:1127`–`1135`, `gemini_provider.py:646, 1047`, `service.py:1450, 1905` |

Only **`D5` to `D7`** come from `AED4-rev` ("a request of an agent client never runs the server API"): those three steps call the server LLM, and `AED4-rev` did not give a replacement. By contrast, **`D8`** (`_run_document_merge_candidate_check`) is a deterministic post-commit check in `src/claire/extract/document_merge.py` with zero LLM calls and no `provider` parameter; it was simply omitted from `submit_client_extraction` and is restored unconditionally in `PP2`.

### 6.2 Equal in both paths [code]

- Extraction prompt (`extract_system_prompt`) and body prompt (`standard-v5`), through `build_extraction_prompt_bundle`.
- Body cleanup and HTML rendering (`sanitize_rendered_detail`, `render_to_html`).
- Edge validation function `validate_edge_for_commit`, symmetric edges, contradiction tags.
- Server-side embeddings of entity frames.
- Alias admission check in `resolve_or_create` (Gate 5).
- Post-commit hooks: contribution revisions, theme match, auto contribution, bridge suggestions, alias correction detect.

### 6.3 Not compared

- Effort: the API path applies an effort (`high` in the measurement). The agent path has no effort setting. The owner did not ask about it.
- Re-extraction and regeneration paths (`force=True`, `graph_only`).

### 6.4 Differences found by the `PP2` map (2026-12-11)

A read-only subagent compared the two store paths step by step after `PP1` (44 steps). It found more differences than Section 6.1. The IDs continue after `D10`. The column "Decision" is the decision of the coordinator under the authority that the owner delegated for small decisions; the owner can change each one. "Align" means that both paths do what the API path does now, unless the row says more. The implementer of `PP2` checks each row against the code before the change.

| ID | What | API path (reference) | Agent path | Decision |
| :--- | :--- | :--- | :--- | :--- |
| `D11` | Entity type that is not a seed type | `classify_entity_type` keeps the raw type and stores the entity as provisional | Dry-run errors `unknown_entity_type` and `tbox_abstract_class` | Split as `PO7` (a). `unknown_entity_type`: provisional on both paths (as `D4`); the dry run gives a warning, not an error. `tbox_abstract_class`: stays a dry-run error (a TBox rule, as `D3`); allowed difference. |
| `D12` | Item checks of the agent dry run: `entity_name_invalid`, `invalid_proposed_type`, `invalid_observation`, `entity_id` checks, `duplicate_entity_type_conflict`, `hard_invariant_violation`, `relation_self_loop`, `tbox_cycle_detected`, `dangling_relation_endpoint` | Drops self-loops, cycles, and missing endpoints; the resolver (Gate 5) refuses a colliding alias | Dry-run error | Allowed difference (interactive gate, same class as `D3`). A corrected payload gives the same graph; `PT2` checks this. |
| `D13` | Entity frame text for the embedding | `format_entity_frame` of the raw `ExtractedEntity` | Frame of the normalized entity | Align to one frame of the normalized fields, the frame that `sync_entity_space_embeddings` also uses. A small change of the reference. |
| `D14` | Entity `provisional` flag | From `classify_entity_type` only | From `proposed_type` | Align to the API path. |
| `D15` | How a relation endpoint is found | Exact name among the payload entities | Also normalized names, resolved names, and a KB-wide name lookup | Align to the API path, plus the envelope references `source_id` / `target_id` (interpretation 1). The KB-wide name lookup goes. A name with no match gives `dangling_relation_endpoint` in the dry run (`D12`). |
| `D16` | Proposal rows and relation `props` | Raw `proposed_type`, raw names as proposal context, no `props["proposed_type"]` | Stripped value, resolved names as context, `props["proposed_type"]` | Align to the API context and `props`. Both paths strip `proposed_type` and log no proposal when it is empty. Stored rows stay. |
| `D17` | Relation that fails at apply time (a merge changed an endpoint type after a clean dry run) | Dropped and counted | 422 and a full rollback | Align: drop, count, and report it (`relations_dropped`). The agent result gets an additive warning list. |
| `D18` | Document `meta` keys of each run | `resolution_log` only when decisions exist; `heatmap_matrix`; a stale `relation_log` or `relation_shadow` stays, because `update_document_meta` merges keys | `resolution_log` always (`[]`); no heatmap | Align to one fixed key set on each run: `resolution_log` (`[]` when empty), `has_decision_stream`, `heatmap_matrix`, `relation_log` and `relation_shadow` (removed when empty). Each path removes the provenance keys of the other path. This corrects the reference: the graph rollback reads an old `resolution_log` again. |
| `D19` | `notices_for_ingest` | Runs | Does not run | Align. |
| `D20` | Order and conditions of the post-commit hooks | One order | Another order; theme and auto contribution only with settings, else `recompute_personal_worldview` | Align to one order. Both paths keep the `recompute_personal_worldview` branch when there are no settings. |
| `D21` | Transaction and embedding mechanics | Commit per entity; lazy embedding | Atomic commit; embeddings before the transaction; `fail_on_target_error`; refusal without an embedding provider (`C2`) | Allowed difference (`commit_mode`, `C2`). |
| `D22` | Clean-up of the earlier run on re-extraction | Graph rollback only; old proposals stay | Deletes the old `extractions` and `proposals` rows | Allowed difference; Section 6.3 does not compare re-extraction. Not scheduled. |
| `D23` | Side effects of the detail write | `set_document_detail` marks presentations as stale and syncs the published object | Guarded UPDATE without these effects | Align at the caller: a db helper without commit after the guarded UPDATE. |
| `D24` | Relation id and timestamps | Id prefix `rel_` | Id prefix `r_`; commit time | Align the id prefix; both paths take the time from the provenance. |
| `D25` | `extractions.raw_response` | Provider JSON | Payload dump and provenance | Allowed difference (provenance). |
| `D26` | Bridge targets | Hint from the document or the extraction; validates with the payload type, then checks the class of the resolved type | Hint from the payload; validates with the resolved type | Align to the API rule. |
| `D27` | Expand queue | Runs | Does not run | Allowed difference (`AED4-rev`). Checked in `PP2` part 1: the expand worker (`service.run_expand_queue`, `expand_document`) calls the server LLM (`select_followups`, `judge_gate`) and ingests each child with no extraction mode, thus with the first available mode of the account. |
| `D28` | `promote_parent_jobs` | Runs | Does not run | No alignment. Checked in `PP2` part 1: only `create_waiting_jobs` makes jobs that wait on a parent, and only the API path calls it (not for a staged source); the agent path requests renditions in `meta` only. Thus no job waits on an inbox row that the agent path staged. Not checked: each path that reuses an inbox id. |
| `D29` | Document permalink row | Not made at ingest | The commit makes the permalink, because the commit response has `permalink_url` | Allowed difference (the response contract of the agent path). Found by `PT2` in `PP2` part 1. |

---

## 7. History: why the agent path does not follow the reference policy

| Date | Commit or document | Event |
| :--- | :--- | :--- |
| 2026-11-20 | `AGENT_DRIVEN_EXTRACTION_AND_EMBEDDING_DESIGN.md` `AED1`–`AED11` | The design defines the agent path by its security gates (`AED9`: framing, strict schema, deterministic checks, atomic commit). It says the agent extracts "knowledge matching Claire's ontology schema". No item says that the payload schema must be the API schema, and no item says that the two paths must store the same graph. |
| 2026-11-21 | `556b8318` "Implement agent-driven extraction, OAuth 2.1, and client bundle delivery" | The implementation session wrote `ClientExtractedRelation` as a new model with `fact`, `confidence: float = 0.9`, `valid_at`, `invalid_at`, `evidence`. It did not reuse `ExtractedRelation`. It wrote `submit_client_extraction` as a second store implementation (1,308 new lines in `client_extraction.py`) and did not reuse `extract_resolve_store`. The commit message, the design document, and the implementation documents give no reason for 0.9 and no measurement. |
| 2026-11-24 | `AED4-rev` | A request of an agent client never runs the server API. Thus the server LLM steps (`D5`–`D7`) can not run for the agent path. The decision record does not name these steps and does not give a replacement. (`D8`, the deterministic document merge candidate check, does not call a model and was omitted simply because `submit_client_extraction` maintained a separate post-commit hook chain.) |
| 2026-12-01 | `DECLARATIVE_TBOX_AND_RULE_INFERENCE_DESIGN.md` Section 4.3 (status "Proposed") | The design takes `ClientExtractedRelation` as the start point and adds `valid_from`, `valid_to`, and `observation_metadata` to the agent schema only. It does not add them to `ExtractionResult`. |
| 2026-12-02 | `93447f2c` | The API store code reads `fact` and the time fields with `getattr`, but `ExtractedRelation` does not have them. Since then the API path has code for fields that it never receives. |
| 2026-12-11 | This investigation | The owner sees the differences on two production servers. |

Cause: there are two schemas and two store implementations of one job, and no test that compares them. Each later change touched one side only. The structure, not one wrong value, caused the drift.

Answer to the owner question "데이터 실측을 통한 결론인가?": no. There is no measurement and no recorded reason for 0.9 or for the agent-only fields.

---

## 8. Goal

1. **The same extraction content gives the same stored graph on both paths.** This is the parity rule of this design. A model difference stays possible; a path difference does not.
2. **The reference policy has one source in code.** The agent path reads the reference schema, the reference store function, and the reference judge inputs. It does not copy them.
3. **A path difference is allowed only when the transport makes it necessary,** and it is in one list in code (`ALLOWED_PATH_DIFFERENCES`) with a reason. A test fails for each difference that is not in the list.
4. **`AED4-rev` stays true.** The agent path does not call the server LLM.

---

## 9. Design

### 9.1 One content schema (`PX1`)

- Define the extraction content once in `src/claire/extract/provider.py`: `ExtractionContent` with the fields of today's `ExtractionResult` (summary, worldview_hint, key_claims, entities, relations).
- `ExtractionResult` (API path) is `ExtractionContent` plus the internal fields `raw_response`, `model`, `prompt_version`.
- `ClientExtractionPayload` (agent path) is made from `ExtractionContent` with strict settings (`extra="forbid"`, `strict=True`), plus **envelope fields** only. Envelope fields exist because of the transport, not because of the content: `schema_version`, `model`, `detail`, `renditions`, `lang`, `focus`, and the judgement answers of Section 9.3.
- The content fields that only the agent schema has today (`D2`) either move into `ExtractionContent` (both paths) or leave the agent schema. Owner decision `PO1`.
- Relation confidence is not a content field. The server sets it: 1.0 for an asserted relation on both paths (`D1`). The agent schema loses `confidence`.

### 9.2 One store function (`PX2`)

- New module `src/claire/ingest/extraction_store.py` with two functions that both paths call:
  - `plan_extraction(conn, content, *, kb_id, worldview) -> StorePlan`: no writes. It resolves names to candidates, validates relations with `validate_edge_for_commit`, and classifies each relation as store, store provisional (`D4`), or drop (domain/range, `D3`). It lists the judgement requests (Section 9.3).
  - `apply_extraction(conn, plan, judgements, *, provenance, commit_mode) -> StoreReport`: the writes of today's two functions (entities, observations, relations, symmetric edges, contradiction tags, proposals, shared post-commit hooks including `_run_document_merge_candidate_check` for `D8`, `resolution_log`, `relation_log`, watch fields).
- `commit_mode` keeps the transaction difference that the transport needs: `per_entity` for the API path (no open transaction across a provider call) and `atomic` for the agent path (zero partial writes).
- **`D8` restoration in `PP2` (no `PO3` dependency)**: `_run_document_merge_candidate_check` (`src/claire/extract/document_merge.py`) is deterministic with zero model calls (`PRINCIPLES A2`). `apply_extraction` runs it unconditionally on both paths in `PP2`.
- **`D3` / `D4` dry-run behavior (`PO7`)**: do not silently weaken `AED9` Layer 4 quality checks on the agent path. `D4` aligns on both paths through `plan_extraction` (or stays strict per `PO7`). For `D3` (`tbox_domain_violation`), owner decision `PO7` selects whether the agent `dry_run` keeps returning an `error` (recommended, listed in `ALLOWED_PATH_DIFFERENCES` as a transport-justified interactive check) or downgrades `D3` to a `warning` so an unedited payload drops invalid relations identically to the API path.
- The agent-only gates that protect the server (framing, strict schema, AsciiDoc lint, evidence span check) stay in `client_extraction.py`. They are envelope checks. The summary verdict gate (`D10`) moves into `plan_extraction` for both paths, or leaves the agent path: owner decision `PO4`.

### 9.3 Server judgements without the server API (`PX3`)

Only **`D5`–`D7`** need an LLM answer (`D8` does not call a model and moves to `PP2`). `AED4-rev` forbids the server LLM for the agent path. Staged delivery is recommended: implement **Phase A (`PP1`, `PP2` including `D8`, `PP5`)** first to close all zero-LLM path drift with `PT1`/`PT2`, then evaluate duplicate-entity rates against agent token/round-trip cost before executing **Phase B (`PP3`, `PP4`, `PP6`)** under `PO3`.

Options for `D5`–`D7`:

| Option | What | Cost | Result |
| :--- | :--- | :--- | :--- |
| `J-A` (recommended) | The agent answers the same questions. `extract_submit(dry_run=True)` returns `judgement_requests` that `plan_extraction` builds with the same code, thresholds, and caps as the API path (`MergeCandidate` for the borderline band, `RelationCandidate` up to 3 per entity and 10 per document, one watch question). Each request carries the server prompt text (`judge_same_entity_prompt`, `judge_relationship_prompt`, `classify_watch_prompt`). The commit payload carries `judgements` (envelope field). `apply_extraction` applies the same decision rules to the answers. | More agent work per document (on the user's tokens, which is the purpose of the agent path). One more protocol step. Server embeddings at dry run (the candidates need vectors); cache them per entity frame by `(embed_pin, sha256(entity_frame_text))` — never by `content_hash`, because editing entities between `dry_run=True` and commit changes entity frames while `content_hash` stays constant. | Same rules, same caps, same records (`resolution_log`, `relation_log` with `provider = agent_client`). `AED4-rev` stays true. |
| `J-B` | The server runs the judges with its own API for agent documents. | Breaks `AED4-rev`. Server cost for agent-path users. | Full parity, but against an owner decision. |
| `J-C` | No change. The list of allowed differences names `D5`–`D7`. | Zero work now. | Duplicate entities grow in agent-path knowledge bases (borderline candidates become new entities); no watch, no cross-links. |

`J-A` validation, safe-fallback, and `AED9` security contract:

1. **Strict answer types**: `judgements` uses `ConfigDict(extra="forbid", strict=True)` keyed by `request_id` (`same_entity: bool`, `relation_type: <seed type | null>`, `watch_enabled: bool`, `watch_reason: str | None`). Free-form entity/relation mutations are forbidden.
2. **Invalid answers rejected**: any unknown `request_id` or malformed `judgements` entry fails validation with HTTP 422 / `dry_run` error.
3. **Unanswered requests never auto-merge or auto-link**: if a commit omits an open `request_id`, `apply_extraction` falls back to the deterministic safe default (create new entity / skip cross-link / leave `watch_enabled = NULL`) and records `agent_unanswered` in `resolution_log` / `relation_log`.
4. **Candidate `entity_id` normalization**: an entity that the agent names by `entity_id` is resolved as a candidate through the same hard invariants (`passes_hard_invariants`, `disjoint_with`, Gate 5 alias rules, worldview firewall) and `J-A` judge gate, not merged blindly (`D5`).
5. **`AED9` isolation**: `judgement_requests` expose existing personal-KB entity names/observations to the isolated `claire-extractor` subagent alongside untrusted source text, so `apply_extraction` re-checks all hard invariants, TBox domain/range/acyclicity, and worldview rules deterministically regardless of the agent's answer.

The Jev shadow and the Decisions shadow have no decision role. Whether they run for agent-path documents (they use the server key) is a separate question: owner decision `PO5`. This design does not extend them.

### 9.4 Parity tests: the maintenance mechanism (`PX4`)

These tests keep the rule true after each later change. A change to one path that the other path does not get fails a test.

- `PT1` **Schema parity** (`tests/test_extraction_path_parity.py`): the content fields of `ClientExtractionPayload` minus the envelope list equal the fields of `ExtractionContent`, at each nesting level (entity, relation, bridge target). A new field on one side fails the test until it is on both sides or in the envelope list with a reason.
- `PT2` **Store parity**: one fixed `ExtractionContent` fixture with each case (known relation, unknown relation type, domain/range violation, symmetric relation, borderline entity, alias collision, document merge candidate check `D8`). Path 1: `MockProvider` returns the fixture through `extract_resolve_store`. Path 2: `submit_client_extraction` with the same content and (in Phase B) the same judgement answers. The test compares all rows of `entities`, `relations`, `propositions`, `proposition_evidence`, `proposals`, `document_merge` candidates, and the `documents` fields, and allows only the entries of `ALLOWED_PATH_DIFFERENCES` (provenance: `extractions.provider`, `extractions.model`, `meta.extraction_origin`, `meta.client_extraction`, `meta.model_lineage`, plus `PO7`-approved `D3` gate difference and `D5`–`D7` if `PO3 = J-C`).
- `PT3` **Judgement input parity**: the judge inputs of the API path and the `judgement_requests` of the agent path come from one builder; the test compares them for the `PT2` fixture.
- `PT4` **E2E**: one agent-path extraction in `tests/e2e_agent_extraction/` checks that dry run returns `judgement_requests` and warnings, and that the commit stores confidence 1.0, the provisional relation, `document_merge` candidates, and the watch fields.

The global test rule of the owner (unit tests at interfaces between modules, at I/O, and at calls to external libraries; one E2E test for a new feature) covers these tests: `PT1`–`PT3` test the interface between the two paths and the store; `PT4` is the E2E test.

### 9.5 Documentation (`PX5`)

- After implementation, [`EXTRACTION.md`](../implementation/EXTRACTION.md) Section 9 gets one table "Allowed path differences" that is the same list as `ALLOWED_PATH_DIFFERENCES`.
- A proposal for one line in `AGENTS.md` ("a change to the extraction schema or the extraction store changes the reference and keeps `tests/test_extraction_path_parity.py` passing"): owner decision `PO6`. This design does not write it.

### 9.6 Stored data (`PX6`)

Relations that the agent path stored with 0.9 have no measured basis for that value. A self-completing migration updates `confidence = 1.0` ONLY on asserted relations (and their mirrored asserted propositions and symmetric edges) where **`confidence = 0.9` AND every source document in `sources` has `extraction_origin = 'agent_client'`**. Rows with another explicit confidence (for example `0.6`) or corroborated by any API-path extraction are untouched. Owner decision `PO2`. Operators do nothing; the migration runs at startup and keeps all other data.

---

## 10. Out of scope

- Model differences (Section 1 class 1): body length and format, entity names, entity choice. The parity rule does not try to make two models write the same text.
- Effort control for the agent path.
- Server API calls for agent-path documents (only as option `J-B`).

---

## 11. Owner decisions

| ID | Question | Options | Recommendation |
| :--- | :--- | :--- | :--- |
| `PO1` | Agent-only content fields (`fact`, `valid_at`, `invalid_at`, `valid_from`, `valid_to`, relation and entity `evidence`, `observation_metadata`, `based_on`) | (a) Remove them from the agent schema (reference policy as it is). (b) Add them to `ExtractionContent`, thus also to the Gemini JSON schema and the API path. (c) Add only the fields that a measurement shows in use. | (c). Measured use in this run: `fact` in 28 of 28 relations, all time fields empty, no evidence. Before the decision, count the use on the production servers (agent-path rows with non-empty `props.fact`, time fields, `proposition_evidence`). For a field that goes to (b), measure the Gemini output size and cost on a sample in development first. |
| `PO2` | Rewrite stored `confidence = 0.9` on agent-only asserted relations to `1.0` (`PX6`) | yes / no | yes (exact predicate: `confidence = 0.9` and every document in `sources` has `extraction_origin = 'agent_client'`) |
| `PO3` | Server judgements for the agent path (`PX3`, `D5`–`D7` only; `D8` runs in `PP2`) | `J-A` / `J-B` / `J-C` | `J-A` (staged after Phase A `PP1`+`PP2`+`PP5` so `D5`–`D7` cost vs duplicate-entity rate is evaluated cleanly) |
| `PO4` | Summary verdict gate (`D10`) | (a) gate in both paths through `plan_extraction`; (b) remove the gate from the agent path | (a), after a count of how many API-path summaries the gate would reject (telemetry `summary_verdict`) |
| `PO5` | Jev and Decisions shadows for agent-path documents | run / do not run | No recommendation; this design does not extend the shadows. |
| `PO6` | One line in `AGENTS.md` (`PX5`) | add / do not add | add |
| `PO7` | `D3` / `D4` `dry_run` gate policy (`PX2`) | (a) Keep `D3` (`tbox_domain_violation`) as a `dry_run` `error` in `ALLOWED_PATH_DIFFERENCES` (preserving `AED9` Layer 4) and align `D4` provisional handling across both paths; (b) Downgrade `D3` to a `dry_run` `warning` so unedited payloads drop invalid relations identically to the API path | (a) |

### 11.1 Locked answers (owner, 2026-12-11)

The agent asked the 7 questions in the session with the recommendations of the table above (no recommendation was changed). The owner answered each question. The answers to `PO1` and `PO4` are not the recommended options: the owner selected the option that takes the reference policy as it is.

| ID | Recommendation | Owner answer | Effect on the work units |
| :--- | :--- | :--- | :--- |
| `PO1` | (c) | **(a)** Remove the agent-only content fields from the agent schema. | `PP1` removes `fact`, `valid_at`, `invalid_at`, `valid_from`, `valid_to`, relation `evidence`, entity `evidence`, `observation_metadata`, and `based_on` from the agent schema. No measurement on the production servers is necessary. |
| `PO2` | yes | **yes** | `PP5` runs with the exact predicate of Section 9.6. |
| `PO3` | `J-A` | **`J-A`** | Phase B (`PP3`, `PP4`, `PP6`) runs after Phase A. |
| `PO4` | (a) | **(b)** Remove the gate from the agent path. | `PP2` removes the summary rejection of `D10` from `_validate_summary`. |
| `PO5` | none | **Do not run.** | The Jev shadow and the Decisions shadow do not run for agent-path documents. `ALLOWED_PATH_DIFFERENCES` names them. |
| `PO6` | add | **add** | `PP7` adds the line to `AGENTS.md`. |
| `PO7` | (a) | **(a)** | `D3` stays a `dry_run` error on the agent path (entry in `ALLOWED_PATH_DIFFERENCES`). `D4` is provisional on both paths. |

Interpretations by the agent (small decisions that the answers do not state; the owner can change each one):

1. **`PO1` scope.** The fields that leave the agent schema are exactly the fields of the `PO1` question. The agent-only fields `entity_id` (entity), `source_id` and `target_id` (relation), and the top-level `evidence` list are not in the question. They are references to stored entities and grounding spans, not extraction content, thus they stay as envelope fields with a reason in the envelope list of `PT1`. `entity_id` keeps its behaviour of today in Phase A; `PP3` changes it (Section 9.3 item 4).
2. **`PO1` and stored data.** Rows that the agent path stored before this change (`relations.props.fact`, time fields, `proposition_evidence` spans, `props.based_on`) stay as they are. No migration removes them.
3. **`PO1` and the API store code.** The API store code that reads `fact` and the time fields with `getattr` (`93447f2c`, Section 7) has no input after `PP1` on both paths. The one store function of `PP2` reads only the fields of `ExtractionContent`.
4. **`PO1` and other designs.** [`DECLARATIVE_TBOX_AND_RULE_INFERENCE_DESIGN.md`](DECLARATIVE_TBOX_AND_RULE_INFERENCE_DESIGN.md) Section 4.3 added `valid_from`, `valid_to`, and `observation_metadata` to the agent schema only. `PO1` (a) removes them. If a later decision wants one of these fields, the field goes into `ExtractionContent` (both paths), not into one path.
5. **`PO1` and the agent clients.** The extractor template (`agent_clients/common/agents/extractor.md.tmpl`) and the rules template (`agent_clients/common/rules/AGENTS.md.tmpl`) name some of the removed fields. `PP1` updates each text that tells an agent to write a removed field, and gives the bundle a new revision. An old bundle that sends a removed field gets a `dry_run` schema error and reads the current schema from `extract_spec`.
6. **`PO4` scope.** `D10` names the rejection by `is_corrupted_summary` / `is_preface_summary` and the rejection by `evaluate_summary_verdict` (`client_extraction.py` `_validate_summary`, the last 3 checks). `PP2` removes these 3 checks. The agent path then applies `clean_plain_summary` to the summary, as `GeminiProvider` does, and stores the result. The checks `summary_empty`, `summary_mock_placeholder`, and `summary_markup_leak` are not in `D10`. They stay as envelope checks of the payload format (same class as the AsciiDoc lint, Section 9.2) and get an entry in `ALLOWED_PATH_DIFFERENCES`.
7. **Gate command.** Section 13.2 names `.venv/bin/ruff check`. This repository has no `ruff` (not in `pyproject.toml`, not in `.venv/bin`, not in `PATH`; measured 2026-12-11). The static gate is `.venv/bin/ty check`. The agent does not install a new tool for the gate.
8. **Differences after `D10`.** The `PP2` map found `D11` to `D28`. Section 6.4 gives the decision for each one.
9. **Judgements during `apply_extraction`.** Section 9.2 says that `plan_extraction` lists the judgement requests and `apply_extraction` applies the answers. The resolver asks the judge inside its gate sequence, and the candidates of entity N exist only after entities 1 to N-1 are stored; relation candidates exist only after resolution. Answers made before `apply_extraction` would need a second, read-only copy of the resolver, which is the drift that this design removes. Thus `apply_extraction` takes a judgement port (`JudgementSource`) and asks it at the same points as today. The API path gives a port that calls the provider. In `atomic` mode, `apply_extraction` refuses a port that calls a provider (`AED4-rev`). In `PP2` the agent path gives a port with no answers (`D5`–`D7` stay as today). `PP3` gives a port that answers from the agent `judgements`, and `PT3` compares the requests that the port received with the `judgement_requests` of the dry run.
10. **Stored 0.9 in old extraction JSON.** `build_graph_from_extraction` (`contributions.py`) and the provenance reader (`decision.py`) take the server value for an asserted relation (`Relation` default 1.0) and ignore a stored `confidence` (Section 14 notes 1 and 2).
11. **`schema_version` default.** `PP3` changes the protocol version (`agent-extract-v3`) and makes the field required, so an old bundle gets a clear version error. `PP2` does not change it.

Owner answers for `PP3` (2026-12-11; the agent asked after the read-only `PP3` map found that Section 9.3 cannot be built as written):

| ID | Question | Owner answer |
| :--- | :--- | :--- |
| `PO8` | How the dry run makes the judgement requests, when the resolver asks the judge in the middle of the writes (interpretation 9) | **Rolled-back simulation.** Each dry run runs the store of the commit (the same code and decision points as the API path) in a write transaction that it always rolls back, and records each request. Accepted costs: a write lock for about the time of a commit at each dry run, embedding calls at dry run (`C2` stays; a cache by `(embed_pin, sha256(entity_frame_text))` removes the second call at commit), and up to 3 dry-run rounds, because an answer can change the later requests. |
| `PO9` | Section 9.3 item 2 ("unknown `request_id` → 422"), when a correct SAME answer can remove a later request | **C: issued-id record.** The server stores each issued `request_id` for each claim (a new table, self-completing migration). An id that was never issued for the claim → 422 `unknown_judgement_request`. An id that was issued but that the commit run does not ask → no effect, recorded as `agent_unused`. |

Interpretations for `PP3` by the agent (small decisions; the owner can change each one):

12. **Answer fields.** The answers carry what the API path stores from the judge: same entity `same_entity`; relationship `relation_type` (seed type or null), `direction`, `confidence`, `reason`; watch `watch_enabled`, `watch_interval_days`, `watch_reason`. Section 9.3 item 1 names fewer fields; without the others `PT2` cannot be equal.
13. **Request ids.** Entity ids of new entities are random, thus the ids use stable keys: `sha256` of the entity frame text with an occurrence number, the stored id for a stored entity, and `document_id|content_hash` for the watch request. Each id also hashes the exact prompt: an answer can change a later question (a SAME answer changes a shared candidate), and a changed question must get a new id, not the old answer.
14. **Log source.** No per-entry provider key in `resolution_log` / `relation_log`. The document provenance (`meta.extraction_origin`, `meta.client_extraction.judgements` with answered, unanswered, unused) names the source of all answers of one document. An omitted answer has the outcome `agent_unanswered`.
15. **`entity_id`.** A reference adds the stored entity as the first borderline candidate of the resolver and counts as a SAME answer for it; the gates (hard invariants, `disjoint_with`, Gate 5 alias rules, worldview firewall) run as for each candidate, and the merge is in `resolution_log`. The blind merge (`build_merged_referenced_entity`) goes. If Gate 1 merges the entity into another entity, the dry run warns `entity_reference_not_used`.
16. **Watch.** One watch step in `apply_extraction` on both paths (Section 9.2 lists the watch fields there), one writer, the reason prefix `llm:` on both paths, the same gate as the API path (no watch for a partial document, for excluded sources, and for a refresh of an existing document with new content).
17. **Bundle coupling.** `PP3` changes the version literal in the agent client templates and their test (the build test asserts it); `PP4` adds the judgement procedure and bundle `0.0.22`.

---

## 12. Work units (after the decisions)

### Phase A: Zero-LLM schema, store, `D8`, and migration parity

| Unit | Depends on | Files | Work & Done Criteria | Verification |
| :--- | :--- | :--- | :--- | :--- |
| `PP1` | `PO1` | `src/claire/extract/provider.py`, `src/claire/ingest/client_extraction.py`, `tests/test_extraction_path_parity.py` | Define `ExtractionContent`; build `ClientExtractionPayload` from it plus the explicit envelope list; remove `confidence` from `ClientExtractedRelation`; apply `PO1`. **Done**: `PT1` passes at all nesting levels. | `PT1` |
| `PP2` | `PP1`, `PO4`, `PO7` | new `src/claire/ingest/extraction_store.py`, `src/claire/ingest/pipeline.py`, `src/claire/ingest/client_extraction.py` | Implement `plan_extraction` and `apply_extraction` (`commit_mode`: `per_entity` \| `atomic`); wire both paths to them; delete duplicate store logic from `pipeline.py` and `client_extraction.py`; restore `_run_document_merge_candidate_check` (`D8`) unconditionally on both paths; apply `PO4` (`D10`) and `PO7` (`D3`/`D4`). **Done**: zero duplicate store code; `D8` runs on agent commits; `ALLOWED_PATH_DIFFERENCES` is the sole delta list. | `PT2` (Phase A), `tests/test_pipeline.py`, `tests/test_client_extraction_ae5.py`, `tests/test_client_extraction_embed_and_lease.py`, `tests/test_tbox_inference_ingest.py`, `tests/test_cross_layer_ingest_lexicon.py`, `tests/test_document_merge_candidates.py` |
| `PP5` | `PO2` | `src/claire/store/db.py` (and migration test in `tests/`) | Self-completing migration setting `confidence = 1.0` only where `confidence = 0.9` and every source in `sources` has `extraction_origin = 'agent_client'` (updating asserted relations, asserted propositions, and symmetric edges). **Done**: mixed-source rows and non-0.9 rows stay untouched; migration is idempotent. | Migration unit test on mixed-source copy |

#### `PP2` plan (coordinator, 2026-12-11)

Interfaces in `src/claire/ingest/extraction_store.py`:

- `plan_extraction(conn, content, *, kb_id, worldview, document, references=None, vectors=None) -> StorePlan`. It reads only the fields of `ExtractionContent`. The envelope references (`entity_id`, `source_id`, `target_id`) come in through `references` (interpretation 1). It makes no writes; a test asserts that `conn.total_changes` does not change. `StorePlan` holds the normalized entities (with the frame text of `D13`), the relations with a verdict (`store`, `store_provisional`, or a drop reason), the bridge target errors, and the judgement requests that it can build before resolution.
- `apply_extraction(conn, plan, judgements, *, provenance, commit_mode, vstore, embedder) -> StoreReport`. `judgements` is the port of interpretation 9. `provenance` holds the path, the extraction id, the D8 mode, the hook connection for `atomic` mode, and a finalizer for the provenance keys (`D9`, `D18`). The last step is `_run_document_merge_candidate_check` (`D8`); in `per_entity` mode it runs after the commit, in `atomic` mode on a new connection after `commit_atomic`.
- `ALLOWED_PATH_DIFFERENCES`: entries of the shape `(diff_ids, what, scope, reason, removed_by)`. `scope` lists the `PT2` selectors.

`ALLOWED_PATH_DIFFERENCES` at the end of `PP2`: provenance (`D25`, `meta.extraction_origin`, `meta.client_extraction`, `D9`), effort (Section 6.3), envelope format (Section 9.2, interpretation 6), `D3` (`PO7` (a)), `tbox_abstract_class` (`D11`), the item gates of `D12`, `D21`, `C2`, `D5`, `D6`, `D7` (removed by `PP3`), shadows (`PO5`), `D27`, agent notifications, `D22`. All other differences are aligned.

Steps:

| Step | Work |
| :--- | :--- |
| `W0` | Commit `PP1`. |
| `W1` | `PT2` harness first, with a provisional list of differences, to measure the differences of today. Answer `D27` and `D28`. |
| `W2` | `PO4` (b): remove the last 3 checks of `_validate_summary`; store `clean_plain_summary` of the summary. `PO7` (a): `unknown_relation_type` becomes a warning, and the relation is provisional. `D11`: `unknown_entity_type` becomes a warning, and the entity is provisional. |
| `W3` | `extraction_store.py`: data classes, `plan_extraction`, ports, `ExtractionStoreError`, `ALLOWED_PATH_DIFFERENCES`. New `tests/test_extraction_store.py` (no writes in the plan, stable request ids, relation verdicts). Interpretation 10 (`contributions.py`, `decision.py`). |
| `W4` | `apply_extraction` in `per_entity` mode: move the store loop and the post-commit hooks out of `pipeline.py`; `_extract_resolve_store_impl` calls plan and apply. Delete the `getattr` reads of `fact` and the time fields (interpretation 3). Keep `_auto_contribute_document` and `_start_contribution_revisions` importable from `pipeline.py`. |
| `W5` | `atomic` mode; `submit_client_extraction` calls plan and apply. Keep the result counts of today. |
| `W6` | `D8` as the last step of `apply_extraction` on both paths; remove the separate call in `pipeline.py`. Expect new candidate rows also in regenerate, refresh, and retry. |
| `W7` | The agent dry run uses the verdicts of the plan (`D3` error, `D15` dangling endpoint); the gates of `D11` and `D12` stay. |
| `W8` | Section 14 notes; then the Phase A gate (Section 13.2) and the new tests. |

`PT2` fixture (two fresh databases, the same seed rows with fixed ids, personal KB, `CLAIRE_PROVIDER=mock`): a known relation; an unknown relation type with and without `proposed_type` (`D4`); a domain/range violation (`D3`); a symmetric relation; a Gate 1 link to a seed entity; an FTS-borderline entity; an entity with `proposed_type` (`D14`, `D16`); an alias collision inside the document; a lowercase endpoint name (`D15`); a self-loop; a seed document for `D8`. Path 1 runs the API path with a fixture provider. Path 2 runs dry run, the scripted edits for the expected dry-run codes, and commit. The comparison maps entity ids to `(normalized name, type)`, drops other ids and timestamps, and excludes only the `scope` of `ALLOWED_PATH_DIFFERENCES`. Variants: `D5` (judge says yes), `D6` (a cross-link), `D11`, `D12`. A comparator test changes one row and expects a failure.

Known risks: the resolver can call the embedding provider inside the `atomic` transaction when it merges into a target space (exists today; keep and record); a merge by `entity_id` is not in `resolution_log` (`D5`, `PP3`); in `atomic` mode `apply_extraction` raises `ExtractionStoreError` and does not call `rollback`; the model lineage must be in `meta` before `_auto_contribute_document` copies `meta`; `build_graph_from_extraction` (`contributions.py`) is a third store loop that `PP2` does not wire (it still writes `props.proposed_type`).

### Phase B: Agent answers to server judgements (`D5`–`D7`, only when `PO3 = J-A`)

| Unit | Depends on | Files | Work & Done Criteria | Verification |
| :--- | :--- | :--- | :--- | :--- |
| `PP3` | `PP2`, `PO3 = J-A` | `extraction_store.py`, `client_extraction.py`, `src/claire/api/mcp_tools.py`, `src/claire/api/v1/schemas.py`, `src/claire/extract/resolver.py` | Return `judgement_requests` from `dry_run=True`; validate strict `judgements` in payload (reject unknown `request_id`/malformed answers with 422, fall back safely with `agent_unanswered` when omitted); normalize `entity_id` references through candidate gates + judge; apply watch fields; cache dry-run embeddings per entity frame by `(embed_pin, sha256(entity_frame_text))` (never `content_hash`). **Done**: `PT2` (with judgements) and `PT3` pass; `AED4-rev` and `C2` hold. | `PT2` (with judgements), `PT3` |
| `PP4` | `PP3` | `agent_clients/common/agents/extractor.md.tmpl`, `agent_clients/common/skills/ingest/SKILL.md.tmpl`, `agent_clients/marketplace.toml`, each `client.toml` | Update extractor procedure to answer `judgement_requests` with the server prompts; bump bundle revision `0.0.<n+1>`. **Done**: marketplace build gate and contract tests pass. | `scripts/build_agent_marketplace.py --check`, `tests/test_agent_marketplace_build.py` |
| `PP6` | `PP3` | `tests/e2e_agent_extraction/` | Add `PT4` testing `dry_run` `judgement_requests` + warnings and commit storing confidence `1.0`, provisional relation, `document_merge` candidates, and watch fields. **Done**: `PT4` passes. | `tests/e2e_agent_extraction/test_e2e_client_extraction_ae5.py` (and `CLAIRE_E2E_RUNNER=systemd scripts/e2e.sh` if UI/E2E affected) |

### Phase C: Implementation documentation & parity lock

| Unit | Depends on | Files | Work & Done Criteria | Verification |
| :--- | :--- | :--- | :--- | :--- |
| `PP7` | `PP2` (Phase A) / `PP6` (Phase B) | `docs/implementation/EXTRACTION.md`, `docs/implementation/API_AND_MCP_GUIDE.md`, `docs/implementation/openapi.yaml`, `AGENTS.md` (`PO6`) | Add the "Allowed path differences" table matching `ALLOWED_PATH_DIFFERENCES`; document `judgement_requests`/`judgements` MCP/HTTP contract if Phase B ran; add the `AGENTS.md` parity rule if `PO6` approved. **Done**: docs consistency tests pass. | `tests/test_docs_consistency.py` |

---

## 13. Subagent execution, audit, and verification protocol (for Claude)

### 13.1 Pre-execution lock

Claude MUST NOT write implementation code until the owner resolves `PO1`–`PO7` (Section 11) and records the locked answers in this document. If any decision is still open, stop and ask the owner before starting `PP1` or `PP5`.

### 13.2 Subagent roles and separation of duties

To prevent self-review blind spots, **an implementer subagent never audits or gives the final verification pass on its own diff**. Run each phase with four distinct roles:

1. **Coordinator (Main Claude Agent)**:
   - Confirms `PO1`–`PO7` are locked, dispatches scoped work-unit prompts (`PP1`–`PP7`), passes only verified artifacts between roles, and tracks phase gates.
   - `PP5` (`db.py` migration) touches disjoint files from `PP1`/`PP2` and may run in parallel with `PP1`/`PP2`; all other units follow the dependency table in Section 12.
2. **Implementer Subagent(s)** (write-enabled, scoped strictly to one unit's files):
   - Implements the unit's changes and unit/parity tests.
   - Follows repository rules: zero hard-wrapped code lines, unit tests at module interfaces / I/O / external libraries, minimum one E2E test (`PT4`) for new protocol features, and ASD-STE100 in working prose/comments.
   - Hands off the exact changed file list and unit test output to the Coordinator without declaring the phase complete.
3. **Adversarial Auditor Subagent** (read-only tools only, fresh context, zero write/edit tools):
   - Audits the full diff of each completed unit before the phase moves forward.
   - Must verify every item on the audit checklist against actual code lines (never guess from memory):
     1. *Zero duplication*: no parallel entity/relation store loops remain in `pipeline.py` or `client_extraction.py`; every behavioral difference between paths is explicitly listed in `ALLOWED_PATH_DIFFERENCES`.
     2. *Schema & security invariants*: `ClientExtractionPayload` and `judgements` keep `ConfigDict(extra="forbid", strict=True)`; `AED4-rev` holds (zero server LLM calls on `agent_client` path); `CT4` personal-KB isolation holds; `C2` no-embedding-fallback policy holds.
     3. *Cache & fallback correctness (`PP3`)*: dry-run embedding cache uses `(embed_pin, sha256(entity_frame_text))` (NEVER `content_hash`); omitted `judgements` fall back safely with `agent_unanswered` and never auto-merge or auto-link; `entity_id` references pass hard invariants, Gate 5 alias rules, and worldview firewall.
     4. *Migration safety (`PP5`)*: SQL predicate updates ONLY `confidence = 0.9` rows whose every source document has `extraction_origin = 'agent_client'`, updates mirrored propositions and symmetric edges consistently, and is idempotent.
     5. *Test integrity*: no assertions weakened, skipped, or `xfail`ed in existing suites; no hard-wrapped code lines.
   - Outputs `VERDICT: PASS` or `VERDICT: BLOCKED` with exact `file:line` findings. Any `BLOCKED` finding returns to the Implementer and requires a fresh audit pass.
4. **Independent Verification Subagent** (command runner, read-only on source files — NEVER edits source or tests to make a run pass):
   - Runs the exact phase gate commands after `VERDICT: PASS` and reports raw command output and pass/fail counts:
     - **Phase A gate**:
       - `.venv/bin/pytest tests/test_extraction_path_parity.py tests/test_pipeline.py tests/test_client_extraction_ae5.py tests/test_client_extraction_embed_and_lease.py tests/test_tbox_inference_ingest.py tests/test_cross_layer_ingest_lexicon.py tests/test_document_merge_candidates.py -q`
       - `.venv/bin/ty check` and `.venv/bin/ruff check` on all modified Python files.
     - **Phase B gate**:
       - `.venv/bin/python scripts/build_agent_marketplace.py --check`
       - `.venv/bin/pytest tests/test_agent_marketplace_build.py tests/e2e_agent_extraction/test_e2e_client_extraction_ae5.py -q` (and `PT3`/`PT4` specs)
     - **Phase C gate**:
       - `.venv/bin/pytest tests/test_docs_consistency.py -q`
       - Full parity + migration verification run across Phase A–C touched tests.

### 13.3 Controlled parity re-measurement (after `PP1`–`PP7`)

After `PP1`–`PP7` pass all subagent audit and verification gates, the owner can repeat the measurement of Section 2 with one source on one server and one knowledge base (an API-path ingest and an agent-path ingest). Expected: every row of Section 2.3 with class "path" matches (confidence `1.0`, `fact` per `PO1`, `document_merge` candidate check on both, judge records and watch fields per `PO3`, provenance within `ALLOWED_PATH_DIFFERENCES`). Rows with class "model" can stay different.

---

## 14. Progress record

The coordinator updates this table after each unit passes its audit and its verification. A unit without a commit is not done.

| Unit | State | Commit | Audit | Verification |
| :--- | :--- | :--- | :--- | :--- |
| `PP1` | done (`ExtractionContent`; strict agent models inherit the reference models; `PO1` (a) fields removed; `ENVELOPE_FIELDS`; protocol `agent-extract-v2`; agent client bundle 0.0.21; `PT1` with 29 tests) | this commit | 3 rounds; BLOCKED once (hard-wrapped call arguments in E2E specs), then PASS; notes N1 and N2 fixed | Phase A gate 114 passed; `ty` passed; marketplace `--check` passed; marketplace, docs, and agent extraction tests 168 passed; 17 other affected files 183 passed (11 devnet skips); 7 changed E2E specs passed except `worldview_firewall` T1-F4-01 (see the note below); full unit suite 5172 passed, 2 failed (`test_principal` time-boundary, `test_cb_manuscript_backup`; both pass alone) |
| `PP5` | done (schema v82, `_migrate_v82_agent_relation_confidence`; runs at each `init_db` call, see the note below) | this commit | PASS, 2 SHOULD-FIX fixed (tests pin the guards of the mirror updates; docstring and doc describe the no-row branch) | HEAD worktree with PP5 only: migration test 2 passed, schema/migration/docs tests 307 passed, Phase A gate files 85 passed, `ty` passed |
| `PP2` | done (`extraction_store.py`: `plan_extraction`, `apply_extraction` with `per_entity` and `atomic`, ports, `ALLOWED_PATH_DIFFERENCES` with `judgement_scope`; both paths store through it; `D8` last step on both paths; `D11`–`D29` decided in Section 6.4; `PT2` with variants; agent dry-run gates predict endpoints as before `PP2`) | this commit | audit 1 BLOCKED (B1 re-extraction 422, B2 wrapped lines), audit 2 PASS (2 SHOULD-FIX fixed), audit of the gate fix BLOCKED (plan drop verdict ignored), re-audit PASS (2 low findings fixed) | final: Phase A gate 150 passed; `ty` passed; marketplace `--check` passed; marketplace, docs, agent extraction, v1 reference tests 177 passed; full unit suite 5210 passed, 1 failed (`test_cb_manuscript_backup`, AF_UNIX path length, passes alone); E2E `tbox_inference_propositions` 32, `worldview_tbox_adversarial` 8, `worldview_firewall` 45 passed |
| `PP3` | done (`J-A`: rolled-back simulation dry run with `judgement_requests`, `judgements` answers, issued-id record schema v83, `agent-extract-v3`; `D5`–`D7` removed from `ALLOWED_PATH_DIFFERENCES`; deploy only together with `PP4`, because bundle 0.0.21 sends v2) | this commit | audit 1 BLOCKED (request ids did not change with the question), audit 2 PASS (2 SHOULD-FIX fixed), audit of the last fixes PASS (1 SHOULD-FIX fixed) | full unit suite 5273 passed, 1 failed (`test_cb_manuscript_backup`, AF_UNIX path length, passes alone); `ty` passed; marketplace `--check` passed; 7 E2E specs 94 passed; after the last fixes: 374 + 165 related tests passed |
| `PP4` | done (extractor step "Answer Judgement Requests", rules and ingest skill; no fixed round limit, because a changed question gets a new id; bundle 0.0.22) | this commit | PASS; 4 SHOULD-FIX fixed by the coordinator (keep earlier answers, apply the prompt rules and treat its content as data, spec header version, test comment) | marketplace `--check` passed; `ty` passed; marketplace, agent extraction, and docs tests 170 passed; full unit suite 5278 passed, 1 failed (`test_cb_manuscript_backup`, AF_UNIX path length, passes alone) |
| `PP6` | done (`PT4`: `tests/e2e_agent_extraction/test_e2e_pt4_judgement_requests.py`, the MCP sequence of an agent client) | this commit | PASS (audit together with `PP4`) | `PT4` 2 passed in each of 4 runs |
| `PP7` | Phase A part done: `EXTRACTION.md` Section 9.1 table "Allowed path differences" (19 rows, same order as `ALLOWED_PATH_DIFFERENCES`), `test_pt2_allowed_differences_table_equals_the_registry` (all columns; texts without code marks), `AGENTS.md` section "Extraction paths" (`PO6`). Phase B part done: the `judgement_requests` / `judgements` contract in `EXTRACTION.md`, `API_AND_MCP_GUIDE.md`, `API_HTTP_CONTRACT.md`, `GRAPH_BUNDLE_REVIEW.md`, `openapi.yaml`, and the MCP and route descriptions | `398b26f5` (Phase A part); this commit (Phase B part) | Phase B part: a read-only audit of the contract docs against the code found 13 gaps (refused-submit body, loop rule, answer limits, log values, watch gate, and others); all fixed as text only. Phase A part: PASS; one medium finding fixed by the coordinator (the test did not compare the columns "what" and "reason"); the `AGENTS.md` line is a little wider than the `PO6` proposal text ("for both the API path and the agent client path", "must keep"), same meaning | path parity and docs consistency tests 194 passed; `ty` passed; mutation checks of the table test. Phase B part: `ty` passed; docs consistency, v1 reference (openapi zero diff), path parity, MCP, ae5, agent extraction, route surface tests 290 passed; marketplace `--check` passed |

Notes from the audits (facts for the later units):

- `PP5` has no version gate, as the other steps of `_migrate`. Reason: `init_db` writes the new version also after a failed step, and old agent extractions keep `confidence: 0.9` in `extractions.raw_response`. `src/claire/collaboration/contributions.py` (`build_graph_from_extraction`) reads that value when it builds the graph of a contributed copy, and the copy keeps `meta.extraction_origin`. Thus a contribution of an old agent document can write asserted 0.9 rows again; the step corrects them at the next `init_db` call. `PP2` decides whether the one store function ignores this stored value.
- `src/claire/extract/decision.py` (provenance reader of stored extraction JSON) gives `confidence` 0.9 when a stored relation has none. It is reachable only for a relation with no `proposition_evidence` row for the document. For `PP2`.
- The agent path stores `props["proposed_type"]` on a relation; the API path does not. `PT2` of `PP2` shows this difference.
- `ClientExtractionPayload.schema_version` has the current version as its default, thus a payload without the field is not refused for its version. This existed before `PP1`. For `PP2` or `PP3`.
- Stored inferred edges `RULE_TRANSITIVE_*` from migrated relations keep their old decayed value until the next inference run.
- `PP2` part 1 (W1–W3, interpretation 10; not committed yet): the agent summary gate keeps only the 3 envelope checks; `unknown_relation_type` and `unknown_entity_type` are dry-run warnings and store provisional rows; `extraction_store.py` has `plan_extraction`, the ports, and `ALLOWED_PATH_DIFFERENCES` (18 entries); `contributions.py` and `decision.py` take 1.0. `PT2` (strict `xfail` until W4–W7) showed today: `meta.heatmap_matrix` (`D18`), `account_reputation` rows (`D19`), permalink rows (`D29`), the judge merge of the API path (`D5`), entity `provisional` with `proposed_type` (`D14`), a lowercase endpoint (`D15`), `props.proposed_type` and proposal context (`D16`).
- `PP2` part 2 (W4, API half of W6; not committed yet): `apply_extraction` (`per_entity`) holds the store loop and the post-commit hooks that were in `pipeline.py`; `_extract_resolve_store_impl` keeps the caller steps and gives the ports `ProviderJudgements` and `ProviderEmbedder`; `db.replace_document_meta_keys` (`D18`); `D8` is the last step of `apply_extraction` and runs also for refresh, rebuild, regenerate, and retry (new keyword `is_revision`). Reference changes besides `D13`, `D16`, `D18`, `D24`: the resolver gets the normalized name, aliases, and observations (extra spaces, duplicates, and empty strings no longer reach it); bridge error texts start with the item path; the relation endpoint uses the planned type; `has_decision_stream: false` is written when there are no decisions; `D8` runs before the status "extracted" (same result, `defer_pending=False`).
- `PP2` part 3 (W5, agent half of W6, W7; not committed yet; the first implementer stopped at a usage limit, a second one finished its half-done edits): `apply_extraction` has `commit_mode="atomic"` (hooks, notices, and `D8` after `commit_atomic` on a new connection; no `rollback` inside); `submit_client_extraction` calls plan and apply with `NO_JUDGEMENTS`; the agent store loop, the KB-wide endpoint lookup, and the separate hook block are deleted; the merge by `entity_id` moved to `extraction_store.py`; `dbm.mark_document_detail_changed` (`D23`); the result and `ExtractionSubmitResponse` get `relations_dropped` (`D17`). `PT2` main comparison passes with no difference. Variants: `D5` differs in `meta.resolution_log`, `meta.heatmap_matrix` (the heatmap reads `resolution_log`), and the vector of the referenced entity (the agent path embeds the merged frame before the transaction, as before `PP2`; `D21`, `PP3`); `D6` scope gained the evidence rows of cross-linked propositions. Test changes by decision: `tbox_inference` T3-04 now gets `tbox_domain_violation`, because the endpoint takes the payload type (`D15`); an alias cycle is dropped and reported at commit (`D15`, `D17`).
- `PP2` audit 1: BLOCKED. B1: an agent re-extraction with `entity_id` failed at commit with 422 `unknown_entity_reference` after a clean dry run, because the clean-up of the earlier run (`D22`) prunes the entity before the commit plan reads it (HEAD stored the snapshot again). B2: hard-wrapped calls in new code. S1: `D19` on the agent path used up the daily campaign notice of the account but did not return it. S2: `PT2` variant tests named differences that no registry entry covered. S3: implementation docs still named `evaluate_summary_verdict` in the agent gate and the old place of the store loop. Notes accepted with no change: `D8` now runs before the post-extract cancel check (a cancelled new document is purged with its candidates); small reference changes (proposal context from stripped names, the `bridge_targets_too_many` check before bridge validation, the bridge hint after a refused hint write, `pair_review` committed with the decision meta write, bridge time from the provenance).
- `PP2` fixes after audit 1: B1: `rollback_document_graph_contributions` has `keep_entity_ids`; the agent commit keeps the entities that the payload references (`entity_id`, `source_id`, `target_id`), thus a re-extraction commits (a reference by a relation only to such an entity also commits now; HEAD refused it with 422). B2: calls joined to one line; three new literal lists keep one item per line with a comment (as `ENVELOPE_FIELDS` of `PP1`). S1 (coordinator decision): the agent commit result, `ExtractionSubmitResponse`, and MCP `extract_submit` return `notices` as the API path does; the agent client texts do not mention them yet (`PP4`). S2: `AllowedPathDifference.judgement_scope` holds the selectors that differ only when the judgement answers differ (`D5`, `D6`); the main `PT2` comparison does not exclude graph rows. S3: docs corrected. Audit note N4 was real (the agent dry run planned without the worldview hint that the commit writes, thus a bridge could pass the dry run and fail at commit): the dry run now writes the hint in a transaction that it always rolls back, plans there, and closes it. Open note: on a re-extraction the dry-run cycle check still sees the edges of the earlier run, which the commit removes; this can give a false dry-run error, not a commit error.
- `PP2` audit 2: PASS. Two SHOULD-FIX items, fixed by the coordinator: (1) the dry-run plan connection waited only 5 s for a busy database and failed with an uncaught lock error; `_open_atomic_conn` now uses `DB_BUSY_TIMEOUT_SEC` (30 s) as the other connections of the server do, also for the commit; (2) `AGENT_DRIVEN_EXTRACTION_AND_EMBEDDING_DESIGN.md` gets a revision note for `PO4` (b). Notes with no change: `PT2` cannot see a skipped `D8` on the agent commit (staging registers the same candidate), but `test_agent_commit_runs_the_revision_check_and_registers_candidate` catches it; an entity kept by `keep_entity_ids` keeps the observations of the earlier run without observation propositions (as HEAD did, `D22`); old wrapped signatures that got new parameters stay wrapped; `contributions.build_graph_from_extraction` is still a third store loop that writes `props.proposed_type`. Mutation checks of `PT2`: confidence 0.9 and `props.proposed_type` on the agent path, and a skipped `D8` on the API path, are caught.
- `PP2` verification 1: unit suite, `ty`, marketplace check, `worldview_tbox_adversarial` (8) and `worldview_firewall` (45) passed; `tbox_inference_propositions` failed. T2-F7-01, T2-F7-02, T4-04: a payload names an entity of an earlier document by name only; HEAD found it with the KB-wide name lookup and refused the cycle or the domain/range violation in the dry run (422); after `D15` the dry run sees only the payload entities, and the commit drops the relation (`D17`). This weakened the dry-run gate that the owner kept with `PO7` (a). Coordinator decision: `D15` applies to storage only; the dry-run gates (`D3`, `tbox_cycle_detected`, `relation_self_loop`) predict each endpoint with the KB lookup of HEAD and refuse as HEAD did; the commit keeps the drop of `D17` for a case that the prediction does not see. T1-F6-04 expects `provisional=1` on an entity with a seed type and `proposed_type`: `D14` (API rule) stays, and the spec follows it. T1-F8-02 (two federation Offers, then one `SpanX` entity expected, 2 found) and T1-F8-03 (order-dependent) do not touch the agent store: on a worktree of `1721b003` (`PP1`, without `PP2`) T1-F8-02 run alone failed 3 of 3 times with the same error. It is the same pattern as the flaky T1-F4-01 (federation contributions that merge one entity), not in the scope of this design.
- `PP2` gate fix (after verification 1): the agent validation predicts the gate endpoints with the KB lookup of HEAD (`_GateEndpointPrediction`); T3-04 and the tier-5 alias cycle in `tests/test_tbox_inference_ingest.py` and T3-04 in `e2e/worldview_tbox_adversarial.spec.js` are back to the assertions of HEAD; T1-F6-04 follows `D14`; `inspect-audit` of the E2E seeder returns `proposals`. Audit of the fix: BLOCKED (B1: when a predicted endpoint was a stored entity, the dry run gave only the errors of the prediction and ignored a drop verdict of the plan, thus it accepted a relation that the commit dropped). The coordinator fixed it: the prediction only adds errors, and a drop verdict of the plan is always a dry-run error; the domain-violation test now covers that case. Open note, as HEAD: on a re-extraction the gates see the edges of the earlier run, thus a reversed edge gives a false `tbox_cycle_detected`. Full unit suite before the B1 fix: 5209 passed, 1 failed (`test_cb_manuscript_backup`, AF_UNIX path length, known). After the B1 fix: related unit tests 290 passed; E2E `tbox_inference_propositions` 32 passed, `worldview_tbox_adversarial` 8 passed, `worldview_firewall` 45 passed.
- Found by `PP2` part 1, for W5–W7: (1) the agent dry run accepted a relation that became a self-loop at commit after a merge; the commit refused the whole payload with 422 (`D17` fixes it with a drop). (2) On the API path an invalid `proposed_type` (not snake_case) gives an entity with `provisional` 0 and an observation proposition with `provisional` 1; the agent path refuses the value (`D12`). (3) On the API path a relation with `proposed_type` and a domain/range violation is stored as provisional; the agent dry run gives `tbox_domain_violation` (`D3`, kept by `PO7` (a)).
- `e2e/worldview_firewall.spec.js` T1-F4-01 (federation Offers, `same_as` merge in a `real` KB) fails without `PP1`: on a worktree of `5a2f1690` it failed in 2 of 3 runs (`expect(graphJson.entities.length).toBe(1)`, received 2). The test does not touch the agent payload. The other 44 tests of the spec pass with `PP1`. The flaky test is not in the scope of this design.
