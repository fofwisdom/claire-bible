# Phase 2 Design: Declarative TBox, Rule Inference, and Proposition Metadata

- **Document Identifier**: `DESIGN-TBOX-AND-RULE-INFERENCE-20261201`
- **Status**: Implemented (`claire.db` `v66`, extended to `TBOX_VERSION = "tbox-v2"` with 19 classes and 14 relations; verified against `HEAD e4aa3d10`, `SCHEMA_VERSION = 95`): `src/claire/ontology/tbox.py`, `src/claire/ontology/inference.py`, `src/claire/store/inference.py`, `src/claire/store/temporal.py`, `claire tbox-reconcile`, and `/api/admin/graph/tbox/*`. Base-worldview inheritance in Section 1.1 item 1 remains deferred while cross-layer read-only bridges were implemented under [`CROSS_LAYER_WORLDVIEW_BRIDGE_AND_25D_VISUALIZATION_DESIGN.md`](CROSS_LAYER_WORLDVIEW_BRIDGE_AND_25D_VISUALIZATION_DESIGN.md) (`v71`–`v74`).
- **Implementation**: [`EXTRACTION.md`](../implementation/EXTRACTION.md) (§3), [`GRAPH_ENGINE.md`](../implementation/GRAPH_ENGINE.md), [`COMMANDS.md`](../implementation/COMMANDS.md) (§3.21), [`ACCOUNTS.md`](../implementation/ACCOUNTS.md) (§5.9), [`API_AND_MCP_GUIDE.md`](../implementation/API_AND_MCP_GUIDE.md), [`API_HTTP_CONTRACT.md`](../implementation/API_HTTP_CONTRACT.md), [`SCHEMA_VERSIONING.md`](../implementation/SCHEMA_VERSIONING.md) (`v66`).
- **Date**: 2026-12-01
- **Principles**: [`PRINCIPLES.md`](../PRINCIPLES.md) (`A1`–`A4`, `B4`, `C1`–`C4`, `F1`–`F3`, `G1`–`G2`).
- **Related Documents**:
  - [`WORLDVIEW_ISOLATION_AND_CONTAMINATION_CONTROL_DESIGN.md`](WORLDVIEW_ISOLATION_AND_CONTAMINATION_CONTROL_DESIGN.md) (Phase 1, `SCHEMA_VERSION = 64 -> 65`)
  - [`CROSS_LAYER_WORLDVIEW_BRIDGE_AND_25D_VISUALIZATION_DESIGN.md`](CROSS_LAYER_WORLDVIEW_BRIDGE_AND_25D_VISUALIZATION_DESIGN.md) (Phase 3, `SCHEMA_VERSION = 70 -> 71`: Theme-anchored downstream reference layers, Mention bridges, and 2.5D visualization)
  - [`CROSS_TYPE_ENTITY_RESOLUTION_AND_VLM_LOCALIZATION_DESIGN.md`](CROSS_TYPE_ENTITY_RESOLUTION_AND_VLM_LOCALIZATION_DESIGN.md)
  - [`KNOWLEDGE_GRAPH_LINKING_AND_CALIBRATION_DESIGN.md`](KNOWLEDGE_GRAPH_LINKING_AND_CALIBRATION_DESIGN.md)
  - [`HOME_OVERVIEW_AND_CONTEXT_PANEL_DESIGN.md`](HOME_OVERVIEW_AND_CONTEXT_PANEL_DESIGN.md) (solid for facts, dashed for inferences)
  - [`AGENT_DRIVEN_EXTRACTION_AND_EMBEDDING_DESIGN.md`](AGENT_DRIVEN_EXTRACTION_AND_EMBEDDING_DESIGN.md) (`§5.3`, `§5.4`)
  - [`AGENT_CLIENT_COMMON_SPEC.md`](AGENT_CLIENT_COMMON_SPEC.md) (`§4`)
  - [`API_V1_AND_REFERENCE_DESIGN.md`](API_V1_AND_REFERENCE_DESIGN.md) (`AR2`–`AR4`, `/api/v1/*`)
  - [`ALIAS_CORRECTION_DESIGN.md`](ALIAS_CORRECTION_DESIGN.md) (`Provenance`, `upsert_entity` safety)
  - [`MISSING_LINK_DISCOVERY_IDEAS.md`](../ideas/MISSING_LINK_DISCOVERY_IDEAS.md) (out-of-scope ideas only, per `AGENTS.md`)

Evidence tags follow [`PRINCIPLES.md`](../PRINCIPLES.md) `F1`: `[code]`, `[measured]`, `[decision]`, `[proposal]`.

---

## 1. Scope, Problem Statement, and Explicit Deferrals

Claire Bible currently uses a flat 11-type entity enum, a flat 11-type relation enum, plain-string observations, and unversioned edges (`[code]`).
Phase 2 upgrades this structure into a declarative TBox, a deterministic rule inference engine, and first-class proposition metadata.

