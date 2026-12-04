# Document Merge and Split (문서 병합·분리)

- **Status**: Proposal. Not implemented. Waits for the owner answer to Q1 (Section 15). The other choices are agent decisions (Section 14); the owner can correct each of them.
- **Date**: 2026-12-05
- **Owner request**: "문서 간에 중복 적재 또는 분리되어 있어 병합이 필요해보이는 여러 문서를 판단하여 서버 관리자와 중재자에게 알리고 병합할 수 있는 기능. 인간이 병합 대상을 선택할 수 없지만, LLM이 적극 병합 대상을 제안한다. 잘못 병합했을 경우 시간의 흐름과 무관하게 역산하여 반드시 다시 분리할 수 있어야 한다. 온톨로지 관리론 등을 참고하고 설계 제안바랍니다."
- **Basis**: commit `0bebaf3f`, `SCHEMA_VERSION = 69`.
- **Replaces**: the near-duplicate merge (근사 중복 병합: `dedup-scan`, `dedup-merge`, `/dedup/*`) and the item "soft merge of documents" of [`REVERSIBLE_MERGE_IDEAS.md`](../ideas/REVERSIBLE_MERGE_IDEAS.md).
- **Related**: [`DECISION_STREAM_AND_HEATMAP_MATRIX_DESIGN.md`](DECISION_STREAM_AND_HEATMAP_MATRIX_DESIGN.md) (asymmetric risk), [`ALIAS_CORRECTION_DESIGN.md`](ALIAS_CORRECTION_DESIGN.md) (cases, sweep, verdicts, exclusions, D3, D6, D7), [`SHARED_KNOWLEDGE_BASES_AND_THEMES_DESIGN.md`](SHARED_KNOWLEDGE_BASES_AND_THEMES_DESIGN.md) Section 6 (capabilities), [`PERMALINK_UNIFICATION_DESIGN.md`](PERMALINK_UNIFICATION_DESIGN.md) Section 7, [`EXPANSION.md`](../implementation/EXPANSION.md) Section 3 (same-subject source merge, off), [`NOTIFICATIONS.md`](../implementation/NOTIFICATIONS.md) Section 4, [`PRINCIPLES.md`](../PRINCIPLES.md) A1, A2, C1, C2.

---

## 1. Problem

Some documents of one knowledge base are one unit, but the knowledge base keeps them as two or more documents:

1. **Duplicate ingest.** The same text came in two times: two URLs (mirror, AMP, tracking variant), HTML and PDF of one paper, a re-ingest under a new URL.
2. **Split document.** One work came in as parts: series parts, paginated pages, a thread of posts, chapters as separate files, a cut transcript.

The request has three requirements:

- **R1.** Only the LLM selects the merge targets. A person cannot select them. The LLM proposes actively.
- **R2.** The server administrator and the moderators get a notification and can merge.
- **R3.** A wrong merge can always be split again, also after a long time and after many later changes ("시간의 흐름과 무관하게 역산하여 반드시 다시 분리").

## 2. Current state [code]

The near-duplicate merge does not satisfy R1 and R3:

| Fact | Place | Conflict |
| :--- | :--- | :--- |
| A person selects the cluster and the keeper. | `console_graph.js` (`/admin/graph`), `app.js` (workspace), `POST /dedup/merge` body `{keeper, losers}`, `IngestService.merge_one_cluster` | R1 |
| The merge deletes the loser rows. | `store/db.py::merge_documents` | R3 |
| The merge deletes the raw text artifacts of the losers. | `IngestService.merge_one_cluster`, `IngestService.dedup_merge` (`remove_artifact`) | R3, A1 |
| The merge replaces loser IDs in `entities.sources` and `relations.sources` and removes duplicates. The record of which document gave which source is lost. | `store/db.py::_repoint_sources_json` | R3 |
| The merge deletes duplicate proposition evidence rows. | `store/db.py::merge_documents` | R3 |
| The merge sends `Delete` for the federation objects of the losers. | `federation_store.retract_objects` | R3 (Section 9) |
| The loser permalinks become aliases with a 308 redirect. Alias chains are rewritten. | `store/permalinks.py::merge_documents` | R3 (Section 8.3) |
| The only undo is a database checkpoint (`VACUUM INTO`) before a web merge. A restore loses all later changes of the server. The CLI `dedup-merge --apply` makes no checkpoint. | `IngestService.merge_one_cluster`, `cli.py::cmd_dedup_merge` | R3 |

