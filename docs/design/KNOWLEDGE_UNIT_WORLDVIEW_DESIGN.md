# Worldview of Entities and Propositions

- **Status**: Implemented (owner decisions `OD1`–`OD6` locked 2026-12-13, Section 2; work units `UW0` to `UW9` complete, Section 19; verified against `HEAD e4aa3d10`, `SCHEMA_VERSION = 95`): `claire.db` `v85`–`v87`, `src/claire/collaboration/worldview.py`, `extract-v16`, `agent-extract-v4`, `worldview-judge-v2`, `tbox-v2`. All other choices in this document are agent decisions (`AD`, Section 20); `AD9` is superseded by [`WORLDVIEW_INTEGRITY_AND_CURATION_UX_DESIGN.md`](WORLDVIEW_INTEGRITY_AND_CURATION_UX_DESIGN.md) (`claire.db` `v88`).
- **Implementation**: [`EXTRACTION.md`](../implementation/EXTRACTION.md) (§10), [`THEMES.md`](../implementation/THEMES.md), [`API_HTTP_CONTRACT.md`](../implementation/API_HTTP_CONTRACT.md), [`API_AND_MCP_GUIDE.md`](../implementation/API_AND_MCP_GUIDE.md), [`SCHEMA_VERSIONING.md`](../implementation/SCHEMA_VERSIONING.md) (`v85`–`v87`), [`GLOSSARY.md`](../implementation/GLOSSARY.md).
- **Date**: 2026-12-13
- **Owner request** (2026-12-13, in order):
  1. "'혼합' 개념은 어디서 만들어졌죠? 어디서부터가 어디까지가 혼합인데 혼합이라는 거죠?"
  2. "무언가 잘못됐어요. 혼합의 판정을 지식 문서로 하는 동작은 제작 의도를 벗어납니다."
  3. "설계 문서의 '혼합'이 지식 베이스 단위 규칙인 점이 문제입니다."
  4. "'혼합'은 문서도 지식 베이스도 아닌 다른 단위(예: 엔티티나 명제)의 개념입니다. 설계부터 다시 써서 구현하세요. 지식베이스의 세계관 유형으로서의 혼합은 완전히 없애야 합니다. 이미 구현된 프로덕션 서버에서도 판정을 비워 초기화해야하고 버그가 없어야 합니다."
  5. "개인 지식베이스에는 현실만 넣게하고 허구 지식베이스에 개별 기여하게 하는 방법은 기능을 익히는 등의 학습 기간이 필요합니다. 그러므로 개인 지식베이스에 현실과 허구를 함께 넣을 수 있도록 하되 적재 과정에서 자동 판정합니다. 개인 지식베이스에 현실만 넣는 것이 아니게 되므로 허구 지식이 있을 때의 평판 판정은 폐기합니다."
  6. "https://github.com/bjacobso/open-ontology 등의 전문 자료 참조하고 지식 분류에서 빠진 것이 무엇인지 찾아서 설계/구현해보세요."
- **Basis**: local code at commit `f2478be5` (schema v84, contract 1.39, `extract-v14`, `agent-extract-v3`, agent client bundle 0.0.22, `tbox-v1`, graph bundle format 6). Production data was not available to the agent.
- **Replaces**: in [`WORLDVIEW_ISOLATION_AND_CONTAMINATION_CONTROL_DESIGN.md`](WORLDVIEW_ISOLATION_AND_CONTAMINATION_CONTROL_DESIGN.md): Section 2.1 rule 3 (Mixed-KB Governance Rule), Section 2.2 (`documents.worldview_hint`), invariant W1 (monotonic promotion of a personal knowledge base), and the parts of Sections 3, 4, and 6 that read a worldview of a personal knowledge base or of a document. In [`SHARED_KNOWLEDGE_BASES_AND_THEMES_DESIGN.md`](SHARED_KNOWLEDGE_BASES_AND_THEMES_DESIGN.md): the parts of `CT18` that treat a personal knowledge base as `real` and that make fiction in a personal knowledge base costly (the reputation and the campaign), and the Phase 1 amendments of `CT12`, `CT14`, `CT18`, and Section 8.1 that read the worldview of a document or of a personal knowledge base.
- **Related**: [`DECLARATIVE_TBOX_AND_RULE_INFERENCE_DESIGN.md`](DECLARATIVE_TBOX_AND_RULE_INFERENCE_DESIGN.md), [`EXTRACTION_PATH_PARITY_DESIGN.md`](EXTRACTION_PATH_PARITY_DESIGN.md), [`CROSS_LAYER_WORLDVIEW_BRIDGE_AND_25D_VISUALIZATION_DESIGN.md`](CROSS_LAYER_WORLDVIEW_BRIDGE_AND_25D_VISUALIZATION_DESIGN.md), [`KNOWLEDGE_FEDERATION_DESIGN.md`](KNOWLEDGE_FEDERATION_DESIGN.md), [`WORLDVIEW_INTEGRITY_AND_CURATION_UX_DESIGN.md`](WORLDVIEW_INTEGRITY_AND_CURATION_UX_DESIGN.md).

