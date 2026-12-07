# Cross-Layer Worldview Bridge, Theme Canonical Layers, and 2.5D Elevation Visualization

- **Document Identifier**: `DESIGN-CROSS-LAYER-BRIDGE-20261206`
- **Status**: Implemented (`SCHEMA_VERSION = 70 -> 71`; extended in `v73` with Direct KB Reference Layers and in `v74` with Global Public Real Auto-Reference, Theme-Shared Zero-Duplication Projection, Auto-2.5D ON, and Legacy Reset).
- **Date**: 2026-12-06 (updated 2026-12-07 for v73 Direct KB Reference Layers)
- **Principles**: [`PRINCIPLES.md`](../PRINCIPLES.md) (`A1`–`A4`, `B1`–`B4`, `C1`–`C4`, `F1`–`F3`, `G1`–`G2`).
- **Related Documents**:
  - [`WORLDVIEW_ISOLATION_AND_CONTAMINATION_CONTROL_DESIGN.md`](WORLDVIEW_ISOLATION_AND_CONTAMINATION_CONTROL_DESIGN.md) (Phase 1, `SCHEMA_VERSION = 64 -> 65`)
  - [`DECLARATIVE_TBOX_AND_RULE_INFERENCE_DESIGN.md`](DECLARATIVE_TBOX_AND_RULE_INFERENCE_DESIGN.md) (Phase 2, `SCHEMA_VERSION = 65 -> 66`)
  - [`SHARED_KNOWLEDGE_BASES_AND_THEMES_DESIGN.md`](SHARED_KNOWLEDGE_BASES_AND_THEMES_DESIGN.md) (`CT4`, `CT12`, `CT14`, `CT18`, `CT21`)
  - [`KNOWLEDGE_FEDERATION_DESIGN.md`](KNOWLEDGE_FEDERATION_DESIGN.md) (`KD7`, `KD9`, `§8.2`, `§10.4`)
  - [`API_V1_AND_REFERENCE_DESIGN.md`](API_V1_AND_REFERENCE_DESIGN.md) (`AR2`–`AR4`, `/api/v1/*`)
  - [`AGENT_DRIVEN_EXTRACTION_AND_EMBEDDING_DESIGN.md`](AGENT_DRIVEN_EXTRACTION_AND_EMBEDDING_DESIGN.md) (`AED4-rev`, `AED9`)
  - [`GRAPH_ENGINE_SHOPIFY_EDITIONS_ADOPTION_DESIGN.md`](GRAPH_ENGINE_SHOPIFY_EDITIONS_ADOPTION_DESIGN.md) (`src/bible/static/js/graph/`)
  - [`HOME_OVERVIEW_AND_CONTEXT_PANEL_DESIGN.md`](HOME_OVERVIEW_AND_CONTEXT_PANEL_DESIGN.md)

Evidence tags follow [`PRINCIPLES.md`](../PRINCIPLES.md) `F1`: `[code]`, `[measured]`, `[decision]`, `[proposal]`.

---

## 1. Problem Statement and Anonymized Empirical Baseline

Phase 1 ([`WORLDVIEW_ISOLATION_AND_CONTAMINATION_CONTROL_DESIGN.md`](WORLDVIEW_ISOLATION_AND_CONTAMINATION_CONTROL_DESIGN.md)) prevents `fictional -> real` contamination with `effective_knowledge_type`, a unidirectional firewall, and `same_as` vs. `based_on` separation `[code]`. Phase 2 ([`DECLARATIVE_TBOX_AND_RULE_INFERENCE_DESIGN.md`](DECLARATIVE_TBOX_AND_RULE_INFERENCE_DESIGN.md)) adds a declarative TBox (`src/claire/ontology/tbox.py`), intra-KB rule inference (`src/claire/ontology/inference.py`), and `propositions` provenance `[code]`.

However, strict isolation creates an operational disconnect when a document in a `real` knowledge base discusses a fictional work as an external subject (for example, a real-world developer interview about a fictional game or novel) `[measured]`:

1. **No downstream reference path during ingest**: Even when a curated `fictional` shared knowledge base already holds canonical character names, multilingual aliases, and domain context for that work, ingestion into a `real` personal knowledge base runs in isolation `[code]`. The extractor creates ungrounded `Concept` nodes with original-script strings and empty observations instead of linking the mention to the fictional work's canonical entity.
2. **Governance risk of direct KB-to-KB user linking**: Allowing every user to link arbitrary shared knowledge bases directly causes knowledge fragmentation across divergent shared KBs on the same subject `[decision]`. Anchoring cross-layer links on **Themes** (`themes.id`) keeps canonical subject boundaries governed by theme clustering and moderation (`CT11`, `CT12`), while an optional per-theme preferred shared KB pin lets a user choose one specific shared KB inside that theme without fragmenting the address space.
3. **False mixed-worldview promotion risk**: Under `src/claire/collaboration/worldview.py::document_worldview` and `_has_fictional_document_match`, a real-world article that discusses a fictional work can match a `fictional` theme signature and unintentionally promote the personal knowledge base's `effective_knowledge_type` to `'fictional'` `[code]`.
4. **2D flat canvas limits**: Current graph rendering (`src/bible/static/js/graph/network.js`) projects all nodes on a single 2D plane `[code]`. Displaying multiple worldview layers and cross-layer bridges on one flat 2D plane exceeds viewport area and causes severe visual overlap.

### 1.1 Anonymized Empirical Baseline (Scratch Bundles A, B, and C)

Scratch inspection of three anonymized graph bundles confirms these exact structural gaps `[measured]`:

| Metric | Bundle A (Personal `real`) | Bundle B (Shared `fictional`) | Bundle C (Personal `real`) | Empirical Observation |
| :--- | ---: | ---: | ---: | :--- |
| `documents` | 490 | 63 | 2 | Bundle C holds a real industry interview discussing a fictional work |
| `entities` | 3,412 | 329 | 40 | Each graph sits inside an isolated `kb_id` partition |
| `relations` | 5,474 | 532 | 38 | Zero cross-layer edge model exists today |
| `propositions` | 17,887 | 1,692 | 89 | Intra-KB proposition provenance is active (`v66`+) |
| `normalized` name overlap with Bundle B | 8 | — | 2 | Bundle A vs. B mixes real philosophy concepts with homonym collisions; Bundle C vs. B misses multilingual character variants |

Key empirical findings `[measured]`:

- **Real-about-Fiction isolation gap (Bundle C vs. Bundle B)**: Bundle C contains a real-world production interview (`effective_knowledge_type = 'real'`) that discusses a fictional work already documented in Bundle B (`effective_knowledge_type = 'fictional'`). Only 2 normalized entity names match directly between Bundle C and Bundle B. Multiple multilingual character names and variant work titles in Bundle C remain isolated as `Concept` nodes with zero aliases and zero observations because Bundle C cannot consult Bundle B's canonical lexicon during ingest.
- **Legitimate cross-worldview concepts vs. homonym collisions (Bundle A vs. Bundle B)**: Out of 8 exact normalized name overlaps between Bundle A (`real`) and Bundle B (`fictional`), several represent real-world architectural styles and philosophers referenced by the fictional work, while others represent same-string homonyms across disjoint domains (such as a technology company vs. a fictional character). Blind name-only cross-layer linking would corrupt both layers.

---

## 2. Locked Owner Decisions (`CB1`–`CB10`)

The following design decisions govern all Phase 3 cross-layer bridge and 2.5D visualization behavior `[decision]`:

| ID | Decision | Rule Summary |
| :--- | :--- | :--- |
| `CB1` | **Theme and Direct-KB layer address (`v73` extension)** | A downstream layer subscription (`kb_layer_subscriptions`) targets EITHER an active `Theme` (`target_theme_id`, `target_kind = "theme"`) OR directly an active curated knowledge base (`target_kb_id`, `target_kind = "kb"`, `SCHEMA_VERSION = 73`, owner decision 2026-12-07). Direct-KB subscriptions require zero auto-judged themes while enforcing self-subscription blocking (`422 self_layer_subscription`), `B1` personal KB isolation (active shared KBs or the caller's own personal KB only), and `CB3`–`CB7` identically to theme subscriptions. |
| `CB2` | **Per-theme preferred shared KB pin** | A subscriber MAY pin at most one active local shared KB (`preferred_kb_id`) within a subscribed theme. When unset, deterministic canonical resolution (`CB8`) selects the active provider KB. |
| `CB3` | **Mention vs. Use non-contamination** | Read-only cross-layer bridges (`about_work`, `discusses_fictional`) represent external *Mention* references. They MUST NOT copy target observations, relations, or propositions into the source KB, and MUST NOT by themselves flip a `real` KB's `effective_knowledge_type` to `'fictional'`. |
| `CB4` | **Upstream firewall preservation** | Downstream read-only grounding never weakens Phase 1's unidirectional `real -> fictional` write firewall (`src/claire/collaboration/worldview.py::check_worldview_firewall`). Contributions, curations, and forks from `fictional` to `real` remain blocked. |
| `CB5` | **Intra-KB TBox inference boundary** | Phase 2 deterministic rules (`src/claire/ontology/inference.py`) MUST stay strictly inside one `kb_id`. Cross-layer bridges never trigger cross-KB transitive chains, symmetry materialization, or `same_as` entity merges. |
| `CB6` | **Explicit subscriptions + post-ingest suggestions** | During ingest, ONLY explicitly subscribed themes with `auto_ground_ingest = 1` supply a bounded read-only reference lexicon. Unsubscribed public themes never inject prompt context automatically; post-ingest deterministic matching creates pending `cross_layer_bridge_suggestions`. |
| `CB7` | **Fail-closed homonym guard** | Same-string name equality across layers MUST NOT create a bridge or suggestion when TBox classes are disjoint (`src/claire/ontology/tbox.py::are_classes_compatible`) or when deterministic context/alias overlap fails (`PRINCIPLES.md` `C1`). |
| `CB8` | **Deterministic theme canonical resolution** | Target entity lookup inside a subscribed theme resolves through one deterministic order: (1) subscriber's `preferred_kb_id` if active and not excluded, (2) `themes.canonical_kb_id`, (3) highest-corroborated active local shared KB member of that theme (visible documents, then entity support count, tie-break lowest `kb_id`). Remote `firewall_blocked = 1` KBs are always excluded. |
| `CB9` | **Zero-dependency 2.5D elevation engine** | Extend `src/bible/static/js/graph/{core.js, simulation.js, renderers.js, network.js}` and `src/bible/static/js/app.js` with 2.5D elevated layer planes and 3D oblique bridge edges across both `WebGPURenderer` and `Canvas2DRenderer` (`PRINCIPLES.md` `G1`, `G2`, zero external JS libraries). |
| `CB10` | **Portal subgraph budget and Focus Dive** | Remote planes render only bridge anchor nodes plus bounded 1-hop intra-layer neighbors (`max_remote_layers = 3`, `max_remote_nodes = 48` per layer). Clicking "Dive into layer" smoothly shifts focus and switches the primary graph view to that layer. |

---

## 3. Cross-Layer Bridge Ontology and Worldview Matrix

Cross-layer bridges (`cross_layer_bridges`) are structurally distinct from intra-KB `relations` and `propositions` `[proposal]`:

- **Intra-KB `relations` / `propositions`**: Assert truths inside one `kb_id` worldview, participate in `tbox.py` and `inference.py`, and render on the primary plane (`z = 0`).
- **Inter-layer `cross_layer_bridges`**: Link one local `source_entity_id` in `source_kb_id` to a `target_theme_id` (and its resolved `resolved_target_kb_id` / `resolved_target_entity_id`) as a **non-assertive read-only cross-layer pointer**. Bridges do NOT enter `relations` or `propositions`, and render as oblique beams between `z = 0` and `z != 0`.

### 3.1 Closed `BridgeKind` Vocabulary and Worldview Matrix

Define a closed enum `BridgeKind` in new module `src/claire/ontology/bridges.py` (`[proposal]`):

| `BridgeKind` | Semantic Meaning | Allowed `source_worldview -> target_worldview` | Contaminates `real` Source? |
| :--- | :--- | :--- | :--- |
| `about_work` | Real-world article, company, or person discusses, produces, or reviews a fictional work or franchise entity. | `real -> fictional`, `real -> real` | **No** (Mention pointer) |
| `discusses_fictional` | Real-world commentary or analysis mentions a fictional character, faction, or canon element as external subject matter. | `real -> fictional` | **No** (Mention pointer) |
| `based_on_real` | Fictional entity draws inspiration from a real-world historical figure, place, event, or concept without identity merge. | `fictional -> real` | N/A (Target is `real`, source stays `fictional`) |
| `same_subject_cross_layer` | Two real-world layers reference the same real-world subject across separate themes (for example, company in two `real` themes). | `real -> real` | No |
| `canon_variant_of` | Separate fictional layer treats an alternate adaptation or spin-off entity as a canon variant across two `fictional` themes. | `fictional -> fictional` | N/A |

Validation rules (`C1` fail-closed) `[proposal]`:

1. `check_bridge_worldview(source_worldview, target_worldview, bridge_kind)` MUST reject any pair outside the allowed table above with HTTP `422 bridge_kind_worldview_mismatch`.
2. In particular, `fictional -> real` with `same_subject_cross_layer` MUST fail closed: fictional entities MUST NEVER assert identity with real-world entities (`same_as` separation per Phase 1 §4).
3. `fictional -> real` with `based_on_real` is read-only and directional from `fictional` to `real`; it NEVER writes back into the `real` target KB (`CB4`).

### 3.2 Synthetic Walkthrough (`Chronicle 1999`, `Studio Azure`, `Vesper`, and Homonym `Apple`)

Consider a personal `real` knowledge base `KB_P` subscribed to a `fictional` theme `Theme_F` (`Chronicle 1999` lore, whose canonical shared KB is `KB_F`):

1. **Ingest of a real producer interview (`https://example.com/interview/chronicle-1999-producer`) into `KB_P`**:
   - The document is classified `worldview_hint = 'real'` because it reports real-world studio decisions by `Studio Azure` (`Org`).
   - `KB_P` reads a bounded `<reference_layer_lexicon>` from `Theme_F` (`KB_F`): `Chronicle 1999` (`Work`), `Vesper` (`Concept` / `Character` in lore, aliases `["베스퍼", "갑"]`).
   - The extractor links entity `Chronicle 1999` in `KB_P` via `bridge_kind = 'about_work'` to `Theme_F` / `Vesper` via `'discusses_fictional'`.
   - `KB_P` keeps ONLY the interview's real-world observations (animation budget, release schedule) and records zero fictional plot observations from `KB_F`. `KB_P.effective_knowledge_type` remains `'real'`.
2. **Homonym guard (`Apple`)**:
   - `KB_P` contains `Apple` (`Org`, a technology company). `KB_F` contains a fictional character `Apple` (`Person` or fictional `Concept`).
   - When a new document in `KB_P` mentions `Apple` (`Org`), `are_classes_compatible("Org", "Person")` returns `False` (`disjoint_with`), and token context check fails (`CB7`). No bridge and no suggestion are created.

---

## 4. Theme Canonical Layer, Lifecycle, and Governance

A theme already aggregates shared knowledge bases of the same subject and `knowledge_type` (`src/claire/store/themes.py`, `src/claire/collaboration/theme_judgement.py`) `[code]`. Phase 3 adds a **virtual canonical resolution layer** on top of existing tables without duplicating entities or embeddings into a separate theme graph store `[proposal]`:

### 4.1 Deterministic Canonical Resolution (`CB8`)

For a subscription `(kb_id, target_theme_id, preferred_kb_id)`:

1. Resolve active theme ID by following `themes.merged_into_theme_id` iteratively (cycle guard max depth `8`) until reaching a non-merged theme.
2. Verify `theme.state == 'active'`. If `theme.state == 'empty'`, mark `kb_layer_subscriptions.mode = 'stale'` and skip lexicon/bridge resolution.
3. Candidate local shared KBs are rows in `theme_knowledge_bases` joined with `knowledge_bases` where:
   - `excluded = 0`, `is_personal = 0`, `state = 'active'`, `knowledge_type = theme.knowledge_type`.
4. Select canonical target KB in exact priority order:
   - **Priority 1 (`preferred_kb_id`)**: If the subscription sets `preferred_kb_id` and that KB is a valid candidate member in Step 3, select it.
   - **Priority 2 (`themes.canonical_kb_id`)**: Else if `themes.canonical_kb_id` is set and is a valid candidate member in Step 3, select it.
   - **Priority 3 (Deterministic corroboration ranking)**: Else pick the candidate member maximizing `(visible_documents, total_entity_sources, -kb_id)`.
5. If a theme has only remote federated members (`theme_remote_knowledge_bases` with `firewall_blocked = 0`) and zero local shared members, lexicon extraction uses cached local mirror rows ONLY if locally cached and unblocked; otherwise no remote network fetch occurs during ingest (`B2`, latency bound).

### 4.2 Lifecycle Transitions and Anti-Fragmentation Controls

| Event | Deterministic System Action |
| :--- | :--- |
| **Theme merged (`A -> B`)** | Update matching `kb_layer_subscriptions.target_theme_id` and `cross_layer_bridges.target_theme_id` from `A` to `B` (deduplicating conflicts); re-resolve `resolved_target_kb_id`. |
| **Theme becomes `empty`** | Set `kb_layer_subscriptions.mode = 'stale'` and `cross_layer_bridges.status = 'stale'`; retain records non-destructively (`A1`). |
| **Pinned KB leaves theme or is archived** | Clear `kb_layer_subscriptions.preferred_kb_id = NULL` (or `themes.canonical_kb_id = NULL`), fall back via `CB8`, and mark orphaned bridges whose `resolved_target_entity_id` has no `norm_name` match in the fallback KB as `'stale'`. |
| **Theme or KB `knowledge_type` override** | Re-validate every `cross_layer_bridges` row through `check_bridge_worldview`; mark violating bridges `'rejected'`. |
| **Document contributed from personal KB to shared KB** | `contributions.py` strips personal `cross_layer_bridges` before copy (`CT4` / `CT14`); target shared KB evaluates bridges only against its own subscriptions. |
| **Subscription quota** | Enforce `max_layer_subscriptions_per_kb` (`server_settings`, default `12`, range `1..64`) with `409 layer_subscription_limit_reached`. |

### 4.3 Precedence with Personal Mixed-KB Worldview Promotion (`worldview.py`)

In Phase 1, `src/claire/collaboration/worldview.py::_has_fictional_document_match` and `document_worldview` classify a personal KB document as `'fictional'` whenever `kb_document_matches` maps it to a `'fictional'` theme (`[code]`). That rule misclassifies a real-world interview about a fictional work if the user did not manually shield it `[measured]`.

Phase 3 refines `src/claire/collaboration/worldview.py::document_worldview` and `_personal_has_fictional_signals` with deterministic precedence (`[proposal]`, keeping `Invariant W1` intact):

1. If `documents.worldview_hint IN ('fictional', 'mixed')`: document worldview is `'fictional'` / `'mixed'` (promotes personal KB to `'fictional'`, unchanged).
2. If `documents.worldview_hint == 'real'`: document worldview is `'real'` EVEN IF the document links to a `'fictional'` theme via `about_work` or `discusses_fictional` Mention bridges OR has a `kb_document_matches` hit triggered solely by Mentioned work/character names (`CB3`).
3. If `documents.worldview_hint IS NULL` (untagged legacy/new doc): preserve fail-closed Phase 1 behavior (`_has_fictional_document_match` still yields `'fictional'`) UNLESS a deterministic `about_work` / `discusses_fictional` extraction classification explicitly sets `worldview_hint = 'real'` alongside non-copying Mention rules.

---

## 5. Database Schema and Idempotent Migration (`SCHEMA_VERSION = 70 -> 71`)

Current `SCHEMA_VERSION` in `src/claire/store/db.py` is `70` `[code]`. Phase 3 advances `SCHEMA_VERSION` to `71` with non-destructive, idempotent DDL (`PRINCIPLES.md` `A3`, `A4`). Preserve `src/claire/federation/knowledge/remote_kbs.py::TABLES` unchanged at the `v30` tuple.

### 5.1 Exact DDL (`claire.db` v71)

```sql
-- 1. Optional moderator/admin canonical member pin on themes
ALTER TABLE themes
    ADD COLUMN canonical_kb_id INTEGER REFERENCES knowledge_bases(id) ON DELETE SET NULL;

-- 2. Theme-anchored downstream layer subscriptions (CB1, CB2)
CREATE TABLE IF NOT EXISTS kb_layer_subscriptions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kb_id INTEGER NOT NULL REFERENCES knowledge_bases(id) ON DELETE CASCADE,
    target_theme_id INTEGER NOT NULL REFERENCES themes(id) ON DELETE CASCADE,
    preferred_kb_id INTEGER REFERENCES knowledge_bases(id) ON DELETE SET NULL,
    mode TEXT NOT NULL DEFAULT 'active' CHECK (mode IN ('active', 'paused', 'stale')),
    auto_ground_ingest INTEGER NOT NULL DEFAULT 1 CHECK (auto_ground_ingest IN (0, 1)),
    created_by_account_id INTEGER,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    UNIQUE(kb_id, target_theme_id)
);
CREATE INDEX IF NOT EXISTS idx_kb_layer_subscriptions_kb
    ON kb_layer_subscriptions(kb_id, mode);
CREATE INDEX IF NOT EXISTS idx_kb_layer_subscriptions_theme
    ON kb_layer_subscriptions(target_theme_id);

-- 3. Non-contaminating cross-layer entity bridges (CB3, CB5)
CREATE TABLE IF NOT EXISTS cross_layer_bridges (
    id TEXT PRIMARY KEY,
    source_kb_id INTEGER NOT NULL REFERENCES knowledge_bases(id) ON DELETE CASCADE,
    source_entity_id TEXT NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
    source_document_id TEXT REFERENCES documents(id) ON DELETE SET NULL,
    target_theme_id INTEGER NOT NULL REFERENCES themes(id) ON DELETE CASCADE,
    resolved_target_kb_id INTEGER REFERENCES knowledge_bases(id) ON DELETE SET NULL,
    resolved_target_entity_id TEXT,
    target_norm_name TEXT NOT NULL,
    target_entity_type TEXT NOT NULL,
    bridge_kind TEXT NOT NULL CHECK (
        bridge_kind IN (
            'about_work',
            'discusses_fictional',
            'based_on_real',
            'same_subject_cross_layer',
            'canon_variant_of'
        )
    ),
    origin TEXT NOT NULL CHECK (origin IN ('ingest_grounded', 'manual', 'suggestion_accepted')),
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'stale', 'rejected')),
    confidence REAL NOT NULL DEFAULT 1.0 CHECK (confidence >= 0.0 AND confidence <= 1.0),
    rationale TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_cross_layer_bridges_unique
    ON cross_layer_bridges(
        source_kb_id,
        source_entity_id,
        target_theme_id,
        COALESCE(resolved_target_entity_id, target_norm_name),
        bridge_kind
    );
CREATE INDEX IF NOT EXISTS idx_cross_layer_bridges_source
    ON cross_layer_bridges(source_kb_id, source_entity_id, status);
CREATE INDEX IF NOT EXISTS idx_cross_layer_bridges_theme
    ON cross_layer_bridges(target_theme_id, resolved_target_kb_id, status);
CREATE INDEX IF NOT EXISTS idx_cross_layer_bridges_doc
    ON cross_layer_bridges(source_kb_id, source_document_id);

-- 4. Post-ingest deterministic bridge suggestions for unsubscribed public themes (CB6)
CREATE TABLE IF NOT EXISTS cross_layer_bridge_suggestions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_kb_id INTEGER NOT NULL REFERENCES knowledge_bases(id) ON DELETE CASCADE,
    source_entity_id TEXT NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
    source_document_id TEXT REFERENCES documents(id) ON DELETE CASCADE,
    target_theme_id INTEGER NOT NULL REFERENCES themes(id) ON DELETE CASCADE,
    target_kb_id INTEGER NOT NULL REFERENCES knowledge_bases(id) ON DELETE CASCADE,
    target_entity_id TEXT NOT NULL,
    target_norm_name TEXT NOT NULL,
    target_entity_type TEXT NOT NULL,
    proposed_bridge_kind TEXT NOT NULL CHECK (
        proposed_bridge_kind IN (
            'about_work',
            'discusses_fictional',
            'based_on_real',
            'same_subject_cross_layer',
            'canon_variant_of'
        )
    ),
    score REAL NOT NULL CHECK (score >= 0.0 AND score <= 1.0),
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'accepted', 'dismissed')),
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_cross_layer_suggestions_unique
    ON cross_layer_bridge_suggestions(
        source_kb_id,
        source_entity_id,
        target_theme_id,
        target_entity_id,
        proposed_bridge_kind
    );
CREATE INDEX IF NOT EXISTS idx_cross_layer_suggestions_kb_status
    ON cross_layer_bridge_suggestions(source_kb_id, status, score DESC);
```

### 5.2 Migration (`_migrate_v71_cross_layer_bridges`) and Cleanup Hooks

1. **Idempotent migration (`src/claire/store/db.py`)**:
   - Check `PRAGMA table_info(themes)` and add `canonical_kb_id` only if absent (`_ensure_column`).
   - Run all `CREATE TABLE IF NOT EXISTS` and `CREATE INDEX IF NOT EXISTS` statements above.
   - Insert default `server_settings` key `'max_layer_subscriptions_per_kb' = '12'` via `INSERT OR IGNORE`.
2. **Purge, delete, and heal hooks**:
   - `src/claire/store/db.py::purge_document_cascade`: mark `cross_layer_bridges` whose `source_document_id` was purged as `'stale'` (or delete when `source_entity_id` is purged by cascade), and delete matching `cross_layer_bridge_suggestions`.
   - `src/claire/store/db.py::heal_graph`: remove `cross_layer_bridges` referencing missing `target_theme_id` or mark rows `'stale'` when `resolved_target_entity_id` no longer exists in `resolved_target_kb_id`.
   - `src/claire/store/knowledge_base.py::KnowledgeBaseManager.delete_kb`: include `kb_layer_subscriptions`, `cross_layer_bridges`, and `cross_layer_bridge_suggestions` in explicit KB cleanup lists alongside `ON DELETE CASCADE`.
   - `src/claire/extract/decision.py::rollback_resolution`: undo `cross_layer_bridges` created solely by the rolled-back `source_document_id`.

---

## 6. Downstream Ingest Grounding, Retrieval, API v1, and MCP Contracts

### 6.1 Module Boundaries

- **`src/claire/ontology/bridges.py`**: Pure definitions for `BridgeKind`, `WORLDVIEW_BRIDGE_MATRIX`, `check_bridge_worldview`, and `MAX_BRIDGE_TARGETS_PER_ENTITY = 4`. Zero DB or LLM dependencies.
- **`src/claire/store/layer_bridges.py`**: Dedicated SQLite CRUD and canonical theme resolution (`resolve_theme_canonical_kb`, subscription CRUD, bridge upsert/query, suggestion CRUD, portal subgraph query). Callers own transactions.
- **`src/claire/collaboration/layer_lexicon.py`**: Deterministic read-only lexicon builder (`build_reference_lexicon`) and post-commit suggestion scanner (`detect_bridge_suggestions`). Zero LLM calls (`PRINCIPLES.md` `A2`).

### 6.2 Bounded Read-Only Lexicon and `extract-v11`

Before extraction runs on a document `D` in `kb_id`:

1. **Lexicon selection (`build_reference_lexicon`)**:
   - Query active subscriptions (`mode = 'active' AND auto_ground_ingest = 1`) for `kb_id`.
   - Resolve each subscribed theme's canonical KB via `CB8`, skipping hidden/pending documents and any `firewall_blocked = 1` source.
   - Rank target entities in the canonical KB by normalized token/alias overlap against `D.title` + `D.raw_text[:8000]` (secondary tie-breaker: entity document support count).
   - Cap output at **`MAX_LEXICON_ENTRIES = 60`** and **`MAX_LEXICON_CHARS = 6000`**.
   - Format each entry strictly as a read-only identity hint: `[theme:<number>|<worldview>|kb:<resolved_kb_id>|ent:<id>|type:<type>] <canonical_name> (aliases: ...) — <first 140 chars of 1-line summary or first observation>`. Never include full prose or relation lists.
2. **Prompt parameterization (`src/claire/extract/prompts.py`, `PROMPT_VERSION = "extract-v11"`)**:
   - Add an optional inert `<reference_layer_lexicon>` block after `{ontology}` only when `reference_lexicon` is non-empty.
   - Instruct the model:
     - Use the lexicon ONLY to normalize names/aliases and emit `bridge_targets` (`BridgeKind`, `target_theme_number`, `target_entity_id`) when the source document discusses that entity.
     - NEVER copy lore, claims, or observations from `<reference_layer_lexicon>` into `summary`, `observations`, `key_claims`, or intra-KB `relations` (`CB3`).
     - If a name in the document belongs to a disjoint TBox class (for example `Org` vs. fictional `Person`), do NOT emit a bridge target (`CB7`).
3. **Agent client parity (`src/claire/ingest/client_extraction.py`)**:
   - Expose `reference_lexicon` in `get_staged_source` (`extract_read`) at `offset == 0` alongside `ontology` (`extract_spec`).
   - Add `bridge_targets: list[ClientBridgeTargetSpec] = Field(default_factory=list, max_length=4)` on `ClientExtractedEntity` (and matching `ExtractedEntity` in `src/claire/extract/provider.py`) with `ConfigDict(extra="forbid", strict=True)` (`C4`).
   - Validate deterministically before DB commit (`submit_client_extraction` and `src/claire/ingest/pipeline.py`):
     - `target_theme_number` MUST be an active subscription of `kb_id` (`422 bridge_target_not_subscribed`).
     - `target_entity_id` MUST exist in the theme's resolved canonical KB (`422 bridge_target_not_found`).
     - `check_bridge_worldview` MUST pass (`422 bridge_kind_worldview_mismatch`).
     - `tbox.are_classes_compatible` OR explicit Mention bridge rule (`about_work`/`discusses_fictional` connecting `Work`/`Concept` or matching `Character`/`Person`) MUST pass (`422 bridge_homonym_disjoint_blocked` on incompatible tech `Org` vs. fictional character).
4. **Post-commit deterministic suggestions (`CB6`)**:
   - After commit, if `D` contains unbridged entities whose `norm_name` or alias (length `>= 3`, excluding 2-letter acronyms) matches an entity in an unsubscribed active public `Theme` (via its `CB8` canonical KB), AND TBox compatibility + at least 1 document-level theme co-occurrence signal pass (`CB7`), insert a `pending` row into `cross_layer_bridge_suggestions` with zero LLM calls (`A2`).

### 6.3 REST API v1 and MCP Surface Contracts (`C4` Sealed)

Extend `src/claire/api/v1/` (`schemas.py`, `router.py`, `graph.py`, new `layers.py`) and `src/claire/api/mcp_tools.py`:

| Surface | Method / Tool | Purpose & Contract |
| :--- | :--- | :--- |
| **API v1** | `GET /api/v1/kbs/{kb}/layers` | List layer subscriptions, resolved canonical KB, and available active themes (`read`). |
| **API v1** | `POST /api/v1/kbs/{kb}/layers` | Subscribe `kb` to `target_theme_number` with optional `preferred_kb_number` (`curate` / owner; enforces `max_layer_subscriptions_per_kb` and `B1` visibility). |
| **API v1** | `PATCH /api/v1/kbs/{kb}/layers/{theme}` | Update `preferred_kb_number`, `mode` (`active` \| `paused`), or `auto_ground_ingest` (`curate` / owner). |
| **API v1** | `DELETE /api/v1/kbs/{kb}/layers/{theme}` | Remove subscription and optionally purge or mark existing bridges `'stale'` (`curate` / owner). |
| **API v1** | `GET /api/v1/kbs/{kb}/bridges` | List bridges for `kb` filtered by `entity_id`, `target_theme`, `bridge_kind`, or `status` (`read`). |
| **API v1** | `POST /api/v1/kbs/{kb}/bridges` | Create manual bridge after deterministic `check_bridge_worldview` + `CB7` check (`curate` / owner). |
| **API v1** | `DELETE /api/v1/kbs/{kb}/bridges/{bridge_id}` | Delete or reject one bridge (`curate` / owner). |
| **API v1** | `GET /api/v1/kbs/{kb}/bridge-suggestions` | List `pending` cross-layer suggestions (`read`). |
| **API v1** | `POST /api/v1/kbs/{kb}/bridge-suggestions/{id}/accept` | Accept suggestion: auto-subscribes target theme if requested (`subscribe=true`) and creates active bridge (`curate` / owner). |
| **API v1** | `POST /api/v1/kbs/{kb}/bridge-suggestions/{id}/dismiss` | Mark suggestion `'dismissed'` (`curate` / owner). |
| **API v1** | `GET /api/v1/kbs/{kb}/graph` | Add query params `layers=0\|1` (default `0` for backward compatibility), `max_remote_layers` (default `3`, max `5`), `max_remote_nodes` (default `48`, max `100`). When `layers=1`, response appends sealed `layers` and `bridges` fields. |
| **API v1** | `GET /api/v1/kbs/{kb}/entities/{id}` | Add `include_bridges=false\|true` (default `false`); returns read-only `bridges` metadata with target theme label, worldview badge, canonical KB number, and 1-line summary. |
| **MCP** | `layer_list(kb)` | Read-only tool returning subscribed layers and canonical KB resolution (`readonly` scope). |
| **MCP** | `bridge_list(kb, entity_id=None)` | Read-only tool returning active cross-layer bridges (`readonly` scope). |
| **MCP** | `entity_get` & `graph_context` | Add `include_bridges: bool = False`; format cross-layer data in isolated `[Reference Layer: <theme> (<worldview>)]` blocks so agents never conflate external lore with primary KB facts (`CB3`). |
| **MCP** | `extract_read` | Return `reference_lexicon` at `offset == 0` for subscribed layers (`CB6`). |

---

## 7. 2.5D Elevation Graph Visualization (`src/bible/static/js/graph/`)

The visualization extends Claire Bible's zero-dependency graph engine (`src/bible/static/js/graph/{core.js, simulation.js, renderers.js, network.js}`, inlined via `src/bible/web/pages.py::_GRAPH_ENGINE_FILES`) `[code]` `[decision]`. It adds **zero external libraries** (`PRINCIPLES.md` `G2`) and preserves 100% backward compatibility when 2.5D layer mode is off (`elevationMode: false` default).

### 7.1 Mathematical Projection and Coordinate Mapping (`network.js`)

Add a closed-form 2.5D camera projection in `src/bible/static/js/graph/network.js`:

1. **Elevation state**:
   - `elevationMode` (`false` by default; toggled via `setOptions({ renderer: { elevationMode: true } })`).
   - Smooth interpolated `tilt` angle: `0.0` rad in 2D mode, `0.58` rad (~33 deg) in 2.5D mode (instant transition when `prefers-reduced-motion: reduce` is active).
   - Worldview-coded Z levels (`item.layerZ` in `[-1.5, +1.5]`):
     - `z = 0`: Primary active knowledge base plane.
     - `z = -1, -2, ...`: Fictional reference layer planes (below primary when primary is `real`, or stacked sequentially).
     - `z = +1, +2, ...`: Real reference layer planes (above primary).
2. **Projection `_project(wx, wy, wz)`**:
   - Let `(dx, dy) = (wx - cam.x, wy - cam.y)` and `s = cam.scale`.
   - Vertical compression `ky = cos(tilt)` (approx `0.836` at `0.58 rad`).
   - Screen elevation offset `dz = wz * layerGapPx * sin(tilt)` where `layerGapPx` scales smoothly with `clamp(s, 0.35, 1.5)`.
   - Perspective foreshortening factor `p = clamp(1.0 + (dy * sin(tilt) * 0.00045) + wz * 0.05, 0.72, 1.28)`.
   - Final screen coordinates:
     - `sx = W / 2 + dx * s * p`
     - `sy = H / 2 + dy * s * ky * p - dz`
3. **Inverse pointer mapping and z-aware hit testing**:
   - `DOMtoCanvas(p)` inverts `_project` onto `z = 0` so panning, zooming, and dragging nodes on the primary plane remain exact.
   - `_hitNode(x, y, slop)` tests primary-plane (`z == 0`) nodes first so active nodes are never occluded by background remote planes, then tests visible remote-plane nodes (`z != 0`) for inspection or Dive selection.

### 7.2 Shared `Frame` Painter's Algorithm Draw Order (`renderers.js` & `network.js`)

Both `WebGPURenderer` and `Canvas2DRenderer` read the exact `Frame` buffers (`NODE_STRIDE = 12`, `EDGE_STRIDE = 16` in `src/bible/static/js/graph/renderers.js`) `[code]`. No WGSL shader ABI break is required because `network.js` computes projected `(sx, sy, sr)` and Painter's draw order before calling `frame.pushNode` and `frame.pushEdge`:

1. **Pass 1 — Lower remote planes (`z < 0`, farthest to nearest)**:
   - Draw translucent rounded isometric bounding parallelogram on `labelCtx` (light/dark theme-aware CSS token fill, `alpha = 0.06`) with theme badge & `real`/`fictional` tag.
   - Push remote intra-plane edges (`alpha *= 0.45`) and portal nodes (`alpha = 0.65`, `SHAPE_CIRCLE`, boosted to `0.95` when hovered or connected to a hovered primary node).
2. **Pass 2 — Lower oblique 3D bridge beams (`z < 0 <-> z = 0`)**:
   - Push oblique edges connecting primary anchor `(sx_src, sy_src)` to remote anchor `(sx_tgt, sy_tgt)` with `dash = 6`, gradient from source worldview color to target worldview color, and animated directional flow packets along the oblique screen vector.
3. **Pass 3 — Primary active plane (`z = 0`)**:
   - Draw existing `Simulation` hubs, spokes, cross-edges, rings, and highlights at full opacity (`1.0`).
4. **Pass 4 — Upper oblique 3D bridge beams (`z = 0 <-> z > 0`)**.
5. **Pass 5 — Upper remote planes (`z > 0`, nearest to farthest)** with translucent plane frame, intra-plane edges, and portal nodes (`alpha = 0.65`).

### 7.3 Portal Subgraph Layout and Workspace UX (`simulation.js`, `app.js`)

1. **Aligned Portal Subgraph Placement (`simulation.js`)**:
   - Remote layer nodes do NOT enter primary-plane hub-packing physics (`buildHierarchy` / `packStars` stay isolated on `z = 0`).
   - Instead, each remote bridge anchor node is placed at `(x_anchor, y_anchor) = (x_primary_counterpart, y_primary_counterpart)` in world `(x, y)` coordinates so its oblique beam rises or drops vertically with minimal cross-screen spaghetti.
   - Bounded 1-hop intra-layer neighbor satellites (`<= 6` per anchor, capped by `max_remote_nodes = 48`) fan out in a deterministic ring of radius `46px` around `(x_anchor, y_anchor)`.
2. **Workspace Controls (`src/bible/static/js/app.js`, `src/bible/static/js/icons.js`)**:
   - Add a `2D / 2.5D` layer toggle button using a 16x16 `currentColor` inline SVG icon in `icons.js` (`PRINCIPLES.md` `G1`, zero emojis).
   - Render a compact **Layer Stack Legend** (`z > 0`, `z = 0`, `z < 0`) with native `input[type="checkbox"][switch]` visibility toggles (`G2`) and keyboard shortcuts (`L` toggles 2.5D mode, `[` / `]` cycles active layer focus).
   - Clicking a remote node or oblique bridge opens a read-only **Cross-Layer Card** in the right context panel showing the remote theme label, canonical KB badge, 1-line summary, and a **"Dive into layer"** button that animates `z_target -> 0` and navigates/switches the workspace to that target layer.

---

## 8. Security, Federation, Graph Bundle, and Formal Invariants (`L1`–`L7`)

### 8.1 Security & Federation Boundaries

1. **Visibility Guard (`PRINCIPLES.md` `B1`)**:
   - A private personal KB MAY subscribe to public themes (`themes` are always public per `CT5`) and read public shared KBs.
   - Public/anonymous readers on `/api/v1/kbs/{kb}/graph` or shared views MUST NEVER see private personal subscriptions, bridges, or suggestions.
   - Shared KBs (`is_personal = 0`) MAY subscribe only to other active local public themes; non-moderator members receive `403 kb_capability_required`.
2. **Federation Isolation**:
   - Remote KBs with `kf_remote_knowledge_bases.firewall_blocked = 1` are excluded from `CB8` canonical resolution, lexicons, suggestions, and `layers=1` responses.
   - Cross-layer bridges of a personal KB remain strictly local and are NEVER emitted inside outbound `Offer` (`claire:Contribution`) payloads.
3. **Graph Bundle Format (`GRAPH_BUNDLE_FORMAT_VERSION = 5 -> 6`)**:
   - Bump `src/claire/ops/graph_bundle.py::GRAPH_BUNDLE_FORMAT_VERSION = 6` (`[proposal]`).
   - Optionally export `kb_layer_subscriptions` and `cross_layer_bridges` tables inside `graph_export.db` (keeping `manifest.json` free of account IDs, tokens, or PII per `B4`).
   - Keep `import_graph_bundle` backward compatible with format versions `1` through `5`, scrubbing any `cross_layer_bridges` rows that fail `check_bridge_worldview`.

### 8.2 Formal Invariants (`L1`–`L7`)

- **Invariant L1 (Theme Anchor)**: Every `kb_layer_subscriptions` and `cross_layer_bridges` row MUST reference a valid `themes.id`. Direct un-themed KB subscriptions are impossible.
- **Invariant L2 (Mention Non-Contamination)**: Creating, reading, or rendering `about_work` or `discusses_fictional` bridges MUST NOT copy target `observations`, `relations`, or `propositions` into `source_kb_id` and MUST NOT change `source_kb.effective_knowledge_type` to `'fictional'`.
- **Invariant L3 (Firewall Preservation)**: No cross-layer bridge, lexicon, or suggestion path may bypass `check_worldview_firewall` (`fictional -> real` write block).
- **Invariant L4 (Intra-KB TBox Inference)**: `src/claire/ontology/inference.py` MUST operate exclusively on `(kb_id)` partitions; bridges never enter `propositions` or trigger cross-KB rules.
- **Invariant L5 (Homonym Fail-Closed)**: Disjoint TBox class collisions (`Org` vs. `Person`, etc.) across layers MUST NOT auto-bridge or generate suggestions (`CB7`).
- **Invariant L6 (Deterministic Theme Resolution)**: Given one database state, `resolve_theme_canonical_kb` returns the exact same `kb_id` across repeated calls (`CB8`).
- **Invariant L7 (Zero-Dependency Engine Parity)**: With `elevationMode = false`, `Network` produces identical 2D coordinates, marker behavior, and `tests/test_graphview.py` compatibility as `v70` HEAD; with `elevationMode = true`, both `WebGPURenderer` and `Canvas2DRenderer` render identical projected `Frame` buffers.

---

## 9. Staged Rollout Order (`CL1`–`CL6`) and Verification Strategy

| Stage | Scope & Modules (`file::Symbol`) | Verification Gate |
| :--- | :--- | :--- |
| **`CL1` Ontology Bridges, Schema v71, & Store Core** | `src/claire/ontology/bridges.py`, `src/claire/store/db.py::_migrate_v71_cross_layer_bridges`, `src/claire/store/layer_bridges.py`, `purge_document_cascade`, `heal_graph`, `delete_kb` | Idempotent `v70 -> v71` migration test; `CB8` canonical resolution priority tests; `check_bridge_worldview` matrix tests |
| **`CL2` Lexicon Builder, `extract-v11`, & Post-Ingest Suggestions** | `src/claire/collaboration/layer_lexicon.py`, `src/claire/extract/prompts.py` (`extract-v11`), `src/claire/ingest/{pipeline.py, client_extraction.py}`, `src/claire/collaboration/worldview.py` (`document_worldview` precedence) | Bounded lexicon tests (`60` / `6000` caps); synthetic `Chronicle 1999` / `Vesper` grounding + homonym `Apple` rejection tests; `real` KB stays `real` on Mention bridge |
| **`CL3` REST API v1, MCP Tools, & Sealed Contracts** | `src/claire/api/v1/{schemas.py, layers.py, graph.py, router.py}`, `src/claire/api/mcp_tools.py`, `docs/implementation/openapi.yaml` | `C4` `SealedModel` checks; API v1 & MCP subscription/bridge/suggestion/graph(`layers=1`) integration tests; `B1` private-KB visibility tests |
| **`CL4` Graph Bundle v6 & Federation Guards** | `src/claire/ops/graph_bundle.py`, `src/claire/collaboration/contributions.py` (strip personal bridges on contribution) | Bundle `v6` round-trip + `v5` backward import tests; contribution bridge-stripping test; `B4` privacy scan |
| **`CL5` 2.5D Elevation Graph Engine & Workspace UX** | `src/bible/static/js/graph/{core.js, simulation.js, renderers.js, network.js}`, `src/bible/static/js/app.js`, `src/bible/static/js/icons.js`, `src/claire/i18n/locales/{en,ko}.json` | `tests/test_graphview.py`, `tests/test_graphview_runtime.py`, `tests/test_ui_line_icons.py`, `tests/test_biome_lint.py`, Playwright E2E 2.5D toggle/oblique bridge/Dive tests |
| **`CL6` Implementation Docs Sync & Full CI** | Update `docs/implementation/{SCHEMA_VERSIONING.md, EXTRACTION.md, GRAPH_ENGINE.md, THEMES.md, API_AND_MCP_GUIDE.md, COMMANDS.md, GLOSSARY.md, IMPLEMENTATION_STATUS.md}` | `tests/test_docs_consistency.py`, `tests/test_api_v1_reference.py`, `tests/test_architecture_boundaries.py`, full `bash ./scripts/ci.sh` |