Other facts:

- The same-subject source merge is off. Only the shadow records stay (owner, 2026-11-18). The merge function was removed (owner, 2026-11-21).
- The entity rollback of the decision stream is off because it is not tested. A rollback payload stores what a merge added. It cannot undo a merge when later documents changed the same entity.
- `kb_people_managers` (`src/claire/notifications/__init__.py`) gives the active moderators of a shared knowledge base and the server administrator. This is the recipient set of R2.

## 3. References from ontology management

| Source | Lesson | Use in this design |
| :--- | :--- | :--- |
| Ontology evolution process (Stojanovic, Maedche, Motik 2002; Stojanovic 2004) | A change goes through capture, representation, semantics of change, propagation, implementation, and validation. The tool shows all implications before the user approves, and the user can undo after. | A merge is an explicit, recorded change object (Section 4). The proposal shows its effects before the verdict (Section 11.2). Split is the validation undo. |
| PROMPT (Noy and Musen 2000, 2003) | Semi-automatic merging: the tool makes suggestions, the person accepts, and the tool checks for conflicts after each operation. In the first evaluation, experts followed 90% of the suggestions. | The LLM proposes, the person gives a verdict (R1, R2). Invariants check each proposal (Section 6.2). |
| `owl:sameAs` problems (Halpin et al. 2010, "When owl:sameAs isn't the same") | An identity assertion is strong. People often use it where a weaker relation is correct. | Only two relations merge: same content and parts of one whole. Version, translation, and related subject never merge (Section 5). |
| Wikidata merge, `different from` (P1889) | A merge makes a redirect. `different from` records that two items are different, and the merge tool checks it. In practice, an unmerge is difficult because later edits go into the merged item. | Merge exclusion (병합 제외, Section 7.3). No data moves into a representative, thus no later edit mixes (Section 4). |
| OBO Foundry principle 19 (term stability) | Never delete an identifier. Mark it obsolete with `replaced_by` (exact replacement) or `consider` (inexact, a person selects). | A member ID and its permalink never die. A duplicate copy points to its representative (`replaced_by` meaning). A split compiled document lists its parts (`consider` meaning) (Section 8). |
| MusicBrainz merge edits | A merge cannot be undone. Thus destructive edits always go to voting. | A destructive merge needs a heavy process. A non-destructive merge permits one verdict (Section 10). |
| IFLA LRM (FRBR) | Work, expression, manifestation, item. Two manifestations can embody one expression. A whole and its parts have a whole/part relation (for example a serial and its issues, LRM-R26). A translation or a revision is a different expression. | Two merge kinds: duplicate (one expression, more manifestations) and compilation (whole/part) (Section 5). |
| Record linkage (Fellegi and Sunter 1969) | Three regions: match, non-match, and clerical review. Blocking limits the pairs to compare. | Deterministic candidates with blocking (Section 6.1). In version 1, each proposal goes to a person (no automatic region). |
| Bitemporal data (Snodgrass) | Do not update facts in place. Close a validity interval and keep the old row. | Merge rows are closed, never changed or deleted (Section 4, M2). The state at each past time is a query. |
| ActivityPub `Delete` and `Tombstone` | A `Tombstone` keeps the ID of the deleted object. Receivers such as Mastodon treat a deletion as final (SocialHub discussion of FEP-4f05). No standard activity merges objects. | A merge and a split send no `Delete` (Section 9, M5). |

## 4. Core idea: a merge is an assertion, not a move of data

The current merge moves data into the keeper and deletes the rest. An undo must then compute the inverse of each move. The inverse fails when later changes touched the same data (Section 2, Wikidata lesson). This design never moves data. A merge is a recorded assertion. The system computes each visible effect from the open assertions.

Invariants:

- **M1. A merge changes no stored data of a member document.** This includes the row, the raw text, the Layer 2 artifact, the snapshots, the extractions, the renditions, the sources of entities and relations, the proposition evidence, the permalink rows, the federation objects, and the contributions.
- **M2. The merge state is the rows of `document_merges` and `document_merge_members`.** The system never changes a merge row, except to close it (`split_at`). It never deletes a merge row, except when it deletes the knowledge base.
- **M3. Each effect of a merge is a function of the open merge rows.** Listing, search, counts, banners, and the compiled text are computed. A cache (for example `document_merge_state`) is permitted only when a rebuild function makes it from M2, and a test compares the cache with the rebuild.
- **M4. Each artifact that a person or a job makes while a merge is open has one owner: a member document or the merge.** Only the compiled document of a compilation merge belongs to the merge (Section 5.2). A split retires the artifacts of the merge. It does not delete them.
- **M5. A merge and a split send no `Delete` and no `Update` to other servers.**
- **M6. A purge is stronger than a merge.** A purge of a member removes it under the data lifecycle rules. The split guarantee covers the effects of a merge. It does not bring back purged data.

**Result (R3).** A split closes the merge row, rebuilds the caches, and retires the artifacts of the merge. M1 says that the members did not change. Thus, after a split, each member is the same as if the merge never occurred, plus the changes that the member got itself while the merge was open. This is true at each time, after each number of later changes. The "역산" of the request is a recomputation from unchanged facts, not an inverse of moves.

## 5. Two merge kinds

The LLM classifies the relation of the candidate documents. Only two classes make a merge proposal:

| Relation (LLM output) | Meaning (LRM) | Result |
| :--- | :--- | :--- |
| `duplicate` | One expression in two or more manifestations | Duplicate merge (복본 병합) |
| `compilation` | Ordered parts of one whole | Compilation merge (합본 병합) |
| `version` | A different revision of the same work | No merge. The judgement is recorded. |
| `translation` | A different language expression | No merge. The judgement is recorded. |
| `related` | Same subject, different works | No merge. The judgement is recorded. |
| `different` | No relation | No merge. The judgement is recorded. |

The recorded non-merge judgements have no UI in this design. A later design can use them for links between documents.

### 5.1 Duplicate merge (복본 병합)

1. **Representative (대표 문서).** A deterministic rule selects it at apply time: a document that is not partial first, then the longest raw text, then the earliest `fetched_at`. This is the keeper rule of the current near-duplicate merge. The LLM does not select it (A2). The merge row stores the representative. It changes only by a recorded event (Section 7.4).
2. **Copies (복본).** The other members. They stay readable.
3. **Graph.** No change (M1). The sources of entities and relations keep each member. A count of source documents counts one merge one time.
4. **Actions while the merge is open.** Regenerate, publish, contribute, pin, and similar actions on the merged unit go to the representative. The representative is a member, thus these artifacts belong to a member (M4) and stay with it after a split.

### 5.2 Compilation merge (합본 병합)

1. **Compiled document (합본).** The apply step makes a new document row in the same knowledge base: `source_type` `compilation`, no URL, the title that the LLM proposed, and the parts in the order that the LLM proposed.
2. **Compiled text.** The raw text of the compiled document is a cache: the raw texts of the parts in order, each after a separator line with the part number and the part title. A rebuild makes it again when a part gets a revision (M3). The raw texts of the parts stay the source (A1).
3. **Parts (부분 문서).** The members. They stay readable.
4. **Rendition.** The compiled document gets renditions like each document. They belong to the merge (M4).
5. **Extraction.** Owner question Q1 (Section 15).
6. **Actions while the merge is open.** Actions on the compiled document belong to the merge (M4). A split retires them with the compiled document (Section 7.5).

## 6. Proposal workflow

```mermaid
flowchart LR
  ING["Ingest or revision<br/>of a document"] --> CAND["Candidate check<br/>deterministic, no model"]
  CAND -->|signals| CQ[("document_merge_candidates")]
  SW["Merge sweep<br/>schedule or on demand"] --> CQ
  SW --> INV{"Invariants<br/>Section 6.2"}
  INV -->|fail| DROP["Candidate closed<br/>with reason"]
  INV -->|pass| LLM["LLM judgement<br/>Section 6.3"]
  LLM --> QV{"Quotes verified,<br/>relation duplicate or compilation,<br/>confidence over setting"}
  QV -->|no| REC["Judgement recorded,<br/>no proposal"]
  QV -->|yes| PROP[("Merge proposal")]
  PROP --> NOTE["Notification<br/>Section 10.3"]
  NOTE --> VER{"Verdict of a person"}
  VER -->|apply| MERGE[("Open merge")]
  VER -->|reject| EXC[("Merge exclusion")]
  VER -->|unsure| PROP
  MERGE -->|split by a person,<br/>or split proposal applied| SPLIT["Merge closed"]
  SPLIT --> EXC
  MERGE -->|member revision| CAND
```