### 1.1 Explicit Deferrals and Out-of-Scope Boundaries

1. **Base-worldview inheritance stays deferred (`[decision]`)**:
   - Follow-up work covers cross-KB inheritance of real-world TBox or ABox facts into a `fictional` knowledge base.
   - Every inference rule in Phase 2 MUST run strictly inside one `kb_id` partition.
   - Read-only cross-layer bridges (`cross_layer_bridges`) are specified separately in [`CROSS_LAYER_WORLDVIEW_BRIDGE_AND_25D_VISUALIZATION_DESIGN.md`](CROSS_LAYER_WORLDVIEW_BRIDGE_AND_25D_VISUALIZATION_DESIGN.md); they keep intra-KB TBox inference inside one `kb_id` while full defeasible base-worldview inheritance remains deferred. `[proposal]`
2. **Latent LLM bridge-node discovery stays out of scope (`AGENTS.md`)**:
   - [`MISSING_LINK_DISCOVERY_IDEAS.md`](../ideas/MISSING_LINK_DISCOVERY_IDEAS.md) describes unapproved ideas for probabilistic or LLM-based latent bridge discovery.
   - Phase 2 implements only deterministic, zero-LLM TBox rules (`PRINCIPLES.md` `A2`).

### 1.2 Anonymized Empirical Motivation (Bundles 1–3)

Scratch inspection of three anonymized graph bundles proves five structural defects in the current flat schema `[measured]`:

| Defect | Bundle 1 | Bundle 2 | Bundle 3 | Root Cause in Code (`[code]`) |
| :--- | ---: | ---: | ---: | :--- |
| `related_to` catch-all overuse | 26.9% (143/532) | 19.9% (166/834) | 8.3% (451/5,416) | Flat `RelationType` without hierarchy or domain/range guidance |
| Anomalous `authored_by` / `part_of` pairs | `Person->Tool`: 20, `Event->Tool`: 23 | `Person->Tool`: 24, `Org->Person`: 3 | `Concept->Org`: 40, `Concept->Person`: 20 | `RELATION_DOMAIN_RANGE` sets `(None, None)` on 10 of 11 relations |
| Missing symmetric inverses | 42.9%–100.0% | 80.0%–100.0% | 60.0%–84.1% | Directed `relations` rows lack symmetry completion |
| Cycles and bidirectional conflicts | `part_of` cycle: 1 | 0 | `part_of` cycle: 1; `uses`: 7, `implements`: 4 | No DAG acyclicity or asymmetry check |
| Unmaterialized 2-hop `part_of` chains | 57 pairs | 219 pairs | 571 pairs | No bounded transitivity rule |
| Plain-string `observations` (0 provenance) | 1,160 strings (100%) | 1,707 strings (100%) | 12,294 strings (100%) | `entities.observations` stores JSON `list[str]` (15,161 strings) |
| Temporal keys in `relations.props` | 0 / 532 (0%) | 0 / 834 (0%) | 0 / 5,416 (0%) | `upsert_relation` drops `props` on duplicate `(kb_id, type, source_id, target_id)` |
| `norm_name` cross-type collisions | 0 | 1 group (`Concept`+`Tool`) | 11 groups (of 12) | `GENERIC_ENTITY_TYPES` and `norm_name` merge ignore disjoint classes |

---

## 2. Declarative TBox Specification (`src/claire/ontology/`)

Phase 2 adds a declarative TBox registry in `src/claire/ontology/tbox.py`. It extends `src/claire/ontology/types.py` and `registry.py` while keeping backward-compatible `EntityType` and `RelationType` string values (`[proposal]`).

### 2.1 Class Taxonomy (`subClassOf` and `disjoint_with`)

Define each ontology class with a frozen dataclass `ClassDef`:

```python
@dataclass(frozen=True)
class ClassDef:
    name: str
    parent: str | None                 # subClassOf target; None for root Thing
    is_abstract: bool = False          # LLM extractors cannot assign abstract roots directly
    is_generic: bool = False           # replaces hardcoded GENERIC_ENTITY_TYPES
    disjoint_with: frozenset[str] = frozenset()
    description: str = ""
```

Class lattice rules `[proposal]`:

1. **Hierarchy (`subClassOf`)**:
   - `Thing` (`is_abstract=True`, `is_generic=True`): root class of all entities.
   - `Concept` (`parent="Thing"`, `is_generic=True`) and `Note` (`parent="Concept"`, `is_generic=True`): replace hardcoded `GENERIC_ENTITY_TYPES = {"Concept", "Note"}` in `src/claire/extract/resolver.py` (`EntityType`).
   - `Agent` (`is_abstract=True`, `parent="Thing"`): subclasses `Person`, `Org`.
   - `Work` (`is_abstract=True`, `parent="Thing"`): subclasses `Paper`, `Article`, `Repo`, `Model`, `Framework`, `Tool`.
   - `SoftwareArtifact` (`is_abstract=True`, `parent="Work"`): subclasses `Tool`, `Framework`, `Model`, `Repo`.
   - `Publication` (`is_abstract=True`, `parent="Work"`): subclasses `Paper`, `Article`.
   - `Event` (`parent="Thing"`): dated occurrences, releases, or historical events.