Terms in this document:

- **Unit** (the word 단위 of `OD1`): an entity or a proposition. A proposition is an observation (a statement about one entity) or a relation (a statement that connects two entities). It is not the 지식 단위 of [`GLOSSARY.md`](../implementation/GLOSSARY.md), which is a document. Korean text says 엔티티·명제 (or 엔티티·명제 단위), not 지식 단위.
- **Worldview of a unit**: `real` or `fictional`. For an entity it tells where the thing exists. For a proposition it tells where the statement is true.
- **Not judged**: a unit that has no worldview. This is a state, not a third worldview.
- **Mixed** (혼합): a derived description of one entity: the entity exists in the real world and has a minimum of one `fictional` proposition. The server does not store it, and no model judges it.
- **Knowledge type**: the declared worldview of a shared knowledge base (`real` or `fictional`). A curator sets it. A personal knowledge base has no knowledge type.
- **Judgement**: the step in which a model gives a worldview to each unit of one document.

---

## 1. Problem

The value `mixed` came in with `documents.worldview_hint` (2026-12-01). Its only definition was one sentence of the extraction prompt. The design gave it to a document, and a rule of the same design (Mixed-KB Governance Rule) made a personal knowledge base `fictional` as a whole when one of its documents was `fictional` or `mixed`.

Three faults follow from that model:

1. **The unit is wrong.** A document about a novel says that the author wrote it in 1990 (true in the real world) and that the hero lives in London (true only in the novel). The document is not `real`, not `fictional`, and `mixed` tells nothing about which statement is which. The same is true for a knowledge base.
2. **One document changes all others.** One fictional document made the personal knowledge base `fictional`, thus the server refused the contribution of each real document of that knowledge base to a `real` shared knowledge base. The per-document hint of `extract-v12` (commit `9abe7f81`) was a repair of this effect, not of its cause.
3. **The user must learn the separation first.** `CT18` asked the user to keep fiction out of the personal knowledge base and to contribute fiction document by document. The reputation and the campaign messages made a failure of this costly.

## 2. Owner decisions (2026-12-13)

| ID | Decision | Source |
|---|---|---|
| `OD1` | '혼합' is a concept of a unit that is not a document and not a knowledge base (for example an entity or a proposition). | request 4 |
| `OD2` | `mixed` as a worldview type of a knowledge base goes away fully. | request 4 |
| `OD3` | A server that is in production also gets its judgements emptied (reset), and the result has no bugs. | request 4 |
| `OD4` | A personal knowledge base takes real and fictional knowledge together. The server judges automatically during ingestion. | request 5 |
| `OD5` | The reputation judgement for fictional knowledge in a personal knowledge base is retired. | request 5 |
| `OD6` | Find what the knowledge classification does not have, with expert sources (for example open-ontology), and design and implement it. | request 6 |

The owner gave the design and the implementation to the agent without more questions. Each choice below that is not in this table is an agent decision.

## 3. Expert sources and the missing classification