### 6.1 Candidates (병합 후보), deterministic

The ingest and each revision check the new or changed document. The check makes no model call (precedent: alias correction D6). Blocking keys find the comparison set in the same knowledge base only.

Duplicate signals:

- the same `content_hash`;
- the same canonical URL under the current rules of `canonicalize_url`;
- MinHash similarity at or above the candidate threshold (setting; initial value 0.80 [unverified]), with LSH bands as the blocking key;
- the same normalized title and the same author, with a published date in a small window;
- the same DOI or arXiv identifier in the text or the metadata.

Compilation signals:

- a sequence in the URL (`page=N`, `/N/`, `-part-N`, `p=N`);
- a sequence marker in the title (`(1)`, `1/3`, `Part 2`, `上`/`下`, `제2부`, `#2`, `①`), with the same title stem and the same author;
- a partial document and a document that continues its last text window;
- consecutive posts of one author from one channel in a short time;
- file names with a sequence from one upload batch (`raw_inbox`).

The thresholds and windows are server settings in `/admin/graph` (precedent: CT25, D4). Labels calibrate them (Section 13).

### 6.2 Invariants (hard rules, no model)

A candidate set is closed with a reason, before any model call, when:

1. the documents are not all in one knowledge base;
2. a document is in an open merge (exception: the set is that merge plus new documents; Section 7.4);
3. a document is a compiled document (no nested merges in version 1);
4. a merge exclusion matches the set, and no member content hash changed since the exclusion (Section 7.3);
5. a document has `extraction_status` `pending` (the candidate waits).

### 6.3 LLM judgement

- **Engine.** The generative provider of the server, through the provider interface. The server key is used for all knowledge bases, also for the personal knowledge bases of members (precedent: alias correction D3 and D7; ingestion already sends the full text to a provider). When the provider is not available, the sweep fails with `ProviderUnavailableError`. It does not fall back (C2). Gemini Decisions cannot give an order, a title, or quotes, thus it is not the engine.
- **Input.** For each document: title, URL, source type, author, dates, lengths, summary, and text windows (start, end, and for duplicates the windows with the largest difference). For a candidate set that people rejected before: the rejected set and the note of the verdict.
- **Output.** A sealed JSON schema (`extra="forbid"`, C4): `relation`, `confidence`, `members` (a subset of the input set), `order` and `title` (compilation only), `rationale` (short text for people), and `evidence` (quotes for each member).
- **Checks after the answer (deterministic).** Each quote must be in the raw text of its member. `members` must be a subset of the input set. When a check fails, no proposal is made, and the judgement is recorded as invalid (C1).
- **Proposal.** Only when `relation` is `duplicate` or `compilation` and `confidence` is at or above the setting (initial value 0.80 [unverified]).

### 6.4 Merge sweep (병합 점검)

The sweep asks the LLM about the open candidates of one knowledge base or of all. It runs on a schedule and on demand in `/admin/graph`. It never runs inside an ingest. A setting limits the model calls for each run.

## 7. Merge lifecycle

### 7.1 Verdict (판정)

A verdict is `apply`, `reject`, or `unsure` (the same word and values as the alias correction and the entity pair review). The first `apply` or `reject` decides the proposal. `unsure` keeps the proposal open.

There is no control that adds, removes, or selects a member, or that selects the representative (R1). A person who thinks that only a part of the proposal is correct gives `reject` with a note. The next sweep can propose a strict subset, with the rejected set and the note as input. The LLM selects the subset.

### 7.2 Apply

One transaction:

1. Check the invariants again (the state can have changed after the proposal).
2. Write the merge row (kind, proposal, representative or compiled document, `applied_at`, `applied_by`) and the member rows (document, position, content hash at apply).
3. Compilation: make the compiled document (Section 5.2).
4. Rebuild `document_merge_state` for the members.
5. Write `kb_moderation_log` for a shared knowledge base.

After the commit: notifications (Section 10.3). The compiled document gets its renditions (and its extraction, Q1) through the normal jobs.

### 7.3 Merge exclusion (병합 제외)