2. **Disjointness (`disjoint_with`)**:
   - `Agent` (`Person`, `Org`) sets `disjoint_with` against `SoftwareArtifact`, `Publication`, and `Event`.
   - `Event` sets `disjoint_with` against `Agent` and `SoftwareArtifact`.
   - Disjointness inherits downward through `subClassOf`. Because `Person` is an `Agent` and `Tool` is a `SoftwareArtifact`, `Person` and `Tool` are deterministically disjoint.
3. **Entity Resolution Compatibility (`resolver.py` update)**:
   - Replace `GENERIC_ENTITY_TYPES` in `src/claire/extract/resolver.py::is_type_compatible` with `tbox.are_classes_compatible(type1, type2, provisional=...)`:
     - Returns `True` when `type1 == type2`, one class is an ancestor of the other, or one class has `is_generic=True` without disjointness.
     - Returns `False` when the two classes are directly or transitively `disjoint_with`.
   - Update `resolver.py::passes_hard_invariants`: do NOT auto-merge two entities whose TBox classes are `disjoint_with`, even on exact `norm_name` matches. Route collisions to distinct entities or `pair_review` / `alias_correction`.
   - On compatible merges (such as `Concept` + `Tool`), refine the entity type to the specific subclass (`Tool`) and keep `prev_type` in `rollback_payload`.

### 2.2 Relation Taxonomy, Multi-Type Domain/Range, and Axioms

Define each ontology relation with a frozen dataclass `RelationDef`:

```python
@dataclass(frozen=True)
class RelationDef:
    name: str
    parent: str | None                       # subPropertyOf target
    domain_types: frozenset[str] | None      # None = any non-disjoint Thing
    range_types: frozenset[str] | None
    inverse_of: str | None = None
    symmetric: bool = False
    materialize_symmetry: bool = True        # False expands symmetric edges only at query time
    transitive: bool = False
    acyclic: bool = False
    exclusive_temporal: bool = False         # True flags overlapping active spans as contradictions
    disjoint_with: frozenset[str] = frozenset()
    description: str = ""
```

Seed relation specification (`[proposal]`):

| Relation | `subPropertyOf` | `domain_types` | `range_types` | Axioms |
| :--- | :--- | :--- | :--- | :--- |
| `related_to` | `None` | `Thing` | `Thing` | `symmetric=True`, `materialize_symmetry=False` |
| `authored_by` | `related_to` | `Work`, `Event` | `Agent` (`Person`, `Org`) | `acyclic=True`, `disjoint_with={part_of}` |
| `cites` | `related_to` | `Work`, `Concept` | `Work`, `Event`, `Concept` | `acyclic=False` (mutual citations allowed) |
| `part_of` | `related_to` | `Work`, `Org`, `Event`, `Concept` | `Work`, `Org`, `Event`, `Concept` | `transitive=True`, `acyclic=True`, `disjoint_with={authored_by, competes_with}` |
| `uses` | `related_to` | `Agent`, `Work`, `Event`, `Concept` | `Work`, `Concept` | `acyclic=True` |
| `implements` | `uses` | `SoftwareArtifact`, `Concept` | `Concept`, `Publication`, `Framework` | `acyclic=True` |
| `integrates_with` | `related_to` | `Work` | `Work` | `symmetric=True`, `materialize_symmetry=True`, `inverse_of="integrates_with"` |
| `alternative_to` | `related_to` | `Work`, `Concept` | `Work`, `Concept` | `symmetric=True`, `materialize_symmetry=True`, `inverse_of="alternative_to"` |
| `competes_with` | `related_to` | `Agent`, `Work` | `Agent`, `Work` | `symmetric=True`, `materialize_symmetry=True`, `inverse_of="competes_with"`, `disjoint_with={part_of}` |
| `improves` | `derived_from` | `Work`, `Concept` | `Work`, `Concept` | `acyclic=True` |
| `derived_from` | `related_to` | `Work`, `Concept`, `Event` | `Work`, `Concept`, `Event` | `transitive=True`, `acyclic=True` |

Key rules `[proposal]`:

1. **Sub-class expansion on domain and range**: `tbox.validate_relation(rel_type, source_type, target_type)` checks whether `source_type` is equal to or descends from any class in `domain_types`, and likewise for `range_types`.
2. **Provisional type compatibility**: Types matching `PROVISIONAL_TYPE_PATTERN` (`^[a-z][a-z0-9_]{1,47}$`) bypass domain/range rejection and set `provisional=True`. This preserves the escape hatch in `src/claire/ontology/registry.py`.
3. **Sealed `export_ontology_spec()` payload**: Extend `src/claire/ontology/registry.py::export_ontology_spec()` inside `ExtractionSpecResponse.ontology` (`C4` sealed) with `"classes"`, `"class_hierarchy"`, `"relation_axioms"`, and `"tbox_version"`. Include `materialize_symmetry` and `exclusive_temporal` inside `"relation_axioms"`.