| Source | What it has | What Claire did not have |
|---|---|---|
| open-ontology (MIT) | Four declarations (entities, relations, actions, queries); the actor of each fact. No context, no validity time, no confidence. | Nothing new: Claire has provenance (`proposition_evidence`), validity time, and confidence. The source shows that the fact (not the document) is the unit of record. |
| Wikidata | A fictional entity is a separate item (P1080 "from narrative universe", P1441 "present in work", P1074 "fictional or mythical analog of", P144 "based on"); a statement has qualifiers and a rank (P5102 "nature of statement", P1480 "sourcing circumstances"). | **Existence of an entity** (real or fictional) and the **context of a statement**. Claire had them only for a document and a knowledge base. |
| RDF 1.1 named graphs, Cyc microtheories | The same triple can be true in one context and not in a different context; the context belongs to the statement. | The same: a context per statement. |
| schema.org | `Place`, `CreativeWork`, `Product`, `Event`, `Organization`, `Person` (the definition of `Person` includes fictional persons). | Classes `Place` and `CreativeWork`, and a class for physical things. Claire stored places, foods, and empires as `Concept`. |
| CIDOC CRM 7.1.3 (ISO 21127) | E53 Place, E22 Human-Made Object, E28 Conceptual Object, E39 Actor, E5 Event. | The same classes; the separation of a physical thing from a concept. |
| PROV-O | Entity, Activity, Agent; `wasDerivedFrom`. | Nothing new for this design. |

Result: the classification missed two facets and three classes.

- **Facet 1, existence of an entity**: where the thing exists (`real` | `fictional`). Section 4.
- **Facet 2, context of a proposition**: where the statement is true (`real` | `fictional`). Section 4.
- **Classes**: `Place`, `CreativeWork`, `PhysicalObject`, with the relations `located_in`, `member_of`, `appears_in`, and a wider `derived_from`. Section 17.

Gaps that this design does not fill are in [`../ideas/KNOWLEDGE_CLASSIFICATION_IDEAS.md`](../ideas/KNOWLEDGE_CLASSIFICATION_IDEAS.md): the epistemic status of a statement (fact, claim, hypothesis), the name of the narrative universe of a fictional statement, statement ranks, and the manual correction of the worldview of one unit.

## 4. Model

### 4.1 Rules

- **U1 (units).** Only an entity and a proposition have a worldview. A document has none. A personal knowledge base has none. A shared knowledge base keeps its knowledge type, which is a declaration of its curator.
- **U2 (values).** The worldview of a unit is `real`, `fictional`, or not judged (SQL `NULL`). The value `mixed` does not exist in the store, in the extraction content, in an API, or on the wire.
- **U3 (entity).** `fictional`: the thing exists only in a fiction (a character, an invented place, an invented organization, object, technology, or event). `real`: the thing exists or existed in the real world. A real person, place, or organization that a fiction uses is `real`. A creative work (a novel, a film, a game) is `real`, because the work exists in the real world.
- **U4 (proposition).** `real`: the statement is true in the real world. `fictional`: the statement is true only in a fiction. The worldview of a proposition does not follow from the worldview of its entities: "actor A voices character C" is `real` and has a `fictional` entity; "the hero lives in London" is `fictional` and has a `real` entity.
- **U5 (mixed is derived).** An entity is mixed when its worldview is `real` and a minimum of one of its active propositions is `fictional`. A `fictional` entity with `real` propositions is `fictional`, not mixed. The server computes this for a view; it does not store it.
- **U6 (the judgement belongs to the document).** One document gives one judgement of each unit that it states. The stored extraction of the document is the record of that judgement. `proposition_evidence.worldview` holds the same value for each stored proposition.
- **U7 (summary of a proposition).** `propositions.worldview` is a summary of the evidence rows of the proposition: `real` when a minimum of one evidence row is `real` (the statement is true in the real world by one source); else `fictional` when a minimum of one evidence row is `fictional`; else not judged. The server computes the summary again when an evidence row is added, changed, or removed. A proposition with `origin = 'rule_inferred'` has no evidence; Section 8 gives its rule.
- **U8 (entity worldview is stable).** The first judgement sets the worldview of an entity. A later judgement never changes a `real` or `fictional` entity. A not-judged entity takes the first value that a judgement gives.
- **U9 (effective worldview in a shared knowledge base).** A unit in a shared knowledge base that is not judged has the knowledge type of that knowledge base as its effective worldview. A unit in a personal knowledge base that is not judged stays not judged in each rule and each view.
- **U10 (no default).** No code reads "not judged" as `real` or as `fictional`, apart from U9. A rule that needs a worldview and gets a not-judged unit refuses the operation with a reason and a remedy.

### 4.2 Replaced rules

