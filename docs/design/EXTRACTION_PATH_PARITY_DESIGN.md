# One Extraction Policy for the API Path and the Agent Client Path

- **Status**: Proposed. Nothing is implemented. Owner decisions `PO1` to `PO6` (Section 11) are open. Work units `PP1` to `PP7` (Section 12) start after the decisions.
- **Date**: 2026-12-11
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
        B4 --> B5["extract_submit dry_run: gates<br/>summary verdict, AsciiDoc lint, evidence spans<br/>invalid relation: error<br/>unknown relation type: error"]
        B5 --> B6["Commit: server embeddings,<br/>entity named by entity_id: merge<br/>else resolve_or_create without judge"]
        B6 --> B7["Observations to propositions<br/>(+ observation_metadata)"]
        B7 --> B8["Each relation: validate_edge_for_commit<br/>confidence = payload value (default 0.9)<br/>fact, valid_from, evidence: stored"]
        B8 --> B9["Symmetric edges, contradiction tags"]
        B9 --> B10["Hooks: contribution revisions, theme match,<br/>auto contribution, bridge suggestions,<br/>alias correction detect"]
        B10 --> B11["No relation_judge<br/>No classify_watch<br/>No document merge candidate check"]
    end

    class A2,A5,A7,A9,A11,A12 diff
    class B2,B5,B6,B8,B11 diff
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
        PB_S["summary, worldview_hint, key_claims,<br/>detail, renditions, model, lang, focus"]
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
    PA_R -->|"unknown type: provisional"| T_PROPOSAL
    PB_R -.->|"unknown type: rejected"| T_PROPOSAL
    J1 --> T_DOC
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
| `D4` | Relation type that is not in the TBox | Stored as provisional; a `relation_type` proposal is logged (`TBoxRegistry.validate_relation` returns `ok=True, provisional=True`) | Dry run returns `unknown_relation_type` | `tbox.py:486`–`487`, `client_extraction.py:1569`–`1570` |
| `D5` | Entity merge decision | `resolve_or_create` with the LLM judge (`judge_same_entity_prompt`) for candidates in the borderline band; Jev and Decisions shadows record | `resolve_or_create` without `judge_fn`: borderline candidates are not judged (trace `no_judge`) and a new entity is created. An entity that the agent names by `entity_id` merges without the server gates and without the judge prompt. | `pipeline.py:1935`–`1947`, `client_extraction.py:2097`–`2116`, `resolver.py:805` |
| `D6` | Cross-link relation discovery | `relation_judge` for candidate pairs (`judge_relationship_prompt`) | Not run | `pipeline.py:2102`–`2210` |
| `D7` | Watch classification | `ensure_watch_classification` (`classify_watch_prompt`) sets `watch_enabled` and `watch_reason` | Not run; both stay `NULL` | `pipeline.py:688`, `pipeline.py:2736` |
| `D8` | Document merge candidate check | `_run_document_merge_candidate_check` after each ingest | Not run | `pipeline.py:706` |
| `D9` | Model lineage | `meta.model_lineage` (stages, models, effort, calls) | `meta.client_extraction` only | `pipeline.py:1620`–`1830`, `client_extraction.py:2300`–`2318` |
| `D10` | Summary verdict | Not used as a gate (`evaluate_summary_verdict` has no caller in the API path) | A rejection gate in `_validate_summary` | `client_extraction.py:1115`–`1140` |

`D5` to `D8` come from `AED4-rev` ("a request of an agent client never runs the server API"): these steps call the server LLM. `AED4-rev` did not give a replacement, thus the steps are missing, not replaced.

### 6.2 Equal in both paths [code]

- Extraction prompt (`extract_system_prompt`) and body prompt (`standard-v5`), through `build_extraction_prompt_bundle`.
- Body cleanup and HTML rendering (`sanitize_rendered_detail`, `render_to_html`).
- Edge validation function `validate_edge_for_commit`, symmetric edges, contradiction tags.
- Server-side embeddings of entity frames.
- Alias admission check in `resolve_or_create` (Gate 5).
- Post-commit hooks: contribution revisions, theme match, auto contribution, bridge suggestions, alias correction detect.

### 6.3 Not compared

- Effort: the API path applies an effort (`high` in the measurement). The agent path has no effort setting. The owner did not ask about it.
- Summary handling inside `GeminiProvider` (`is_preface_summary` use) against `_validate_summary`, line by line.
- Re-extraction and regeneration paths (`force=True`, `graph_only`).

---

## 7. History: why the agent path does not follow the reference policy