---

## 3. Deterministic Rule Inference and Contradiction Detection

All inference rules in Phase 2 MUST run deterministically with zero LLM calls (`PRINCIPLES.md` `A2`). `[decision]`

### 3.1 Four Inference and Validation Rules

1. **Symmetry Completion (`RULE_SYMMETRY`)**:
   - Trigger: Any asserted relation `(u, R, v)` where `RelationDef[R].symmetric` and `RelationDef[R].materialize_symmetry` are both `True` (`alternative_to`, `competes_with`, `integrates_with`).
   - Action: Materialize `(v, R, u)` with `origin = 'rule_inferred'`, `rule_id = 'RULE_SYMMETRY'`, and confidence equal to the source proposition. Queries expand `related_to` (`materialize_symmetry=False`) only at read time when `directed=False`.
2. **Bounded Transitivity (`RULE_TRANSITIVE`)**:
   - Trigger: Any chain `(a, R, b)` and `(b, R, c)` where `RelationDef[R].transitive == True` (`part_of`, `derived_from`).
   - Bounds: Enforce `max_hops` (default `2`, cap `3`), skip self-loops (`a == c`), skip cycles in `a -> ... -> c`, and compute `conf(a, c) = round(min(conf_ab, conf_bc) * 0.85, 4)`.
   - Action: Materialize `(a, R, c)` with `origin = 'rule_inferred'`, `rule_id = 'RULE_TRANSITIVE_2HOP'`.
3. **Acyclicity DAG Check (`RULE_ACYCLIC`)**:
   - Trigger: Any write or candidate edge `(u, R, v)` where `RelationDef[R].acyclic == True` (`part_of`, `improves`, `derived_from`, `implements`, `authored_by`, `uses`). `cites` keeps `acyclic=False` so mutual citations between concurrent papers do not fail `extract_submit`.
   - Action: Before committing `(u, R, v)`, check reachability `v ->* u` over active edges in `R`'s acyclic family. Walk `R`, all `subPropertyOf` descendants of `R`, AND all `acyclic=True` ancestor super-relations of `R`. For example, `(A, uses, B)` plus `(B, implements, A)` triggers a cycle because `implements` `subPropertyOf` `uses`.
   - When `v ->* u` exists: reject new edge writes with `422 tbox_cycle_detected`, or tag legacy edges with `contradiction_group_id` during batch backfill.
4. **Contradiction Detection (`RULE_CONTRADICTION`)**:
   - **Asymmetric reciprocal conflict**: `(u, R, v)` and `(v, R, u)` both active when `R.acyclic == True` and `R.symmetric == False` (such as `part_of`, `uses`, and `implements` reciprocal pairs in Bundles 1 and 3).
   - **Disjoint relation conflict**: `(u, R1, v)` and `(u, R2, v)` both active when `R2 in R1.disjoint_with` (such as `part_of` and `competes_with`).
   - **Disjoint class domain/range conflict**: Endpoint entity type changed to a class outside `domain_types` or `range_types` of an existing relation.
   - **Temporal overlap conflict**: Two active propositions share `(kb_id, subject_entity_id, predicate)` where `RelationDef[predicate].exclusive_temporal == True` (or incompatible objects), and their canonical UTC half-open intervals `[valid_from, valid_to)` intersect (`max(start1, start2) < min(end1, end2)`).
   - Action: Assign a shared `contradiction_group_id` on conflicting propositions (`propositions.contradiction_group_id`). Surface conflicts in `/api/v1/kbs/{kb}/graph` and `/admin/graph` without deleting raw data (`A1`).

### 3.2 Execution Modes and Provenance Distinction

| Execution Mode | Where Triggered | Behavior |
| :--- | :--- | :--- |
| **Ingest / Commit Validation** | `src/claire/ingest/pipeline.py`, `src/claire/ingest/client_extraction.py::submit_client_extraction`, `src/claire/store/graph.py::GraphStore.add_edge` | Validate TBox domain/range, acyclicity, and temporal syntax before commit. Reject invalid `extract_submit` payloads with `422` (`tbox_domain_violation`, `tbox_cycle_detected`, `invalid_temporal_interval`). Materialize 1-hop `RULE_SYMMETRY` inferences (`symmetric and materialize_symmetry`) inside the commit transaction. |
| **Batch Backfill & Reconciliation** | `claire tbox-reconcile` CLI and post-migration worker | Scan existing KBs to materialize missing symmetric inverses, compute bounded 2-hop transitive propositions, and tag legacy cycles or contradictions with `contradiction_group_id`. |
| **Query & Path Traversal** | `src/claire/store/queries.py`, `src/claire/api/mcp_tools.py::graph_neighbors_impl`, `graph_path_impl`, `src/claire/api/v1/graph.py` | Support `include_inferred: bool = True`, `directed: bool = False`, and `as_of: str | None = None`. Distinguish `origin = 'asserted'` (solid line) from `origin = 'rule_inferred'` and `provisional = 1` (dashed line) per [`HOME_OVERVIEW_AND_CONTEXT_PANEL_DESIGN.md`](HOME_OVERVIEW_AND_CONTEXT_PANEL_DESIGN.md) (`A2`). |