| Old rule | New rule |
|---|---|
| A personal knowledge base is `real` until it has one fictional or mixed document, then `fictional` for all time (W1). | A personal knowledge base has no worldview (`effective_knowledge_type` is `NULL`). |
| `documents.worldview_hint` (`real`, `fictional`, `mixed`). | The column does not exist. Each unit of the document has a worldview. |
| The firewall reads the worldview of the source knowledge base and of the document. | The firewall is a projection of the units of the document (Section 9). |
| `same_as` or `based_on` by the worldview of the knowledge base (W3). | By the worldview of the entity (Section 7). |
| The reputation level reads the fiction share. | The reputation level reads only the approval rate (Section 11). |

## 5. Extraction content (API path and agent path)

The two paths share `ExtractionContent`. The change applies to the two paths and keeps `tests/test_extraction_path_parity.py` passing.

```json
{
  "summary": "...",
  "key_claims": ["..."],
  "entities": [
    {"name": "...", "type": "...", "worldview": "real", "aliases": ["..."], "observations": ["..."], "fictional_observations": ["..."]}
  ],
  "relations": [
    {"source": "...", "target": "...", "type": "...", "worldview": "fictional"}
  ]
}
```

- `worldview_hint` goes away from the content, from the JSON schema, and from each prompt.
- `entities[].worldview` (required in a new extraction): U3.
- `entities[].observations`: statements about the entity that are true in the real world. `entities[].fictional_observations`: statements that are true only in a fiction. Two lists make the judgement a part of the writing of each statement; the model does not write a flag for each string.
- `relations[].worldview` (required in a new extraction): U4.
- The other optional fields (`proposed_type`, `bridge_targets`) do not change.
- A stored extraction that was written before this design has none of the new keys. A reader gives `None` (not judged) for each. A new submission without a required key is refused (the JSON schema on the API path, the content validation on the agent path), with no default.
- One extraction prompt serves the personal knowledge base: it tells the model to extract real and in-universe knowledge together and to separate them with the fields above. The `fictional` variant of the extraction prompt goes away, because no extraction runs in a shared knowledge base.
- The judgement prompts (gate, same entity, relationship) keep a worldview parameter. Its value comes from the units: `fictional` when the entity of the request (or one entity of the pair) is `fictional`, else `real`.
- Versions: `PROMPT_VERSION = "extract-v15"`, agent payload `agent-extract-v4`, agent client bundle `0.0.23`.

## 6. Store (schema v85)

- `entities.worldview TEXT CHECK (worldview IN ('real','fictional'))`, `NULL` = not judged.
- `proposition_evidence.worldview` (the same check): the judgement of the document of that evidence row (U6).
- `propositions.worldview` (the same check): the summary (U7). One function of the store computes it; `add_proposition_evidence`, the evidence cleanup of a removed or regenerated document, and the judgement of Section 14 call it.
- `relations.worldview` (the same check): the summary of the active propositions of the same triple, with the precedence of U7 (`real`, then `fictional`, then not judged). The function that syncs a relation from its propositions computes it.
- `documents.worldview_hint` is dropped.
- `knowledge_bases.effective_knowledge_type` is `NULL` for each personal knowledge base. For a shared knowledge base it stays equal to `knowledge_type`.
- The observations of an entity stay in `entities.observations` (the text list of the two kinds together); the worldview of each observation is in its proposition.
- `kb_document_matches` stays; it serves only the routing of a document to themes.

The module `collaboration/worldview.py` gives the one API for a worldview: the knowledge type of a knowledge base (`Worldview | None`; `None` for a personal knowledge base, thus each caller must handle it), the effective worldview of a unit (U9), and the projection of Section 9. The functions for a document worldview, the promotion of a personal knowledge base, and the manual override go away.

## 7. Identity

- **I1.** Two entities with different worldviews (`real` and `fictional`) are never the same entity. This is a hard invariant of the resolver, before a model is asked. A not-judged entity can merge with a judged entity, and the result has the judged worldview (U8).
- **I2.** An entity whose effective worldview is `fictional` never has `same_as` (a pointer to a real-world authority). It can have `based_on`. In a `fictional` shared knowledge base, no entity has `same_as`, as before.
- **I3.** A fictional version of a real thing (a real emperor as a character of a novel, when the document describes the character as a different being) is a separate `fictional` entity. The relation `derived_from` connects it to the `real` entity (Section 17). When a fiction only uses a real thing, the entity is `real` and the in-universe statements are `fictional` propositions; this is the mixed case of U5.

