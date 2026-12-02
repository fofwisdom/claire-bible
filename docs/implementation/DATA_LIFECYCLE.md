# Data Lifecycle: Raw Artifacts, Purge, Tombstones, and Focus

Basis: 2026-12-02 (`337c0b39` working tree; initial `d15ae8e0`, 2026-11-16) · Design principles: [`DATA_LIFECYCLE_AND_PURGE_DESIGN.md`](../design/DATA_LIFECYCLE_AND_PURGE_DESIGN.md), [`ZSTD_COMPRESSION_MIGRATION_DESIGN.md`](../design/ZSTD_COMPRESSION_MIGRATION_DESIGN.md), [`FOCUS_STANDARDIZATION_AND_PURGE_DESIGN.md`](../design/FOCUS_STANDARDIZATION_AND_PURGE_DESIGN.md) · Commands: [`COMMANDS.md`](COMMANDS.md) §3.8 and §3.15 · Settings: [`ENVIRONMENT_VARIABLES.md`](ENVIRONMENT_VARIABLES.md)

This document tells how the code now stores raw source text, how it purges documents, how tombstones stop a purged document from coming back, and how it stores the focus of a document. It uses file paths and function names as anchors.

Evidence tags: **[code]** read in the source at the basis commit. **[decision]** set by the owner.

## 1. Raw artifact storage

Code: `src/claire/store/raw.py`.

- **[code] Location and name.** The extracted source text of a document is in `data/raw/artifacts/<doc_id>.txt.zst` (Zstandard). A legacy file `<doc_id>.txt.gz` (gzip) can still exist. `artifact_paths` returns the files that exist for one document (zero, one, or both).
- **[code] Write.** `save_artifact` compresses with level 3 by default, writes a temporary file `.tmp-<doc_id>-*.zst` in the same directory (`tempfile.mkstemp`), calls `flush` and `fsync`, replaces the target with `os.replace`, and syncs the directory (`_sync_dir`). Only after this does it delete the legacy `.txt.gz`. On an error it deletes the temporary file, and the old files stay.
- **[code] Read.** `load_artifact` reads `.txt.zst` first. It calls the one-shot `zstd.decompress`, which also reads a frame without a content size. If the `.txt.zst` file is damaged (`ZstdError`, `EOFError`, `OSError`, `ValueError`, `UnicodeDecodeError`), it logs a warning and reads the `.txt.gz`. If no file can be read, it returns `None`.
- **[code] Library.** The code uses `compression.zstd` of the Python standard library (Python 3.14 and later), not the `zstandard` package: that package has no wheel for Python 3.15. The bytes of a frame are the same as before (level 3, content size in the header, checksum), so files of the two libraries are readable by each other.
- **[code] Thread safety.** `_get_compressor` keeps one zstd compression context for each thread (`threading.local`), keyed by level and checksum flag. Threads never share one context. Each `zstd.decompress` call uses its own context.
- **[code] Delete.** `remove_artifact` deletes all files from `artifact_paths`. Document merge and the purge cascade use these helpers, so both formats are deleted.
- **[code] Migration.** `migrate_artifacts` converts `.txt.gz` files to `.txt.zst`. For each file it compares the SHA-256 of the gzip content with the SHA-256 of a zstd round trip. If they are different, it keeps the `.gz` and records an error. It syncs the directory every `batch_fsync_interval` files (100) and at the end. The CLI is `claire artifact-migrate` (dry run by default, `--apply` to change files, `--level`, `--stop-on-error`, `--json`). See [`COMMANDS.md`](COMMANDS.md) §3.15.
- **[code] No automatic pruning.** The module does not delete raw artifacts by age or size.
- **[code] Backups** copy the artifact files as normal files; the backup code does not filter by extension (see [`OPERATIONS.md`](OPERATIONS.md), section 백업과 복원).

## 2. Lifecycle policy

- **[code] Settings.** `CLAIRE_DATA_LIFECYCLE` (`purgeable` or `append-only`, default `purgeable`, other values are refused) and `CLAIRE_ALLOW_PURGE` (boolean, default true), in `src/claire/core/config.py`.
- **[code] Rule.** `Settings.is_purge_allowed` is true when the lifecycle is `purgeable` **or** `CLAIRE_ALLOW_PURGE` is true. Thus purge is blocked only when the lifecycle is `append-only` and `CLAIRE_ALLOW_PURGE` is false.
- **[code] Effect.** When purge is blocked, `claire purge` prints the policy and exits with code 1, and `POST /purge` and `POST /document/purge` return 403. `claire preflight` shows the lifecycle and whether purge is allowed.

## 3. Purge

### 3.1 Surfaces