A `reject` verdict and each split write an exclusion: the exact member set and the content hash of each member. The exclusion stops the same set until a member content hash changes. Then the exclusion does not apply (the check computes this; the row stays). A strict subset or a larger set is a new set.

### 7.4 Events that change an open merge

Member sets are fixed. A change closes the merge and opens a successor. The successor row has `supersedes` = the old merge.

| Event | Result |
| :--- | :--- |
| A new document is a candidate together with an open merge | Proposal for the larger set. `apply` closes the old merge (reason `superseded`) and opens the successor. |
| A copy is purged (duplicate merge) | With 2 or more members left: successor with the remaining members, automatically (a subset of an approved set; nobody selects). With fewer: the merge closes (reason `member_purged`). |
| The representative is purged | Successor. The rule of Section 5.1 selects the new representative. |
| A part is purged (compilation merge) | The merge closes (reason `member_purged`), and the compiled document is retired (Section 7.5). A whole without a part is wrong. |
| A member gets a revision | The candidate check of Section 6.1 runs again. When the signals fail, the sweep asks the LLM. A judgement that the set is not one unit makes a split proposal. The merge stays open until a verdict. |

### 7.5 Split (문서 분리)

A person with the capability can split each open merge at each time, with a reason. A split proposal of the sweep (Section 7.4) also splits after an `apply` verdict. Version 1 splits the full merge only.

One transaction:

1. Set `split_at`, `split_by`, `split_reason` on the merge row.
2. Rebuild `document_merge_state` for the members.
3. Compilation: retire the compiled document. It stays as a row, with its renditions as history. It leaves the listings and the search. Its permalink shows the list of the parts (Section 8.2). Q1 decides the graph step.
4. Write the merge exclusion (Section 7.3).
5. Write `kb_moderation_log` for a shared knowledge base.

After the commit: notifications. No federation activity (M5).

There is no "restore" control (C1: no convenience function that nobody asked for). When a split was wrong, the documents stay separate and correct. The LLM can propose the set again after a member content hash changes.

## 8. Read effects (computed, M3)

### 8.1 Lists, search, counts

- Lists (account home, knowledge base pages, public pages, feeds, API v1 lists, MCP tools) show the representative and the compiled document. They do not show copies and parts. The shown unit has a badge with the number of members.
- Search: a hit on a copy counts as a hit on its representative. A hit on a part counts as a hit on its compiled document. Each unit shows one time.
- Each count of documents counts the shown units (for example `public_directory_counters`, statistics, source counts of entities).

### 8.2 Document views

- Representative: a list of its copies with links.
- Compiled document: the table of the parts in order, with links.
- Copy or part: a banner with a link to the representative or to the compiled document.
- Retired compiled document (after a split): the list of the former parts (OBO `consider` meaning). It is never 404 or 410.

### 8.3 Permalinks

- No redirect for a merge. A copy and a part open their own page with the banner. Reason: a 308 is permanent, and browsers and crawlers keep it. A split cannot remove a redirect from a cache outside the server, thus a 308 breaks R3.
- The ActivityPub JSON of each object does not change. A redirect of an object ID can fail the ID check of a receiver.
- The alias rows that the old near-duplicate merge made stay as they are.

### 8.4 API fields

The document responses of the API and MCP get `merge`: `{id, kind, role, representative or compiled document}` or `null`. Agents read it. They cannot change it.

## 9. Federation

1. A merge and a split send no activity (M5). A published copy or part stays published with the same object.
2. The compiled document is not published automatically. To publish it is a separate act of a person (the existing publication).
3. A retired compiled document that was published stays published. Its object does not change. Its local page shows the list of the parts.
4. A later design can send `Update` with a merge notice. It needs a measurement on a remote server first (the "edited" mark, the stored URL), as in permalink phase A3.

## 10. Roles, routes, and notifications

### 10.1 Who decides

| Knowledge base | Who gives a verdict and splits | Who gets the notification |
| :--- | :--- | :--- |
| Shared | Capability `maintain` (collaborator, moderator, server administrator). This is the capability of `/dedup/*` now. | `kb_people_managers`: the moderators and the server administrator (R2) |
| Personal | The owner of the knowledge base | The owner |

The server administrator does not get proposals for the personal knowledge base of another account: that content is private (the rule of the shadow review in `EXPANSION.md` Section 3.1).

### 10.2 Person-only actions