## 8. Inference

- A symmetric proposition takes the worldview of the proposition that it mirrors.
- A transitive proposition is `fictional` when a minimum of one premise is `fictional`; not judged when no premise is `fictional` and a minimum of one is not judged; `real` when all premises are `real`.
- A contradiction is possible only between propositions with the same effective worldview. A `fictional` statement that contradicts a `real` statement is not a contradiction. A not-judged proposition in a personal knowledge base is compared only with not-judged propositions.

## 9. Firewall as projection

The firewall controls the units that enter a shared knowledge base. It reads the stored extraction of the document (U6).

| Source | Target | Rule |
|---|---|---|
| personal | shared `real` | Projection: keep each `real` proposition and each entity that is `real` or that a kept proposition needs. Drop each `fictional` proposition and each `fictional` entity that no kept proposition needs. Refuse with `worldview_unjudged` when a unit is not judged. Refuse with `worldview_no_real_statement` when no `real` proposition stays. |
| personal | shared `fictional` | All units pass, also not-judged units. |
| shared `real` | shared `fictional` | Allowed, as before. |
| shared `fictional` | shared `real` | Refused with `worldview_firewall`, as before. |
| shared | personal | All units pass. Each not-judged unit takes the knowledge type of the source (the declaration goes with the unit, because the personal knowledge base has none). |

- The copy in the target stores the projected extraction, thus a later transfer from the shared knowledge base reads only what passed.
- A `fictional` entity can be in a `real` shared knowledge base when a `real` proposition needs it ("actor A voices character C"). It keeps its worldview `fictional` there, and I2 applies to it.
- The response of a transfer tells how many propositions the projection dropped. A view shows this before the user confirms.
- The remedy of `worldview_unjudged` is the judgement of Section 14 or a regeneration of the document.
- The same projection applies before a contribution goes to a remote `real` knowledge base (Section 13) and in the import of a graph bundle.

## 10. Themes

A personal knowledge base can be a member of themes of the two knowledge types. The `real` judgement of themes reads the units of a personal knowledge base that are not `fictional`; the `fictional` judgement reads the units that are `fictional`. The matching of a document to a theme does the same with the units of the document. No rule removes a personal knowledge base from a theme because of its worldview.

## 11. Reputation and campaign (schema v86)

- The level of an account reads only the approval rate. `fiction_share`, `fiction_like_documents`, and the settings `reputation_fiction_share_limited` and `reputation_fiction_share_low` go away (`OD5`). `account_reputation` is a cache; the migration builds the table again without the two columns and removes the two settings.
- The campaign goes away: the notices `fiction_like_document` and `fiction_standing_message`, the standing note in the ingestion dialog, the Telegram button, and the `campaign.*` texts. The `notices` field of an ingestion result had no other producer and goes away with it.

## 12. Layers, bridges, retrieval

- The source worldview of a cross-layer bridge is the effective worldview of its source entity. A bridge from a not-judged entity of a personal knowledge base is refused with a reason. The rules of the bridge matrix that read a worldview of the source knowledge base read the effective worldview of the source entity instead.
- The question-answering context of a personal knowledge base marks each `fictional` statement as fiction. It has no line for the knowledge base as a whole. The context of a shared knowledge base stays as before.
- Research on one entity uses the effective worldview of that entity.

## 13. Federation

- Only shared public knowledge bases are knowledge base actors, thus the wire needs no worldview for a personal knowledge base.
- The wire has no key for the worldview of a unit; a new key needs a new JSON-LD context, which the owner hosts. This design adds none.
- Before a document goes to a remote `real` knowledge base, the sender applies the projection of Section 9 and sets `claire:knowledgeType` to `real`. For a remote `fictional` knowledge base the sender sends all units and sets `fictional`.
- A received document has no worldview on its units; U9 gives the effective worldview in the shared knowledge base that receives it. When a user takes a remote document into a personal knowledge base, each unit takes the `claire:knowledgeType` of the document.
- `sameAs` and `basedOn` on the wire follow I2 for each entity.

## 14. Judgement of documents that are not judged

After the reset (Section 15), each document that was ingested before this design has units that are not judged. New ingestion judges in the extraction itself (`OD4`).