| Date | Commit or document | Event |
| :--- | :--- | :--- |
| 2026-11-20 | `AGENT_DRIVEN_EXTRACTION_AND_EMBEDDING_DESIGN.md` `AED1`–`AED11` | The design defines the agent path by its security gates (`AED9`: framing, strict schema, deterministic checks, atomic commit). It says the agent extracts "knowledge matching Claire's ontology schema". No item says that the payload schema must be the API schema, and no item says that the two paths must store the same graph. |
| 2026-11-21 | `556b8318` "Implement agent-driven extraction, OAuth 2.1, and client bundle delivery" | The implementation session wrote `ClientExtractedRelation` as a new model with `fact`, `confidence: float = 0.9`, `valid_at`, `invalid_at`, `evidence`. It did not reuse `ExtractedRelation`. It wrote `submit_client_extraction` as a second store implementation (1,308 new lines in `client_extraction.py`) and did not reuse `extract_resolve_store`. The commit message, the design document, and the implementation documents give no reason for 0.9 and no measurement. |
| 2026-11-24 | `AED4-rev` | A request of an agent client never runs the server API. Thus the server LLM steps (`D5`–`D8`) can not run for the agent path. The decision record does not name these steps and does not give a replacement. |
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
  - `plan_extraction(conn, content, *, kb_id, worldview) -> StorePlan`: no writes. It resolves names to candidates, validates relations with `validate_edge_for_commit`, and classifies each relation as store, store provisional (unknown type, `D4`), or drop (domain/range, `D3`). It lists the judgement requests (Section 9.3).
  - `apply_extraction(conn, plan, judgements, *, provenance, commit_mode) -> StoreReport`: the writes of today's two functions (entities, observations, relations, symmetric edges, contradiction tags, proposals, hooks, `resolution_log`, `relation_log`, watch fields, document merge candidate check).
- `commit_mode` keeps the transaction difference that the transport needs: `per_entity` for the API path (no open transaction across a provider call) and `atomic` for the agent path (zero partial writes).
- The agent dry run returns the `StorePlan` result: dropped relations and provisional relations come back as **warnings**, not errors. The stored result of a payload that the agent does not change is then the same as on the API path (`D3`, `D4`). The agent can still correct a relation after a warning; that is a model action, not a path difference.
- The agent-only gates that protect the server (framing, strict schema, AsciiDoc lint, evidence span check) stay in `client_extraction.py`. They are envelope checks. The summary verdict gate (`D10`) moves into `plan_extraction` for both paths, or leaves the agent path: owner decision `PO4`.

### 9.3 Server judgements without the server API (`PX3`)

`D5`–`D8` need an LLM answer. `AED4-rev` forbids the server LLM for the agent path. Options:

| Option | What | Cost | Result |
| :--- | :--- | :--- | :--- |
| `J-A` (recommended) | The agent answers the same questions. `extract_submit(dry_run=True)` returns `judgement_requests` that `plan_extraction` builds with the same code, thresholds, and caps as the API path (`MergeCandidate` for the borderline band, `RelationCandidate` up to 3 per entity and 10 per document, one watch question). Each request carries the server prompt text (`judge_same_entity_prompt`, `judge_relationship_prompt`, `classify_watch_prompt`). The commit payload carries `judgements` (envelope field). `apply_extraction` applies the same decision rules to the answers. | More agent work per document (on the user's tokens, which is the purpose of the agent path). One more protocol step. Server embeddings at dry run (the candidates need vectors); cache them by `content_hash` for the commit. | Same rules, same caps, same records (`resolution_log`, `relation_log` with `provider = agent_client`). `AED4-rev` stays true. |
| `J-B` | The server runs the judges with its own API for agent documents. | Breaks `AED4-rev`. Server cost for agent-path users. | Full parity, but against an owner decision. |
| `J-C` | No change. The list of allowed differences names `D5`–`D8`. | Zero work now. | Duplicate entities grow in agent-path knowledge bases (borderline candidates become new entities); no watch, no cross-links, no document merge candidates. |

With `J-A`, an entity that the agent names by `entity_id` is a candidate that goes through the same gates and the judge question, not a direct merge. Without this, the agent path keeps a merge rule that the API path does not have (`D5`).

The Jev shadow and the Decisions shadow have no decision role. Whether they run for agent-path documents (they use the server key) is a separate question: owner decision `PO5`. This design does not extend them.

### 9.4 Parity tests: the maintenance mechanism (`PX4`)

These tests keep the rule true after each later change. A change to one path that the other path does not get fails a test.

- `PT1` **Schema parity** (`tests/test_extraction_path_parity.py`): the content fields of `ClientExtractionPayload` minus the envelope list equal the fields of `ExtractionContent`, at each nesting level (entity, relation, bridge target). A new field on one side fails the test until it is on both sides or in the envelope list with a reason.
- `PT2` **Store parity**: one fixed `ExtractionContent` fixture with each case (known relation, unknown relation type, domain/range violation, symmetric relation, borderline entity, alias collision). Path 1: `MockProvider` returns the fixture through `extract_resolve_store`. Path 2: `submit_client_extraction` with the same content and the same judgement answers. The test compares all rows of `entities`, `relations`, `propositions`, `proposition_evidence`, `proposals`, and the `documents` fields, and allows only the entries of `ALLOWED_PATH_DIFFERENCES` (provenance: `extractions.provider`, `extractions.model`, `meta.extraction_origin`, `meta.client_extraction`, `meta.model_lineage`).
- `PT3` **Judgement input parity**: the judge inputs of the API path and the `judgement_requests` of the agent path come from one builder; the test compares them for the `PT2` fixture.
- `PT4` **E2E**: one agent-path extraction in `tests/e2e_agent_extraction/` checks that dry run returns `judgement_requests` and warnings, and that the commit stores confidence 1.0, the provisional relation, and the watch fields.

The global test rule of the owner (unit tests at interfaces between modules, at I/O, and at calls to external libraries; one E2E test for a new feature) covers these tests: `PT1`–`PT3` test the interface between the two paths and the store; `PT4` is the E2E test.

### 9.5 Documentation (`PX5`)

- After implementation, [`EXTRACTION.md`](../implementation/EXTRACTION.md) Section 9 gets one table "Allowed path differences" that is the same list as `ALLOWED_PATH_DIFFERENCES`.
- A proposal for one line in `AGENTS.md` ("a change to the extraction schema or the extraction store changes the reference and keeps `tests/test_extraction_path_parity.py` passing"): owner decision `PO6`. This design does not write it.

### 9.6 Stored data (`PX6`)

Relations that the agent path stored with 0.9 have no measured basis for that value. A self-completing migration can set `confidence = 1.0` for asserted relations (and their asserted propositions) whose only sources are agent-path extractions. The agent can not be shown to have chosen 0.9 on purpose: in the measured run all 28 values were the default. Owner decision `PO2`. Operators do nothing; the migration runs at startup and keeps all other data.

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
| `PO2` | Rewrite stored 0.9 to 1.0 (`PX6`) | yes / no | yes |
| `PO3` | Server judgements for the agent path (`PX3`) | `J-A` / `J-B` / `J-C` | `J-A` |
| `PO4` | Summary verdict gate (`D10`) | (a) gate in both paths through `plan_extraction`; (b) remove the gate from the agent path | (a), after a count of how many API-path summaries the gate would reject (telemetry `summary_verdict`) |
| `PO5` | Jev and Decisions shadows for agent-path documents | run / do not run | No recommendation; this design does not extend the shadows. |
| `PO6` | One line in `AGENTS.md` (`PX5`) | add / do not add | add |

---

## 12. Work units (after the decisions)

| Unit | Depends on | Files | Work | Verification |
| :--- | :--- | :--- | :--- | :--- |
| `PP1` | `PO1` | `src/claire/extract/provider.py`, `src/claire/ingest/client_extraction.py` | `ExtractionContent`; `ClientExtractionPayload` from it plus the envelope list; remove `confidence` from the agent relation; apply `PO1`. | `PT1` |
| `PP2` | `PP1` | new `src/claire/ingest/extraction_store.py`, `pipeline.py`, `client_extraction.py` | `plan_extraction` and `apply_extraction`; both paths call them; delete the duplicate store code in both files; `D3` and `D4` follow the reference; dry run gives warnings. | `PT2` (without judgements), `tests/test_pipeline.py`, `tests/test_client_extraction_ae5.py` |
| `PP3` | `PP2`, `PO3 = J-A` | `extraction_store.py`, `client_extraction.py`, `src/claire/api/mcp_tools.py`, `src/claire/extract/resolver.py` | `judgement_requests` in the dry-run result, `judgements` in the payload, the same decision rules; `entity_id` becomes a candidate; watch fields and document merge candidate check on the agent path; dry-run embedding cache by `content_hash`. | `PT2` (with judgements), `PT3` |
| `PP4` | `PP3` | `agent_clients/common/agents/extractor.md.tmpl`, `agent_clients/common/skills/ingest/SKILL.md.tmpl`, `agent_clients/marketplace.toml`, each `client.toml` | Extractor procedure: answer `judgement_requests` with the given prompts; new bundle revision `0.0.<n+1>`. | `scripts/build_agent_marketplace.py` gates |
| `PP5` | `PO2` | `src/claire/store/db.py` (migration) | Self-completing rewrite of agent-only 0.9 confidences. | Migration test on a copy with mixed sources |
| `PP6` | `PP3` | `tests/e2e_agent_extraction/` | `PT4` | `CLAIRE_E2E_RUNNER=systemd scripts/e2e.sh` with one spec file |
| `PP7` | `PP2`–`PP6` | `docs/implementation/EXTRACTION.md`, `docs/implementation/API_AND_MCP_GUIDE.md`, `AGENTS.md` (`PO6`) | Allowed path differences table; MCP contract of `judgement_requests` and `judgements`. | `tests/test_docs_consistency.py` |

---

## 13. Verification of this design

After `PP1`–`PP7`, the owner can repeat the measurement of Section 2 with one source on one server and one knowledge base: an API-path ingest and an agent-path ingest. Expected: the rows of Section 2.3 that have the class "path" are equal (confidence 1.0, `fact` per `PO1`, judge records present on both, watch fields set on both). The rows that have the class "model" can stay different.