A verdict and a split need a cookie session of a person. A bearer credential (API token, OAuth, agent client) gets 403 `person_verdict_required`. Thus agents and LLM clients can read proposals and merges, but they cannot decide (R1). Precedent: the shadow verdicts are WebUI only.

### 10.3 Notifications

| Kind | Class | Event | Entry address | Group |
| :--- | :--- | :--- | :--- | :--- |
| `document_merge_proposed` | request | The sweep made one or more proposals | `/moderation/kb/{n}?tab=merge&proposal={id}` (shared) or `/settings/kb?tab=personal&proposal={id}` (personal) | knowledge base |
| `document_merge_changed` | notice | Apply, split, or an automatic close (`member_purged`). The actor does not get it (`actor_account_id`). | The same tab, `merge={id}` | knowledge base |

### 10.4 HTTP

| Route | Capability | Notes |
| :--- | :--- | :--- |
| `GET /api/v1/kbs/{kb}/document-merges/proposals` | `maintain` | Filter `status` |
| `POST /api/v1/kbs/{kb}/document-merges/proposals/{id}/verdict` | `maintain`, person only | Body `{verdict, note}`. No member field. |
| `GET /api/v1/kbs/{kb}/document-merges` | `maintain` | Filter `state` (`open`, `split`) |
| `POST /api/v1/kbs/{kb}/document-merges/{id}/split` | `maintain`, person only | Body `{reason}` |
| `POST /api/v1/kbs/{kb}/document-merges/sweep` | `maintain` | Runs the sweep for this knowledge base |
| `GET`, `PUT /api/admin/graph/document-merge/settings` | admin | Thresholds, schedule, call limit |

No route accepts a list of documents to merge. Removed (Section 12): `POST /dedup/scan`, `POST /dedup/merge`. Old names are closed at once (CT23).

### 10.5 CLI (ASD-STE100 English)

`claire doc-merge candidates`, `claire doc-merge sweep`, `claire doc-merge proposals`, `claire doc-merge merges`. All read or run the sweep. No command gives a verdict or splits (Section 10.2). Removed: `claire dedup-scan`, `claire dedup-merge`.

## 11. Console

### 11.1 Places

- Shared knowledge base: `/moderation/kb/{n}`, new tab `merge` ("문서 병합").
- Personal knowledge base: `/settings/kb`, panel in the personal tab.
- Server administrator: `/admin/graph`. The card "문서 병합" replaces the near-duplicate merge card: settings, sweep run, label report, counts for each knowledge base (only counts for the personal knowledge bases of other accounts).

All pages follow `AGENTS.md` (Console UI). New text comes as `en` and `ko` catalog keys from the start.

### 11.2 Proposal card (implications before the verdict)

The card shows:

1. the kind, the members (title, URL, dates, length), and for a compilation the order and the proposed title;
2. the deterministic signals;
3. the LLM relation, confidence, rationale, and the verified quotes side by side;
4. the effects of `apply`: which documents leave the lists, which document is the representative or the new compiled document, and that no remote server gets an activity;
5. the controls `적용` (`.pref-btn-accent`), `거부` (`.pref-btn`, with an optional note), `보류` (`.pref-btn`).

No checkbox for members. No selection of the representative.

### 11.3 Merge card

Members, kind, applied by and when, the proposal, the successor chain, and `분리` (`.pref-btn-danger`, with a reason). A split needs no step-up: moderators must act fast, and a split loses no data (Section 6.8 rule 2 of the shared knowledge base design).

## 12. Retirement of the near-duplicate merge

Remove these, because they let a person select targets (R1) and destroy data (R3):

- `store/db.py::merge_documents`, `store/db.py::_repoint_sources_json`, `store/permalinks.py::merge_documents`;
- `IngestService.merge_one_cluster`, `IngestService.dedup_merge`; `IngestService.dedup_scan` becomes a part of the candidate check of Section 6.1 or goes away;
- `POST /dedup/scan`, `POST /dedup/merge` and their `ROUTE_POLICY` rows;
- `claire dedup-scan`, `claire dedup-merge`;
- the dedup part of `console_graph.js`, the dedup dialog of `app.js`, the `ws.dedup.*` catalog keys;
- the term "근사 중복 병합" in `GLOSSARY.md` and in the console text.

Documents that the old merge made stay as they are. Their deleted losers cannot come back (Section 16).