- **Judgement call.** One provider call per document (`judge_worldview`): the input is the stored extraction (entities with their observations, relations) and the summary; the output is the worldview of each entity, the indexes of the fictional observations, and the worldview of each relation. No text of the extraction changes.
- **Result.** The server stores a new `extractions` row with the judged content (`prompt_version = "worldview-judge-v1"`) and writes the judgement to the graph: `entities.worldview` (U8), `proposition_evidence.worldview` of the rows of that document, and the summaries (U7).
- **Start.** The owner of the personal knowledge base starts it for one document or for all not-judged documents of the knowledge base (API, CLI, and a button where a transfer was refused with `worldview_unjudged`). The server does not start it for all documents by itself, because each call uses provider tokens.
- **Path.** The judgement runs only on the API path (the server calls its provider). An agent client judges a document by a regeneration, which writes a full `extract-v15` extraction. This is a permitted path difference.

## 15. Migration and production reset (`OD3`)

Migration v85 completes by itself, needs no operator step, and never stops the start of the server.

1. Add the four `worldview` columns (Section 6), all `NULL`.
2. Drop `documents.worldview_hint`. All document judgements are empty after this step.
3. Set `effective_knowledge_type` to `NULL` for each personal knowledge base. The promotion of each personal knowledge base to `fictional` is undone.
4. Remove the audit rows of the manual document override when a table holds only them; keep other data.

Migration v86 (Section 11) rebuilds `account_reputation` and removes the two settings.

After the migration: each unit is not judged; each shared knowledge base works as before by U9; each personal knowledge base shows its units without a worldview mark until a judgement (Section 14) or a regeneration.

## 16. API, MCP, CLI, and views

- Removed at once, with no alias: the `worldview_hint` field of a document and its `PATCH`, the worldview reason fields of a document, the `effective_knowledge_type` of a personal knowledge base (it is `null`), `claire doc --worldview`, the fiction fields of the reputation, the `notices` of an ingestion result, the stream "세계관 미분류", the worldview selector of a document, and the action "verify as real".
- Added: `worldview` on an entity, an observation, a relation, and a proposition; `mixed` (boolean, derived by U5) on an entity; the counts of statements by worldview for a document (`real`, `fictional`, `unjudged`, from the evidence rows); the dropped count in a transfer response; the judgement endpoints of Section 14.
- Views: an entity shows a mark 현실, 허구, or 혼합 (no mark when not judged); a `fictional` statement of an entity has a mark; a document shows its statement counts; the contribution dialog to a `real` shared knowledge base tells how many statements pass and how many stay out. Each new text has an `en` and a `ko` catalog key.

## 17. Classes and relations (`tbox-v2`)

| Addition | Definition |
|---|---|
| class `Place` (under `Thing`) | A location: a country, a city, a region, a building, a natural place, an invented place. |
| class `CreativeWork` (under `Work`) | A work of art or entertainment: a novel, a film, a series, a game, a piece of music, an artwork. |
| class `PhysicalObject` (under `Thing`) | A material thing: a device, a vehicle, a weapon, a food, a substance, a natural object. |
| relation `located_in` | The source (a place, an organization, an event, a physical object, a person) is in the target place. |
| relation `member_of` | The source (a person or an organization) is a member of the target organization. |
| relation `appears_in` | The source appears in the target work. |
| `derived_from` (wider domain) | Also a person, an organization, a place, and a physical object can be derived from a target (I3). |

A fictional character is a `Person` with the worldview `fictional`; no class "character" is necessary. The additions do not change stored entities.

Details of the implementation (agent decisions `AD13` to `AD15`):

- `derived_from` has the same seven classes in its domain and its range (`Work`, `Concept`, `Event`, `Person`, `Org`, `Place`, `PhysicalObject`), thus a fictional person can be derived from a real person. It stays transitive and acyclic.
- `PhysicalObject` is also in the domain of `authored_by` and `implements`, and in the domain and range of `uses`, `integrates_with`, `alternative_to`, `competes_with`, and `improves`. `Place` and `PhysicalObject` are in the domain and range of `part_of`. Without this, a device that was a `Tool` in `tbox-v1` loses these relations as a `PhysicalObject`, and a stored `Concept` that a merge refines to a new class gets contradictions. No `tbox-v1` domain or range became narrower.
- `Place` is disjoint with `Person` and `SoftwareArtifact`. `CreativeWork` has only the disjointness of `Work`. `PhysicalObject` has no disjoint class. No new class is disjoint with `Concept`, thus a stored `Concept` can merge and get the new class.
- The three new relations have no flag (not transitive, not acyclic, not symmetric). A server of `tbox-v1` can hold provisional rows with these names, and a flag would tag or infer on them. `located_in` (acyclic, transitive) and `member_of` (acyclic) are candidates after a measurement of stored rows.
- A change of `TBOX_VERSION` starts nothing: two places report it, and no code compares it.