---

## 4. First-Class Proposition Provenance and Temporal Validity Metadata

### 4.1 Resolving `entities.observations`, `relations.UNIQUE`, and `INSERT OR REPLACE` Cascade Hazards

Four baseline behaviors block provenance and temporal tracking `[code]`:

1. `entities.observations` stores a flat JSON `list[str]` (`15,161` strings across Bundles 1–3, zero provenance or date fields).
2. `relations` enforces `UNIQUE(kb_id, type, source_id, target_id)`, and `src/claire/store/db.py::upsert_relation` runs `INSERT OR IGNORE`. That drops `props`, `confidence`, and temporal bounds on duplicate triples.
3. **`INSERT OR REPLACE` Cascade Hazards on `entities` and `documents`**: In SQLite, `INSERT OR REPLACE` deletes the existing row before inserting, firing `ON DELETE CASCADE` on `propositions` and `ON DELETE SET NULL` on `proposition_evidence.document_id`!
   - **Mandatory Phase 2 Fix**: Migrate ALL three `INSERT OR REPLACE` paths touching `entities` or `documents` to `INSERT ... ON CONFLICT(id) DO UPDATE SET ...` BEFORE creating `propositions` or `proposition_evidence`:
     - `src/claire/store/db.py::upsert_entity` (writes `entities`).
     - `src/claire/store/db.py::insert_document` (writes `documents`).
     - `src/claire/ops/graph_bundle.py::import_graph_bundle` (writes `entities` and `documents`).

### 4.2 Proposition Model and Temporal Semantics

Phase 2 introduces normalized `propositions` and `proposition_evidence` tables in `claire.db` (Section 5.1) `[proposal]`:

- **Proposition (`propositions`)**: Represents either:
  - A **relation proposition** (`object_entity_id IS NOT NULL`, `predicate = <RelationType or provisional>`), optionally carrying `literal_text` (`fact`), OR
  - An **entity observation proposition** (`object_entity_id IS NULL`, `predicate = 'observation'`, `literal_text = <observation text>`).
- **Origin & Rule Attribution**:
  - `origin IN ('asserted', 'rule_inferred', 'cross_linked')`
  - `rule_id`: `NULL` for asserted facts, or `'RULE_SYMMETRY'`, `'RULE_TRANSITIVE_2HOP'`, etc., for deterministic inferences.
- **Canonical UTC Temporal Normalization and Half-Open Semantics**:
  - Normalize `valid_from`, `valid_to`, and `as_of` to canonical UTC instant strings (`YYYY-MM-DDTHH:MM:SSZ`) before comparison, hashing, and storage.
  - Normalize date-only `YYYY-MM-DD` strings to `YYYY-MM-DDT00:00:00Z`. Convert timezone-offset ISO-8601 strings to UTC `Z` format. Reject malformed timestamps or `valid_from > valid_to` with `422 invalid_temporal_interval`.
  - Evaluate intervals as half-open `[valid_from, valid_to)` where `NULL` denotes `-inf` (`valid_from`) or `+inf` (`valid_to`). An instant `t` matches when `(valid_from IS NULL OR valid_from <= t) AND (valid_to IS NULL OR t < valid_to)`.
  - `recorded_at REAL NOT NULL`: Unix epoch when the proposition entered `claire.db`.
  - `superseded_at REAL`: Unix epoch when a newer revision or retraction superseded this proposition (`NULL` = active).
- **Compatibility Projections**:
  - Keep `entities.observations` (JSON `list[str]`) and `relations` populated as materialized projections for legacy readers (`graph_json`, `node_detail`, FTS, and vector entity frames).
  - When multiple active propositions share `(kb_id, predicate, source_entity_id, object_entity_id)` with distinct spans or sources, `propositions` keeps every assertion and `relations` stores the active summary edge (`confidence = max(active confidences)`).

### 4.3 Reconciling `ClientExtractedRelation` and `decision.py::Provenance`

> **Revised 2026-12-11** ([`EXTRACTION_PATH_PARITY_DESIGN.md`](EXTRACTION_PATH_PARITY_DESIGN.md) Section 11.1, owner decision `PO1` (a)): the agent payload (`agent-extract-v2`) no longer has relation `fact`, `valid_at`, `invalid_at`, `valid_from`, `valid_to`, `evidence`, or entity `observation_metadata`. The agent schema is made from the API-path schema `ExtractionContent`. The propositions, `proposition_evidence`, and the temporal query features of this design stay; only the entry of these values through the agent payload is removed. If a later decision wants one of these fields, it goes into `ExtractionContent` for both paths.