## 13. Quality measurement (A2)

- Unit tests check only deterministic parts: signals, invariants, quote checks, the state rebuild, and the person-only rule.
- Model quality is measured with labels: `apply` is a correct label for the proposal, `reject` is a wrong label, and a split of an applied merge is a wrong label. `/admin/graph` shows the precision for each kind.
- A golden set before the first production use. Positive classes: exact duplicate, mirror, AMP, HTML and PDF pair, series parts, paginated pages, thread. Negative classes: versions, translations, template pages (for example release notes of two versions), same subject.
- Automatic apply is not in version 1. A later design can add it with a required streak, as in alias correction D4, when the labels show the precision.

## 14. Agent decisions (owner can correct)

| # | Decision | Reason |
| :--- | :--- | :--- |
| A1 | Two kinds only: duplicate and compilation. Version, translation, and related never merge. | Section 3, `owl:sameAs` and LRM lessons |
| A2 | Non-destructive merge (M1 to M6). | R3 at each time; Section 4 |
| A3 | Personal knowledge bases are in scope. Their owner decides and gets the notification. The administrator gets only shared knowledge bases. | Privacy rule of member knowledge bases; R2 is exact for shared knowledge bases |
| A4 | Verdict and split need a person session. | R1 |
| A5 | No member control on a proposal; reject with a note, then the LLM proposes a subset. | R1 |
| A6 | Representative by the deterministic keeper rule. | A2 of PRINCIPLES |
| A7 | No redirect for copies and parts. | Section 8.3 |
| A8 | No federation activity. | M5, Section 9 |
| A9 | No automatic apply and no restore in version 1. | Asymmetric risk; C1 |
| A10 | Capability `maintain` decides, as for `/dedup/*` now. | Keeps the current permission set |
| A11 | Server provider and server key for the judgement in all knowledge bases. | Precedent D3 and D7 |
| A12 | Terms of Section 17. | One word, one concept: "병합" alone names four other things now |

## 15. Owner question

**Q1. Extraction of a compiled document.**

| Option | Effect | Cost |
| :--- | :--- | :--- |
| (a) No extraction | The graph keeps only the extractions of the parts. A split has no graph step. | None. The graph gets no relation that crosses two parts. |
| (b) Extraction of the compiled document **(recommendation)** | The extraction sees the full work and can find relations that cross parts. Its graph contributions have the compiled document as source and belong to the merge (M4). A split removes them with the graph part of the existing document purge. The parts keep their extractions. Counts count the merge one time. | One extraction for each compilation. An entity that only the compiled document made goes away at a split, as at a purge. |

Recommendation (b): the value of a compilation merge is the full context of the work, also for the graph. The removal at a split uses code that already removes the graph contributions of one document.

## 16. Limits

1. Documents that the old near-duplicate merge merged cannot be split. Their loser rows and artifacts are deleted. A web merge left a checkpoint file (`data/checkpoints/pre-webmerge-*.db`); a CLI merge left none. A recovery from checkpoints is not in this design.
2. The graph of a duplicate merge keeps the extractions of all members. Two extraction runs of one text can differ.
3. A purged member does not come back (M6).
4. Remote servers do not see a merge (Section 9).

## 17. Terms

Proposed rows for `GLOSSARY.md` at implementation:

| Concept | Korean (UI) | English | Code | Definition |
| :--- | :--- | :--- | :--- | :--- |
| The feature | **문서 병합** | document merge | `document_merge`, `doc-merge` | Shows two or more documents of one knowledge base as one unit, by a recorded assertion. It changes no member document. Not the entity merge of the resolver, the theme merge, or the contribution merge. |
| Kind for duplicate ingest | **복본 병합** | duplicate merge | kind `duplicate` | Members have the same content. One representative is shown. |
| The shown member | **대표 문서** | representative | `representative_document_id` | Selected by the keeper rule at apply time. |
| The other members | **복본** | copy | role `copy` | Library term for a duplicate copy of one item. |
| Kind for a split document | **합본 병합** | compilation merge | kind `compilation` | Members are ordered parts of one whole. A new compiled document is shown. |
| The new document | **합본** | compiled document | `compiled_document_id`, `source_type` `compilation` | Library term for parts bound into one volume. |
| A member of a compilation | **부분 문서** | part | role `part` | |
| Undo of a merge | **문서 분리** | document split | action `split` | Closes the merge. The members are separate again. |
| LLM proposal | **병합 제안** | merge proposal | `document_merge_proposals` | |
| Deterministic candidate | **병합 후보** | merge candidate | `document_merge_candidates` | |
| Person decision | **판정** | verdict | `apply`, `reject`, `unsure` | Same word as alias correction and entity pair review. |
| Record that stops a set | **병합 제외** | merge exclusion | `document_merge_exclusions` | Parallel to 별칭 제외. |
| LLM run | **병합 점검** | merge sweep | `doc-merge sweep` | Parallel to 일괄 점검. |