## 18. Tests

- Unit tests: the interfaces between modules (the extraction content on the two paths, the store functions for the summaries, the projection, the migration), and the provider call of the judgement.
- The parity test of the two extraction paths passes with the new content.
- End-to-end: one new specification shows an ingestion with real and fictional knowledge in one personal knowledge base, the marks of the units, and a contribution to a `real` shared knowledge base that leaves the fictional statements out.

## 19. Work units

| Unit | Scope |
|---|---|
| `UW0` | This design; status lines of the replaced designs. |
| `UW1` | Core: migration v85, `collaboration/worldview.py`, extraction content and prompts (`extract-v15`, `agent-extract-v4`, bundle 0.0.23), store, resolver (I1, I2), inference (Section 8), parity test. |
| `UW2` | Transfers: the projection in each copy, offer, curation, remote, and graph bundle path (bundle format 7; the code was at format 6 already); identity on the wire. |
| `UW3` | Themes; reputation and campaign retirement (migration v86). |
| `UW4` | Layers, bridges, retrieval, research. |
| `UW5` | Judgement of not-judged documents (Section 14). |
| `UW6` | `tbox-v2`. |
| `UW7` | API, MCP, CLI, OpenAPI. The sidecar contract (`CONTRACT_VERSION`) does not change, because the wire does not change (Section 13). |
| `UW8` | Views, catalog keys, end-to-end specifications. |
| `UW9` | Implementation documents, full test run, review. |

## 20. Agent decisions

The owner decisions are `OD1` to `OD6`. The agent made each of these choices, and the owner can change each one:

| ID | Choice | Alternative that was not taken |
|---|---|---|
| `AD1` | Two values (`real`, `fictional`) on the entity and on the proposition; mixed is derived for an entity (U5). | A stored value `mixed` on an entity. |
| `AD2` | Two observation lists in the extraction content. | One list of objects with a flag per statement. |
| `AD3` | The summary of a proposition takes `real` first (U7). | `fictional` first (fail closed). The transfer reads the judgement of the document, not the summary, thus the summary cannot let a fictional statement into a `real` knowledge base. |
| `AD4` | The worldview of an entity is stable after the first judgement, and entities with different worldviews never merge (U8, I1). | A worldview that each new document can change. |
| `AD5` | A not-judged unit in a shared knowledge base takes the knowledge type (U9); no model judges units of a shared knowledge base. | A judgement run on each shared knowledge base. |
| `AD6` | The projection lets a `fictional` entity into a `real` shared knowledge base when a `real` proposition needs it. | Drop each proposition that touches a `fictional` entity. |
| `AD7` | A transfer to a `real` shared knowledge base refuses a document with not-judged units. | Send only the judged `real` units. |
| `AD8` | The judgement of old documents starts on a user action, not automatically for all documents (provider tokens). | An automatic run after the upgrade. |
| `AD9` | No manual correction of the worldview of one unit in this design; the remedy is a regeneration. | A manual override per unit (recorded as an idea). |
| `AD10` | The campaign and the `notices` field go away with the fiction reputation. | Keep the campaign texts without the reputation. |
| `AD11` | The classes and relations of Section 17. | No change of the TBox. |
| `AD12` | No new key on the federation wire. | A new JSON-LD context term for the worldview of a unit (needs hosting by the owner). |
| `AD13` | The wider `derived_from` range and the wider `tbox-v1` relations of Section 17. | Only the additions of the first table of Section 17. |
| `AD14` | The disjointness of the new classes of Section 17. | Disjointness of each new class with `Concept`. |
| `AD15` | No inference flag on the new relations. | `located_in` transitive and acyclic at once. |