1. **`ClientExtractedRelation` (`src/claire/ingest/client_extraction.py`)**:
   - `ClientExtractedRelation` defines `fact`, `valid_at`, `invalid_at`, and `evidence: list[ClientSourceSpan] | None = None` under `ConfigDict(extra="forbid", strict=True)` (`[code]`).
   - Phase 2 adds `valid_from: str | None = None` and `valid_to: str | None = None` alongside `valid_at` and `invalid_at` (and optional `observation_metadata` on `ClientExtractedEntity`). Reject payloads that supply conflicting values for `valid_at` and `valid_from` (`422 validation_error`, `C1`).
   - At `extract_submit`, compute `valid_from = normalize_utc_instant(valid_from or valid_at)` and `valid_to = normalize_utc_instant(valid_to or invalid_at)`. Validate ordering and write `fact`, normalized bounds, and `evidence` spans (`quote`, `start`, `end`) into `propositions` and `proposition_evidence`.
2. **`extract/decision.py::Provenance`**:
   - `src/claire/extract/decision.py::Provenance` continues to read `documents.meta["resolution_log"]` and `extractions.raw_response` for entity alias attribution (`ALIAS_CORRECTION_DESIGN.md`).
   - For entity observations and relation edges, `Provenance` reads `propositions` and `proposition_evidence`, falling back to `extractions.raw_response` only for legacy unmigrated rows.

---

## 5. Schema, Migration (`SCHEMA_VERSION = 65 -> 66`), and API/MCP Contracts

### 5.1 Exact DDL Changes (`claire.db` v66)

```sql
-- 1. First-class propositions (entity observations and typed relations)
CREATE TABLE IF NOT EXISTS propositions (
    id TEXT PRIMARY KEY,
    kb_id INTEGER NOT NULL DEFAULT 0 REFERENCES knowledge_bases(id) ON DELETE CASCADE,
    subject_entity_id TEXT NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
    predicate TEXT NOT NULL,                  -- RelationType | provisional | 'observation'
    object_entity_id TEXT REFERENCES entities(id) ON DELETE CASCADE,
    literal_text TEXT,                        -- observation text or relation fact
    origin TEXT NOT NULL CHECK (origin IN ('asserted', 'rule_inferred', 'cross_linked')),
    rule_id TEXT,                             -- NULL unless origin = 'rule_inferred'
    provisional INTEGER NOT NULL DEFAULT 0,
    confidence REAL NOT NULL DEFAULT 1.0 CHECK (confidence >= 0.0 AND confidence <= 1.0),
    valid_from TEXT,                          -- normalized UTC ISO-8601; NULL = unbounded
    valid_to TEXT,                            -- normalized UTC ISO-8601; NULL = unbounded
    recorded_at REAL NOT NULL,
    superseded_at REAL,
    contradiction_group_id TEXT
);
-- COALESCE-normalized unique index enforces idempotency even when nullable columns are NULL
CREATE UNIQUE INDEX IF NOT EXISTS idx_propositions_natural_key
    ON propositions(
        kb_id,
        subject_entity_id,
        predicate,
        COALESCE(object_entity_id, ''),
        COALESCE(literal_text, ''),
        COALESCE(valid_from, ''),
        COALESCE(valid_to, ''),
        origin
    );
CREATE INDEX IF NOT EXISTS idx_propositions_kb_subj
    ON propositions(kb_id, subject_entity_id, superseded_at);
CREATE INDEX IF NOT EXISTS idx_propositions_kb_obj
    ON propositions(kb_id, object_entity_id, superseded_at);
CREATE INDEX IF NOT EXISTS idx_propositions_kb_pred
    ON propositions(kb_id, predicate, origin);
CREATE INDEX IF NOT EXISTS idx_propositions_contradiction
    ON propositions(kb_id, contradiction_group_id)
    WHERE contradiction_group_id IS NOT NULL;

-- 2. Per-proposition source and span provenance
CREATE TABLE IF NOT EXISTS proposition_evidence (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    proposition_id TEXT NOT NULL REFERENCES propositions(id) ON DELETE CASCADE,
    kb_id INTEGER NOT NULL DEFAULT 0 REFERENCES knowledge_bases(id) ON DELETE CASCADE,
    document_id TEXT REFERENCES documents(id) ON DELETE SET NULL,
    extraction_id INTEGER REFERENCES extractions(id) ON DELETE SET NULL,
    quote TEXT,
    span_start INTEGER,
    span_end INTEGER,
    recorded_at REAL NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_proposition_evidence_dedup
    ON proposition_evidence(
        proposition_id,
        COALESCE(document_id, ''),
        COALESCE(extraction_id, -1),
        COALESCE(span_start, -1),
        COALESCE(span_end, -1),
        COALESCE(quote, '')
    );
CREATE INDEX IF NOT EXISTS idx_proposition_evidence_prop
    ON proposition_evidence(proposition_id);
CREATE INDEX IF NOT EXISTS idx_proposition_evidence_doc
    ON proposition_evidence(kb_id, document_id);

-- 3. Optional temporal/origin projection columns on relations for fast graph_json reads
ALTER TABLE relations ADD COLUMN origin TEXT NOT NULL DEFAULT 'asserted'
    CHECK (origin IN ('asserted', 'rule_inferred', 'cross_linked'));
ALTER TABLE relations ADD COLUMN rule_id TEXT;
ALTER TABLE relations ADD COLUMN valid_from TEXT;
ALTER TABLE relations ADD COLUMN valid_to TEXT;
ALTER TABLE relations ADD COLUMN recorded_at REAL;
ALTER TABLE relations ADD COLUMN superseded_at REAL;
```