- **[code] CLI.** `claire purge [<target>]` with `--doc-id`, `--token`, `--url`, `--canonical-url`, `--pattern`, `--reason` (default `manual_purge`), `--no-tombstone`, `--untombstone`, `--apply`, `--dry-run`, `--yes`, and `-t/--theme`. Without `--apply` it is a dry run. With `--apply` it shows the targets and asks for confirmation unless `--yes` is given; in a non-interactive shell without `--yes` it does not purge and prints the command with `--yes`. `--untombstone` removes tombstones instead of purging.
- **[code] HTTP.**
  - `POST /purge` and `POST /document/purge` (route table: namespace owner). The handler also requires the scope `owner`. The body has `target` (or `id`, `doc_id`), `dry_run`, `tombstone` (default true), and `reason` (default `web_purge`).
  - `POST /api/me/ingest-queue/{inbox_id}/cancel` (route table: `_any("owner", "none")`, handler requires `owner` scope and KB ownership or admin): takes `{dry_run, tombstone, force}`. Returns `403 purge_disabled_by_policy` when `tombstone` is true or the row has a `document_id` and `is_purge_allowed` is false; returns `409 item_currently_running` when a `received`/`error`/`failed` row matches an active job, or `409 cancel_already_queued` when `status == 'cancelling'`; deletes `received`/`error`/`failed` inbox rows atomically in `BEGIN IMMEDIATE` via `IngestQueueCoordinator.run_serialized_write` (optionally recording `purged_tombstones` and unlinking unreferenced files inside `data/raw`); enforces the active `documents` lease (`409 staged_claim_active` unless `force=true`) on `staged` rows; and runs read-only `estimate_document_purge_impact` on `dry_run=true` (including `will_queue`). On `dry_run=false` for document-backed `staged` / `done` / `error` rows, if active ingest jobs or pending `queue_ops` exist, it marks `raw_inbox.status='cancelling'` and queues `queue_ops/cancel_<inbox_id>.json` (`202 action="cancel_queued"`) for execution when active ingests become idle; otherwise it executes `purge_document_cascade(..., heal=False, vacuum=False)` immediately (`200`).
  - `POST /api/me/ingest-queue/jobs/{job_id}/cancel` (route table: `_any("owner", "none")`, handler requires `owner` scope and KB ownership or admin): validates `job_id`, checks `is_purge_allowed` when `tombstone=true`, returns `409 job_already_finished` if inactive, and writes `active_jobs/<job_id>.cancel.json` via `request_job_cancel` (`202`).
- **[code] Target resolution** uses `resolve_document_targets` (principle D1).
- **[code] Blast-radius estimation.** `estimate_document_purge_impact(conn, data_dir, target_ids, *, kb_id=None)` in `src/claire/store/db.py` runs read-only and returns `purged_count`, `target_documents`, `orphan_entities_count`, `shared_entities_count`, `orphan_relations_count`, `disk_files_count`, and `federation_objects_count`. `purge_document_cascade(..., dry_run=True)` returns these same impact fields alongside `disk_files`.

### 3.2 Cascade

`purge_document_cascade` in `src/claire/store/db.py` does these steps (SQLite connections in `db.py`, `auth_db.py`, `client_db.py`, and `accounts_routes/common.py` configure `DB_BUSY_TIMEOUT_MS = 30000` / `timeout=30.0`, and `db.py` provides `is_sqlite_locked_error` and `run_with_busy_retry` with jittered exponential backoff):

1. **[code]** Read the target documents (limited to the theme when a theme is given) and collect the files: all raw artifacts (`artifact_paths`), images `data/images/<doc_id>_*`, and attachments under `data/raw/attachments/<doc_id>/`. A dry run calls `_estimate_purge_impact_for_docs` (using `_sources_like_clause` SQL prefiltering before exact JSON filtering), stops here, and returns the counts.
2. **[code]** Precompute rollback outside write locks (`prepare_document_rollback_plan` in `src/claire/extract/decision.py`, when `not conn.in_transaction`): warms `Provenance` per KB, simulates reverse-order `MERGE` / `CREATE_NEW` rollbacks in memory (including `_has_later_type_change`), and calls `compute_entity_fts_body` before entering `BEGIN IMMEDIATE`. `upsert_entity` also runs `compute_entity_fts_body` before acquiring write locks and wraps standalone `commit=True` writes in `run_with_busy_retry`.
3. **[code]** Acquire `BEGIN IMMEDIATE` (via `run_with_busy_retry` when `not conn.in_transaction`) and run atomically:
   - Remove the graph contributions of the documents (`src/claire/store/db.py::rollback_document_graph_contributions(..., prune_orphans=(not heal), kb_id=kb_id, commit=False, provenance=..., precomputed_fts=...)`), using `_sources_like_clause` prefiltering for orphan pruning. `upsert_entity`, `rollback_resolution`, and `rollback_document_graph_contributions` accept `commit: bool = True`. Thus `conn.commit()` runs once at the end, and `conn.rollback()` undoes all changes on error. Before restoring `prev_type` on a `MERGE` rollback, `_has_later_type_change` checks later documents that merged into `target_entity_id`. If a later document recorded a non-empty `prev_type`, it keeps the newer `cand.type`.
   - `rollback_document_graph_contributions` and `src/claire/store/db.py::heal_graph` also call `src/claire/store/db.py::_cleanup_document_proposition_evidence` and `src/claire/store/db.py::_prune_invalidated_rule_inferred`. These helpers remove document evidence and prune orphaned `observation`, `cross_linked`, `RULE_SYMMETRY`, and `RULE_TRANSITIVE_*` propositions. Surviving shared and legacy observations stay intact.
   - Write tombstones unless disabled. Delete rows from `expand_queue`, `same_subject_shadow`, `refresh_queue`, `document_snapshots`, `extractions`, `proposals`, `raw_inbox`, and `documents`. Mark `permalinks` rows with `gone_at` instead of deleting them. Deleting `documents` and `extractions` fires `src/claire/store/db.py::PROPOSITION_EVIDENCE_DOCUMENT_DELETE_TRIGGER` and `src/claire/store/db.py::PROPOSITION_EVIDENCE_EXTRACTION_DELETE_TRIGGER` before `ON DELETE SET NULL`. Update `kb_contributions`, and retract published federation objects (`federation.retract_objects`). Queue-triggered purges pass `heal=False, vacuum=False`. Then `prune_orphans=True` removes orphan entities, FTS rows, embeddings, and dangling relations without a `VACUUM` lock.