## 18. Data (next schema version)

| Table | Columns (main) |
| :--- | :--- |
| `document_merge_candidates` | `id`, `kb_id`, `member_ids`, `signals`, `status` (`open`, `judged`, `closed`), `close_reason`, `created_at` |
| `document_merge_proposals` | `id`, `kb_id`, `candidate_id`, `kind` (`duplicate`, `compilation`, `split`), `member_ids`, `order`, `title`, `merge_id` (split only), `judgement` (relation, confidence, rationale, verified quotes), `provider`, `model`, `prompt_version`, `status` (`open`, `applied`, `rejected`, `invalid`, `expired`), `created_at`, `decided_at` |
| `document_merge_verdicts` | `proposal_id`, `account_id`, `verdict`, `note`, `created_at` |
| `document_merges` | `id`, `kb_id`, `kind`, `proposal_id`, `representative_document_id`, `compiled_document_id`, `applied_at`, `applied_by`, `split_at`, `split_by`, `split_reason` (`person`, `proposal`, `member_purged`, `superseded`), `supersedes` |
| `document_merge_members` | `merge_id`, `document_id`, `position`, `content_hash_at_apply` |
| `document_merge_exclusions` | `id`, `kb_id`, `set_key`, `member_ids`, `content_hashes`, `source` (`reject`, `split`), `created_at` |
| `document_merge_state` (cache, M3) | `document_id`, `kb_id`, `merge_id`, `role` (`representative`, `copy`, `compiled`, `part`, `retired`) |

The migration completes itself. It makes empty tables. The operator does nothing.

## 19. Work units

| Unit | Work |
| :--- | :--- |
| DM1 | Tables, state cache and rebuild, apply and split in the store. Invariant tests: the member rows, artifacts, sources, evidence, permalinks, and federation objects are equal before a merge and after its split, also with revisions and other merges between them. |
| DM2 | Read effects of Section 8: lists, search, counts, views, banners, API and MCP fields. |
| DM3 | Candidate check at ingest and revision, blocking, invariants, settings. |
| DM4 | LLM judgement, quote checks, sweep job and schedule, proposals, notifications. |
| DM5 | Verdict and split routes (person only), console tab, panel, and card, `en` and `ko` keys. |
| DM6 | Compilation: compiled document, compiled text cache, renditions, retirement, the parts page; Q1. |
| DM7 | Retirement of Section 12; `GLOSSARY.md`, `COMMANDS.md`, `API_HTTP_CONTRACT.md`, `openapi.yaml`, `NOTIFICATIONS.md`, `SCHEMA_VERSIONING.md`. |
| DM8 | Label report and golden set (Section 13). |

E2E (at least one): a proposal shows in `/moderation/kb/{n}`; `적용` removes the copy from the list and shows the badge; `분리` brings the copy back to the list and removes the badge; the copy page has the same content before and after.

## 20. Rejected alternatives

1. **Physical merge with a rollback payload.** The inverse fails when later documents changed the same entities or sources (Wikidata unmerge; alias correction R6).
2. **Database checkpoint restore.** It removes all later changes of the server.
3. **Event sourcing of the full document store.** Too large a change for this need.
4. **Symmetric same-as links without a shown unit.** Lists and counts would have no rule for which document to show.
5. **`Delete` of copies on remote servers.** Receivers treat a deletion as final.
6. **308 redirect from copies.** Caches outside the server keep it after a split.
7. **A person selects the cluster and the keeper.** Against R1.
8. **Automatic apply in version 1.** A false merge is the critical error (asymmetric risk), and there are no labels yet.
9. **Merge across knowledge bases.** Copies in other knowledge bases are intended (CT19, CT26; shared knowledge base design Section 13.6 item 3).