`PRINCIPLES.md` `A4` compliance: `propositions` and `proposition_evidence` store canonical knowledge assertions and source spans. Zero telemetry or inference-timing metrics tables enter `claire.db`.

### 5.2 Idempotent Migration and Non-Destructive Backfill (`_migrate_v66_tbox_propositions`)

Following `PRINCIPLES.md` `A3`:

1. Create `propositions`, `proposition_evidence`, and all indexes (`idx_propositions_natural_key`, `idx_proposition_evidence_dedup`, and secondary indexes) using `IF NOT EXISTS`.
2. Check `PRAGMA table_info(relations)` and add `origin`, `rule_id`, `valid_from`, `valid_to`, `recorded_at`, and `superseded_at` only if absent.
3. **Deterministic IDs and `INSERT OR IGNORE`**: Derive each backfilled `propositions.id` deterministically as `"prop_" + sha256(key_text.encode("utf-8")).hexdigest()[:24]` over the canonical natural key `(kb_id, subject_entity_id, predicate, COALESCE(object_entity_id, ''), COALESCE(literal_text, ''), COALESCE(valid_from, ''), COALESCE(valid_to, ''), origin)` joined with `"\x1f"`.
4. **Orphan-Safe `relations` Backfill**:
   - Join `relations r` with `entities s ON s.id = r.source_id AND s.kb_id = r.kb_id` and `entities t ON t.id = r.target_id AND t.kb_id = r.kb_id` when running `INSERT OR IGNORE INTO propositions`. Skip and log any legacy orphan `relations` rows lacking valid `entities` endpoints so `PRAGMA foreign_keys = ON` never raises `sqlite3.IntegrityError`.
   - Map `subject_entity_id = r.source_id`, `predicate = r.type`, `object_entity_id = r.target_id`, `literal_text = json_extract(r.props, '$.fact')`, `origin = 'asserted'`, normalized `valid_from = COALESCE(r.valid_from, json_extract(r.props, '$.valid_at'))`, normalized `valid_to = COALESCE(r.valid_to, json_extract(r.props, '$.invalid_at'))`, and `recorded_at = COALESCE(r.created_at, unixepoch('now'))`.
   - For each `doc_id` in `r.sources` JSON array, verify `doc_id` exists in `documents(id)` (or set `NULL` if missing) and run `INSERT OR IGNORE INTO proposition_evidence` targeting `idx_proposition_evidence_dedup`.
5. **Non-Destructive `entities.observations` Backfill**: Backfill `entities.observations` JSON strings into `propositions` (`predicate = 'observation'`, `object_entity_id = NULL`, `literal_text = obs_text`, `origin = 'asserted'`) using deterministic `id` and `INSERT OR IGNORE`, keeping `entities.observations` intact.
6. **Zero-Duplicate Re-Runs**: Re-running `_migrate_v66_tbox_propositions`, `RULE_SYMMETRY`, or `RULE_TRANSITIVE` produces zero duplicate rows even when `object_entity_id`, `literal_text`, `valid_from`, or `valid_to` are `NULL`.

### 5.3 API v1, MCP, and `GRAPH_ENGINE` Contracts

1. **`src/claire/api/v1/schemas.py` (`C4` sealed `SealedModel` additions)**:
   - Extend `GraphRelationItem` with optional `origin: str | None = None`, `rule_id: str | None = None`, `inferred: bool = False`, `valid_from: str | None = None`, `valid_to: str | None = None`, and `contradiction_group_id: str | None = None`.
   - Define `PropositionEvidenceItem(SealedModel)` (`document_id: str | None = None`, `quote: str | None = None`, `span_start: int | None = None`, `span_end: int | None = None`) and `PropositionItem(SealedModel)` (`id: str`, `predicate: str`, `object_entity_id: str | None = None`, `literal_text: str | None = None`, `origin: str`, `rule_id: str | None = None`, `confidence: float`, `valid_from: str | None = None`, `valid_to: str | None = None`, `evidence: list[PropositionEvidenceItem] = Field(default_factory=list)`, `contradiction_group_id: str | None = None`).
   - Extend `EntityDetailResponse` with `propositions: list[PropositionItem] = Field(default_factory=list)`.
   - Extend `EntityRelationSummary` with `inferred: bool = False`, `valid_from: str | None = None`, and `valid_to: str | None = None` alongside existing fields (`id`, `name`, `type`, `relation`, `direction`, `provisional`).
   - Extend `GraphPathRelationItem` with `inferred: bool = False`, `rule_id: str | None = None`, `valid_from: str | None = None`, and `valid_to: str | None = None` alongside existing fields (`type`, `direction`).
   - Extend `GraphPathResponse` / `GET /api/v1/kbs/{kb}/graph/path` query parameters with `directed: bool = False`, `include_inferred: bool = True`, and `as_of: str | None = None`.