3. **[code]** Delete the collected files and the attachment directories.
4. **[code]** Trigger CDN invalidation for the documents (`media.trigger_cdn_invalidation`; errors are ignored).
5. **[code]** When `heal=True`, run `heal_graph`: clean stale document references in entity and relation sources, remove dangling relations, ghost entities, and orphan embeddings, and rebuild the FTS index.
6. **[code]** When `vacuum=True`, run `PRAGMA wal_checkpoint(TRUNCATE)` and `VACUUM`. The report tells if `VACUUM` ran.

The HTTP handler also removes the active ingest matrix of each purged document (`purge_active_matrix`).

### 3.3 Tombstones

- **[code] Table.** `purged_tombstones` in the knowledge database: `id`, `kb_id`, `url`, `canonical_url`, `content_hash`, `reason`, `purged_at`. Indexes on `(kb_id, canonical_url)`, `(kb_id, content_hash)`, and a unique index on `(id, kb_id)`.
- **[code] Guard.** `is_tombstoned` returns true when the URL, canonical URL, or content hash matches a tombstone of the theme. The ingest pipeline (`src/claire/ingest/pipeline.py`) and link expansion (`already_ingested` in `src/claire/expand/links.py`, canonical URL only) call it and drop the document.
- **[code] Lifting.** `remove_tombstones` (CLI `claire purge --untombstone`) deletes tombstones so that the source can be ingested again.

### 3.4 Audit

- **[code]** `audit_residuals` counts tombstones and tombstone violations (a document that matches a tombstone by id, canonical URL, or content hash). With a pattern it also counts matches in documents, inbox, extractions, snapshots, entity and relation sources, raw artifact files, and images, and it reports free pages that `VACUUM` can recover. CLI: `claire audit [<target>] [--pattern ...]`; `claire doctor` shows the tombstone count. See [`COMMANDS.md`](COMMANDS.md) §3.8.

## 4. Focus of a document

- **[decision]** The only term is "focus" (초점). See [`GLOSSARY.md`](GLOSSARY.md).
- **[code] Storage.** The focus of a document is `documents.meta["focus"]`. `set_document_focus` writes or removes it and also removes the legacy key. `get_document_focus` reads it.
- **[code] Legacy data.** `_migrate` in `src/claire/store/db.py` copies a legacy meta key into `focus` when `focus` is empty and then removes the legacy key from all documents. It runs on every migration and is idempotent.
- **[decision] Seal (CT28).** The ingest focus is sealed. No entry point reads a focus: HTTP ingest, re-ingest, and regenerate, the feed and timeline item ingest, the syndication dispatch, Telegram, and the CLI. A `focus` or `default_focus` field is an unknown field and is ignored. Design: [`SHARED_KNOWLEDGE_BASES_AND_THEMES_DESIGN.md`](../design/SHARED_KNOWLEDGE_BASES_AND_THEMES_DESIGN.md) §13.7.
- **[code] Stored values.** `documents.meta["focus"]`, `themes.default_focus`, and `syndication_dispatches.applied_focus` stay as data. No code reads them: the render (`ensure_document_detail`) and the providers do not fall back to `doc.meta["focus"]`, and the document API, the reader, and the share page do not show it. The syndication dispatch removes `focus` from the copied meta.
- **[code] Telegram.** `parse_message_focus` and `parse_caption_composite` still separate the URL from the text after a separator (`|`, an empty line, a `[초점]`/`focus:` prefix, `--focus`), so that the URL is ingested. The bot ignores the text and replies once with `bot.focus.sealed`. The HTTP ingest routes use the same parser and ignore the text.
- **[code] Pipeline.** The focus parameters of `ingest`, `ensure_document_detail`, the prompts, and the providers stay without a caller until a later review. `tests/test_focus_seal.py` checks that no entry point gives a focus to the pipeline.