2. **`src/claire/store/queries.py` & `src/claire/api/mcp_tools.py`**:
   - `graph_json` includes `dashes: bool(r.provisional or r.origin == "rule_inferred")` and `origin` on edges. The UI renders solid lines for asserted facts and dashed lines for rule-inferred or provisional edges (`HOME_OVERVIEW_AND_CONTEXT_PANEL_DESIGN.md`).
   - `graph_neighbors_impl` and `graph_path_impl` support optional `directed`, `include_inferred`, and `as_of` filters while keeping default behavior backward-compatible.
3. **`src/claire/federation/knowledge/vocabulary.py` (`CLAIRE_CONTEXT_V3`)**:
   - Under `WIRE_CONTEXT_V3` (`/ns/v3`), extend `_RELATION_KEYS` to allow optional `"validFrom"`, `"validTo"`, and `"fact"` without altering `v1` or `v2` payloads.

---

## 6. Invariants and Staged Rollout Order

### 6.1 Mandatory Invariants

- **Invariant T1 (`entities` and `documents` Upsert Safety)**: `db.py::upsert_entity`, `db.py::insert_document`, and `graph_bundle.py::import_graph_bundle` MUST NOT run `INSERT OR REPLACE`. Each MUST use `ON CONFLICT(id) DO UPDATE SET` so `propositions` and `proposition_evidence.document_id` survive updates and imports.
- **Invariant T2 (Zero LLM in Inference)**: `src/claire/ontology/inference.py` MUST NOT import or invoke any LLM provider (`PRINCIPLES.md` `A2`).
- **Invariant T3 (Temporal Ordering)**: Every proposition with both `valid_from` and `valid_to` MUST satisfy `valid_from <= valid_to` after canonical UTC normalization; invalid intervals fail with `422 invalid_temporal_interval` (`C1`).
- **Invariant T4 (KB Isolation of Rules)**: Symmetry, transitivity, acyclicity, and contradiction detection MUST filter strictly by `kb_id` (base-worldview cross-KB inheritance stays deferred).

### 6.2 Staged Rollout Order

| Stage | Scope | Verification Gate |
| :--- | :--- | :--- |
| **`P2-1` TBox Registry & Resolver Upgrade** | `src/claire/ontology/tbox.py`, update `registry.py` & `export_ontology_spec()`, replace `GENERIC_ENTITY_TYPES` in `resolver.py` with `subClassOf` + `disjoint_with` | Unit tests for class/relation lattice, `disjoint_with` blocking exact `norm_name` collisions, and sealed `ExtractionSpecResponse` |
| **`P2-2` Safe Upserts & Schema `v66`** | Rewrite `db.py::upsert_entity`, `db.py::insert_document`, and `graph_bundle.py::import_graph_bundle` to `ON CONFLICT DO UPDATE`; `_migrate_v66_tbox_propositions` | Unit tests proving `propositions` and `proposition_evidence` survive updates; idempotent v65 -> v66 migration & orphan-safe backfill test |
| **`P2-3` Deterministic Rule Engine** | `src/claire/ontology/inference.py` (symmetry with `materialize_symmetry`, bounded transitivity, ancestor/descendant acyclicity DAG, contradiction checks), `GraphStore.add_edge` & `submit_client_extraction` hooks, `tbox-reconcile` CLI | Deterministic unit tests for symmetry completion, 2-hop transitivity, `implements`/`uses` cycle rejection, `cites` mutual permission, and contradiction tagging |
| **`P2-4` Proposition Provenance & Temporal API/MCP** | `ClientExtractedRelation` `valid_from`/`valid_to` reconciliation + UTC normalization, `queries.py` (`dashes`, `as_of`, `directed`), sealed `api/v1/schemas.py` & `mcp_tools.py` | Unit tests for multi-source temporal propositions, `valid_at`/`valid_from` conflict rejection, and directed/temporal `graph_path` |
| **`P2-5` Docs Sync & E2E** | Sync `docs/implementation/` (`SCHEMA_VERSIONING.md`, `EXTRACTION.md`, `GRAPH_ENGINE.md`, `API_AND_MCP_GUIDE.md`, `openapi.yaml`); Playwright/API E2E | `tests/test_docs_consistency.py`, full `scripts/ci.sh`, E2E proposition/inference/contradiction test |
