# Ingestion: router, fetchers, budgets, and media bundles

Basis: commit e4aa3d10 (2026-12-19; claire.db v95, client.db v26, auth.db v12) · Readers: agents that change how Claire fetches and prepares source text · Settings and their defaults: [`ENVIRONMENT_VARIABLES.md`](ENVIRONMENT_VARIABLES.md) · STT and VLM provider selection: [`PROVIDERS.md`](PROVIDERS.md) · Pipeline overview: [`PLAN.md`](PLAN.md) · Commands: [`COMMANDS.md`](COMMANDS.md)

This document tells what the ingestion code does now, from the input payload to the `Document` that goes to extraction. It uses file paths and function names as anchors, not line numbers.

- **[code]** fact read in the source at the basis commit
- **[measured]** value found by a run (the conditions are given)
- **[decision]** rule that the owner set
- **[unverified]** not examined

Design reasons: [`PDF_INGESTION_AND_ADAPTIVE_EFFORT_DESIGN.md`](../design/PDF_INGESTION_AND_ADAPTIVE_EFFORT_DESIGN.md), [`INITIAL_FULL_INGESTION_AND_EFFORT_DESIGN.md`](../design/INITIAL_FULL_INGESTION_AND_EFFORT_DESIGN.md), [`TABLE_INGESTION_DESIGN.md`](../design/TABLE_INGESTION_DESIGN.md), [`VIDEO_AUDIO_TRANSCRIPTION_AND_INGESTION_DESIGN.md`](../design/VIDEO_AUDIO_TRANSCRIPTION_AND_INGESTION_DESIGN.md), [`VIDEO_PRESENTATION_BUNDLE_INGESTION_DESIGN.md`](../design/VIDEO_PRESENTATION_BUNDLE_INGESTION_DESIGN.md), [`TELEGRAM_ATTACHMENT_LINK_COMPOSITE_INGESTION_DESIGN.md`](../design/TELEGRAM_ATTACHMENT_LINK_COMPOSITE_INGESTION_DESIGN.md), [`FETCHER_CONTRIBUTION_AND_ONPREMISE_NETWORK_DESIGN.md`](../design/FETCHER_CONTRIBUTION_AND_ONPREMISE_NETWORK_DESIGN.md).

---

## 1. Path from payload to document

1. The CLI, the Telegram bot, and the HTTP API call `IngestService.ingest` in `src/claire/ingest/service.py`. The bot and the API also call `IngestService.ingest_composite` (§11). [code]
2. `pipeline.ingest` in `src/claire/ingest/pipeline.py` writes the payload to `raw_inbox` first, then calls the fetch function inside `bound_fetch_settings(settings)`. The default fetch function is `router.fetch`. [code]
3. `bound_fetch_settings` and `fetch_settings` in `src/claire/ingest/fetchers/base.py` give each fetcher the settings of the job (the theme owner account context). A fetcher reads settings through `fetch_settings(None, get_settings)`. It falls back to the global settings only outside a job. `attach_usage_hooks` adds budget hooks to STT and VLM providers in a member context. [code]
4. A fetch error stops the ingest. The `raw_inbox` row gets `status="error"` and the error text. Replay uses the same row. If a process stops before it updates a `raw_inbox` row from `status="received"`, `IngestService.recover_failed` calls `requeue_stale_received_inbox` in `src/claire/store/db.py` before `due_for_recovery`: rows with `received_at` older than `stale_received_sec` (default 1800 s) whose payload and `file_ref` are not in the active jobs from `get_active_jobs` (`src/claire/ingest/active.py`) change to `status="error"`, `error="interrupted_by_restart"`, and `next_retry_at=NULL` so automatic recovery retries them. [code]
5. For `pdf` and `odt` documents, `pipeline.ingest` calls `reconcile_pdf_metadata` before extraction (§6.4). [code]
6. Each ingest request selects its extraction mode (`extraction_mode` parameter of `IngestService.ingest`, `ingest_composite`, `refresh_document`, and `pipeline.ingest`; module `src/claire/ingest/extraction_mode.py`, design decision AED4-rev). With `"client"`, `pipeline.stage_raw` (`src/claire/ingest/pipeline.py`) stages the source with `full_content=True` into `documents` (`extraction_status='pending'`, `content_hash`, `raw_chars`) and `raw_inbox` (`status='staged'`) without calling a server LLM provider (`recover-loop` skips `'staged'` rows). An attached `agent_plugin` claims, reads, and submits the extraction via [`EXTRACTION.md`](EXTRACTION.md) §9. With `"provider"`, the server API extracts at once. [code]
   - The choices of an account (`available_extraction_modes`): `["provider", "client"]` when the account has an API (its key, the server tier, or the server providers; a registered key that the job cannot use counts as an API and fails with its policy error, C2), else `["client"]`. The first choice is the default mode of the account. [code]
   - Who selects: the web UI dialogs send the field `extraction_mode` (required, `400 invalid_extraction_mode`; [API_HTTP_CONTRACT.md](API_HTTP_CONTRACT.md)); the CLI has `--extraction-mode` and the Telegram bot the flags `--force-provider` and `--agent-plugin` (both in one message: no ingest); a caller without a choice (no CLI option or Telegram flag, the copy of a document, the refresh queue, a plugin session) gives `None`, which takes the default mode of the account. Re-ingest and regenerate extract with the API. [code]
   - A request with the OAuth 2.1 access token of an agent plugin never runs server HTTP ingest routes or the server API: `403 agent_plugin_provider_refused` on `/ingest*`, `/reingest*`, `/regenerate*`, and `/api/v1/kbs/personal/ingest*` regardless of `extraction_mode` (`_refuse_server_api_for_agent_plugin` in `src/claire/api/server.py`, `refuse_server_api_for_agent_plugin` in `src/claire/api/v1/_context.py`); a copy that an agent plugin requests goes to the queue, and agent plugins extract through MCP `extract_*` or `/api/client-extraction/*`. [code]
   - `raw_inbox.extraction_mode` (schema v45) keeps the mode of each request. `recover-loop`, `replay-failed`, and the manual retry (`IngestService.recover_failed` / `IngestService.retry_inbox` in `src/claire/ingest/service.py`) take the same mode; when `extraction_mode == "client"` and `row["document_id"]` already exists, recovery calls `IngestService._requeue_client_staged` to return the document to `pending` / `staged` without calling the server LLM provider. A row from before v45 (NULL) takes the default mode of the account. [code]
7. Otherwise `extract_resolve_store` calls `validate_extractable_content` first (§12), then selects the reasoning effort (§7), then calls the LLM. [code]

### 1.1 Running-job cancellation (Cancel-or-Compensate)

`src/claire/ingest/active.py` and `src/claire/ingest/pipeline.py` coordinate cross-process cancellation for active ingest jobs without overwriting worker progress updates: [code]

1. `active_job(..., inbox_id=...)` records `inbox_id` in `active_jobs/<job_id>.json`. `request_job_cancel(data_dir, job_id, *, tombstone=False, reason=...)` (called by `POST /api/me/job-queue/jobs/{job_id}/cancel`) validates `job_id` (`^[A-Za-z0-9_-]{1,64}$`), confirms the job is active, and atomically writes the sibling marker `active_jobs/<job_id>.cancel.json`. `get_active_jobs` reads this marker (`get_job_cancel_request`) to annotate `cancel_requested` and `cancel_tombstone` and prunes orphaned `.cancel.json` files. Worker `_save_job` calls never touch `.cancel.json`; on exit, `active_job` preserves `stage="cancelled"` and calls `clear_job_cancel_request`.
2. `_consume_cancel(data_dir, job)` checks `.cancel.json` at deterministic checkpoints in `_ingest_core`, `_complete_server_extraction`, and `extract_resolve_store` (`cancel_check`):
   - Before `fetch_fn` and before `_store_doc_attachments_or_report` / `insert_document`: `_cancel_before_document` deletes the `raw_inbox` row (and optionally writes `purged_tombstones`), setting `IngestReport.cancelled = True` (`error="cancelled_by_user"`) with zero document, entity, or relation writes.
   - Inside `_complete_server_extraction` and `extract_resolve_store` (before extraction, after LLM extraction before `before_store` / `log_extraction` / `ensure_document_detail`, at the start of each entity in the `resolve` loop, and before relation judgment / watch / expand): if cancelled during the resolve loop, `extract_resolve_store` flushes partial `decisions` to `documents.meta["resolution_log"]` before returning `"__cancelled__"`. Then `_compensate_cancelled_document` runs `purge_document_cascade(..., heal=False, vacuum=False)` (or `rollback_document_graph_contributions(..., prune_orphans=True)` when updating an existing document), clears `purge_active_matrix`, deletes the `raw_inbox` row, sets `stage="cancelled"`, and exits without marking `extracted` or `done`.

### 1.2 Queue coordinator (`JobQueueCoordinator`) and read-only queue inspection

`src/claire/ingest/queue_manager.py` and `src/claire/api/accounts_routes/job_queue.py` prevent SQLite write lock contention between background jobs and queue UI actions: [code]

1. `JobQueueCoordinator` (`get_queue_coordinator(data_dir)` / `reset_queue_coordinators()`) keeps a `threading.Lock` for serialized writes (`run_serialized_write` wrapping `dbm.run_with_busy_retry`), durable deferred purge descriptors under `data/queue_ops/cancel_<inbox_id>.json` and `data/queue_ops/purge_<job_id>.json`, and slot-capped FIFO retry and rendition queues (`enqueue_retry` / `enqueue_rendition_job`, capped at `_MAX_EXPENSIVE_JOBS = 4` concurrent jobs).
2. Priority 1 (deferred document cancel/purge and background document purge): when `POST /api/me/job-queue/{inbox_id}/cancel` targets a document-backed row (`staged` or `done` / `error` with `document_id`) while active jobs or pending `queue_ops` exist, it marks `raw_inbox.status='cancelling'` and calls `enqueue_cancel_purge(...)`, returning `202` (`action="cancel_queued"`). Background `POST /document/purge` (`background=true`) calls `enqueue_document_purge(...)` and returns `202` with `job_id`. The coordinator worker waits until `not has_active_jobs()` before running `purge_document_cascade`, deleting `raw_inbox` (for cancel ops), unlinking unreferenced `data/raw` files, and removing the op file. `ensure_recovery` recovers orphaned `status='cancelling'` rows or op files on inspection.
3. Priority 2 (slot-capped FIFO retries): `POST /api/me/job-queue/{inbox_id}/retry` marks `raw_inbox.status='received'` under `dbm.run_with_busy_retry` and enqueues via `enqueue_retry`. The coordinator holds new retries while any pending `cancel_ops` or `purge_ops` exist or `active_job_count() >= 4`, skips rows cancelled while waiting, and records scrubbed errors on unexpected exceptions.
4. Read-only `GET /api/me/job-queue`: uses `open_db(ctx, readonly=True)` (`src/claire/api/accounts_routes/common.py`) so queue polling does not wait on or trigger write transactions; `_resolve_document_metadata` opens a short `mode=rw` connection under `dbm.run_with_busy_retry` only when creating missing permalink tokens (falling back to `/?id=...` on lock), preserves exact `job_kind` (`ingest`, `rendition`, `reingest`, `regenerate`, `worldview_judgement`, `purge`), and displays `status='cancelling'` rows and queued purge ops at the top of `queued`.

### 1.3 Graph-only regeneration (`IngestService.regenerate_components`)

`src/claire/ingest/service.py::IngestService.regenerate_components` accepts `graph_only=True` and `reset_graph=True` ([`COMMANDS.md`](COMMANDS.md) §3.4, [`EXTRACTION.md`](EXTRACTION.md) §1.1): [code]

- When `graph_only=True`, it delegates to `src/claire/ingest/pipeline.py::extract_resolve_store(..., graph_only=True)`, which runs `provider.extract` for entities and relations while skipping `provider.summarize_document`, `ensure_document_detail` (`render_detail`), `start_contribution_revisions`, and `auto_contribute_document` (`src/claire/ingest/extraction_store.py`) (leaving stored summaries, `documents.detail`, `document_renditions`, and `summarize`/`render_detail` model lineage intact).
- With `reset_graph=True`, it previews counts via `src/claire/store/db.py::inspect_graph_reset_scope` on dry-run, and on `force=True` checkpoints the SQLite database (`src/claire/store/db.py::checkpoint_database`), snapshots preserved outbound bridges, runs `src/claire/store/db.py::reset_graph_only` (when `graph_only=True`), rebuilds extracted documents oldest-first (skipping `auto_expand` when `graph_only=True`), restores outbound bridges, and rebinds inbound bridges (`src/claire/store/layer_bridges.py::rebind_inbound_bridges_for_target_kb`). Per-document failures record `failed_count` and `errors` without stopping the remaining documents.

### 1.4 No write transaction across a provider call

SQLite has one writer, and a provider call can wait for a long time: the Gemini provider makes the calls of one credential one after the other with `CLAIRE_GEMINI_MIN_INTERVAL` between them (`GeminiProvider._throttle`), and it tries a call again after a 429 or 5xx answer. A connection that calls the provider with an open write transaction keeps each other writer of `claire.db` in `busy_timeout` for that time. Thus the code commits before each provider call: [code]

- `src/claire/ingest/pipeline.py::ensure_document_detail` commits the record of the 대표 정리본 (`document_renditions`) with the body, before the entity loop starts.
- The entity loop of `src/claire/ingest/extraction_store.py::apply_extraction` (commit mode `per_entity`, the mode of the API path) commits the observation propositions of each entity before the embedding and the judgement of the next entity.
- `apply_extraction` (`per_entity`) commits the writes after the last asserted relation (the items of the pair review, the symmetric edges, the contradiction tags) before the relation judgement (`judge_relationship`).
- `src/claire/collaboration/contributions.py::run_merge_job` and `_run_revision` commit the writes of `copy_document_files` before `build_graph_from_extraction`, and `build_graph_from_extraction` commits the observation propositions of each entity (also without `heartbeat`).
- `tests/test_provider_calls_without_write_lock.py` makes sure of this for the ingest, the merge job, and a revision: each call of the mock provider tries `BEGIN IMMEDIATE` on a second connection with no wait.

## 2. Router and registry

### 2.1 `router.fetch`

`fetch(payload, *, full_content=False)` in `src/claire/ingest/router.py`: [code]

1. If the payload does not start with `http://` or `https://`, `extract_shared_url` takes the last token when it is a URL ("title + link" share text). A URL in the middle of a note does not change the note.
2. `classify` gives the kind. `_clean_url` removes trailing text after the first URL token for URL kinds.
3. `registry.get_fetcher(payload)` returns the first registered `BaseFetcher` whose `can_handle` is true. If one matches, the router calls its `fetch`.
4. Else the router dispatches on the kind: `video`, `web` (`fetch_web`), else `text` (`fetch_text`). Site kinds come only from plugin entries (step 3). `claire.plugin_sdk.reroute` routes a resolved URL again, at most two levels.
5. `_call_fetcher` passes `full_content`. If the fetcher does not accept it (`TypeError`), the router calls it without the argument.

Local files: `router.fetch` has no local file route and does not look at the disk. A payload that names a local path or a `file://` URL becomes a text note with that text, from every network entry point (`POST /ingest`, `/api/v1/kbs/personal/ingest`, MCP `stage_source`, the Telegram bot, feeds, plugins through `reroute`). Only three fetch functions read a file: [code]

- `src/claire/ingest/router.py::local_file_fetcher`: `claire ingest` and the new-payload path of `claire reingest` give it to `pipeline.ingest` (`fetch_fn`, `inbox_kind="file"`) when `src/claire/ingest/router.py::local_file_path` finds a `file://` URL or an existing path in the payload that the operator typed.
- `src/claire/ingest/router.py::kept_file_fetcher`: `IngestService._ingest_now` uses it when `file_ref` is the payload (the Telegram file that `save_inbound_file` kept, and a replay of its row). It reads only a regular file inside `data_dir/raw` (`queue_manager._safe_raw_file_path`).
- `fetch_composite_components` parses the bytes of the kept attachment (§11).

A replay of a `raw_inbox` row with `kind="file"` and no kept file fails with `FetchError`: the server does not read a local path again. A refetch of a stored source (`IngestService.refresh_document`, the refetch of `IngestService.regenerate_components`) goes only to an http(s) URL (`src/claire/ingest/router.py::require_http_source`). [code]

### 2.2 `FetcherRegistry` and plugins

`src/claire/ingest/registry.py` keeps one module object, `registry`. Design: [`INGEST_ADAPTER_PLUGIN_DESIGN.md`](../design/INGEST_ADAPTER_PLUGIN_DESIGN.md). [code]

- An entry (`RegisteredEntry` in `src/claire/plugin_host/context.py`) has a kind (`fetcher` or `web_adapter`), a name, a priority, host patterns, a class, and a plugin id (`None` for a core entry). The entries come from `_core_entries()` and from the enabled plugins (`plugin_host.runtime`). Order: priority (higher first), then plugin id, then name.
- Host rules use exact patterns from `src/claire/ingest/hosts.py`: `example.com` matches only that host, `*.example.com` matches only its subdomains, `*` matches every host, and there is no substring match (`dropbox.com` is not an x.com host). The registry calls `can_handle` only for a URL whose host matches the entry. An exception from `can_handle` is "no match" and is logged with the entry.
- `classify(payload)` is the single classifier. The router and `classify_input` in `src/claire/telegram/bot.py` both call it. It returns the name of the first fetcher entry that takes the payload (the Naver Clip fetcher gives `naver_clip`), else `web` for a URL, else `text` (also for a local path or a `file://` URL, §2.1). A share link gives `share_link` (project plugin `claire.share_link`).
- `web_adapter_entries(url, domain_only)` returns web adapter entries whose hosts match. An entry with `*` is general and comes only when `domain_only` is false.
- The old drop-in loader (`load_plugins_from_dir`, `load_entrypoints`, `plugins/fetchers/`) and the decorators `register_fetcher` and `register_web_adapter` are removed.

Core entry: fetcher `video`, priority 80, hosts `*` (`can_handle` is `is_video_or_audio_url`), `src/claire/ingest/fetchers/video.py`. All site entries come from plugins. [code]

Project plugins (`plugins/ingest_adapter/<id>/`, enabled at the first start of the plugin store): [code]

| Plugin | Kind | Name | Priority | Hosts |
|---|---|---|---|---|
| `claire.law_go_kr` | web adapter | `law` | 20 | `law.go.kr`, `*.law.go.kr` |
| `claire.discourse` | web adapter | `discourse` | 30 | `*` (general, after the static fetch) |
| `claire.uttu` | web adapter | `uttu` | 35 | `uttu.merui.net`, `*.merui.net` |
| `claire.arte` | web adapter | `arte` | 36 | `arte.co.kr`, `*.arte.co.kr` (document from the page data only: series line, writer, date, reviewed work, article with image captions, keywords; no text of the site frame) |
| `claire.xcom` | fetcher | `xcom` | 90 | x.com, Twitter, and mirror hosts (calls only `api.fxtwitter.com`, `api.vxtwitter.com`) |
| `claire.hoyolab` | fetcher | `hoyowiki` | 120 | `hoyolab.com`, `*.hoyolab.com` (entry pages) |
| `claire.hoyolab` | fetcher | `hoyolab` | 115 | `hoyolab.com`, `*.hoyolab.com` (articles) |
| `claire.hoyolab` | web adapter | `hoyowiki` | 40 | `wiki.hoyolab.com`, `*.hoyolab.com` |
| `claire.hoyolab` | web adapter | `hoyolab` | 38 | `hoyolab.com`, `*.hoyolab.com` |
| `claire.naver_clip` | fetcher | `naver_clip` | 120 | Naver Clip hosts and `m.naver.com` (`/shorts` path); source type `video` |
| `claire.youtube` | fetcher | `youtube` | 90 | YouTube hosts; network modules `yt_dlp`, `youtube_transcript_api`; source type `youtube` (§2.2 source types) |
| `claire.share_link` | fetcher | `share_link` | 100 | `*`; `can_handle` takes `share.google` and hosts that start with `share.`; routes the destination again with `reroute` |
| `claire.kotra` | fetcher | `kotra` | 100 | `dream.kotra.or.kr` (`actionKotraShortUrl/*`, `actionIndReportDetail.do`, `actionKotraBoardDetail.do`, `actionKotraBoardDownDetail.do`; resolves KOTRA short URLs, downloads attached PDFs referenced by `data-atfilesn` JavaScript handlers, falls back to `actionPdfViewerPop.do`, extracts true title and publication date without site frame text) |
| `claire.vmware_explore` | fetcher | `vmware_explore` | 110 | `vmware.com`, `www.vmware.com` (`/explore/video/<digits>`); source type `video` |

#### Plugins [code]

- Source types (`src/claire/ingest/source_types.py`): core code branches only on `web`, `video`, `pdf`, `docx`, `odt`, `text`, `file`, `custom`, and on the frozen value `youtube` of stored documents (`LEGACY_MEDIA_SOURCE_TYPES`): the core treats it as media (`is_media_source_type`), and the audit hashes its body only (`BODY_ONLY_HASH_SOURCE_TYPES`). A new plugin that gives audio or video uses `video`.
- Folders: the project plugin folder `<app root>/plugins` (in Git; `plugins/project.lock` holds id, revision, and digest of each project plugin) and the plugin folder of the server administrator `CLAIRE_PLUGINS_DIR` (default `<app root>/var/plugins`). Each plugin is `<folder>/<type>/<id>/` with `plugin.toml`, where `<type>` is `ingest_adapter` (`PLUGIN_TYPES`). A folder name that starts with `_` or `.` never loads (`plugins/ingest_adapter/_template`). Static agent plugins (`plugins/antigravity/claire`, `plugins/claude/claire`, `plugins/codex/claire`, paired with a global `claire` MCP server configuration) live outside `plugins/` under `agent_plugins/`. Each client declares an `[adapter]` table in `agent_plugins/clients/<target>/client.toml` and exposes the unified `claire` + 3 subcommands (`ingest`, `regenerate`, `query`): `claire ingest`/`claire regenerate`/`claire query` on Antigravity (single router `skills/claire/SKILL.md` with at most 3 `suggestedPrompts`), `$claire ingest`/`$claire regenerate`/`$claire query` on Codex (`skills/claire/SKILL.md` + `agents/claire-extractor.toml` `sandbox_mode = "read-only"`), and `/claire:ingest`/`/claire:regenerate`/`/claire:query` on Claude (where `ingest` covers direct URL/file/note staging and pending-queue extraction, `regenerate` re-extracts from stored `raw_text`, and Claude delegates internally via a hidden `extract-runner` skill with `user-invocable: false`, `context: fork`, and a fixed `hooks/hooks.json` `PreToolUse` guard). `scripts/build_agent_marketplace.py` validates these conformance gates and GitHub Actions publishes the bundles (version in `agent_plugins/marketplace.toml`) to `fofwisdom/claire-agents` rather than loading them in the server runtime ([`AGENT_CLIENT_COMMON_SPEC.md`](../design/AGENT_CLIENT_COMMON_SPEC.md)).
- `src/claire/plugin_host/`: `manifest.py` (parser; unknown keys are errors), `files.py` (digest: SHA-256 of the sorted `sha256sum` lines, `PluginFileError`), `lock.py`, `importcheck.py` (AST: imports only `claire.plugin_sdk` from core, blocks `bible*` and `claire_bible*` imports, network modules only when `permissions.network_modules` names them, and process modules only with `permissions.executables`; `tests/` not checked), `discovery.py` (states and overlap groups, no import), `runtime.py` (loading of `ingest_adapter`), `service.py` (list, switch, delete record, audit), `cli.py`.
- Manifest `plugin.toml` (format version `manifest = 1`):
  - Fields: `id` (`<publisher>.<snake_case>`, two parts matching the folder name; Python name replaces `.` with `_`), `type` (`ingest_adapter`, matching `<type>`), `revision` (>= 1), `core_commit` (40 hex chars), `api` (`PLUGIN_API_LEVELS = (1,)`), `entry` (`<module>:<function>`), `license`, `maturity` (`experimental`, `stable`, `deprecated`), `maintainers`, `[text.en]` (required) and `[text.<locale>]` (`name`, `description`), `[[provides]]` (`kind` `fetcher` or `web_adapter`, `name` unique per kind, `priority`, `hosts`, `source_types`), `[permissions]` (`network`, `private_network`, `network_modules`, `executables`, `providers` `stt`/`vlm`), `[requires]` (`distributions`, `executables`). The console shows `[text.<locale>]`, else `[text.en]`.
- Version: plugin revision and core commit (`r<revision> @ <8 characters>`). `claire plugin lock` refuses a new digest without a revision above the lock of `HEAD`; a conformance test (`tests/test_plugin_host.py`, `claire plugin check`) fails when a project plugin differs from the lock or two project plugins overlap.
- States in check order: `invalid`, `unlocked`, `incompatible`, `missing_requirement`, `new`, `disabled`, `changed`, `overlap`, `failed`, `enabled`, or `removed` (when the folder is absent). `requires.distributions` holds distribution names; the check is that the distribution is installed.
- Overlap: two plugins overlap when entries of the same kind have the same name, or entries have a common host (`*` is no overlap). Only one plugin of an overlap group can be on; when two records are on, both get `overlap` and neither loads.
- Records: one `claire.db` `server_settings` row, key `plugins` (`src/claire/store/plugins.py`). When the row is absent and at least one valid project plugin exists, the first refresh or `claire migrate` writes it with `auto_enable_new: true` and an `enabled` record for each project plugin. Legacy rows without the `auto_enable_new` key parse as `false`. When `auto_enable_new` is `true`, refresh, `claire migrate`, and switching the option on automatically enable valid `new` `ingest_adapter` plugins that have no `overlap_group`. Plugins that are `disabled`, `changed`, or overlapping are not auto-enabled.
- `runtime().current()` gives a snapshot at most one second old (a switch in the same process reads again at once). An enabled plugin is imported once as `claire_plugins.ingest_adapter.<id with "." changed to "_">`. New code of a loaded plugin needs a restart (`restart_needed` in the report). A failure changes only the state of that plugin. The long-running processes (`api`, `bot`, `recover_loop`, `refresh_loop`, `expand_loop`) write `data/run/plugins_<process>.json`.
- `fetch_web` logs an exception of a web adapter with the plugin id and the entry, counts it in the process report, and continues with the next step.
- Console and API: `/admin/plugins` and `GET`/`PUT`/`DELETE /api/admin/plugins` (`src/claire/api/accounts_routes/plugins.py`; [`API_HTTP_CONTRACT.md`](API_HTTP_CONTRACT.md) §2.2). `/admin/plugins` organizes plugin types in tabs (`ingest_adapter`, `agent_plugin`, `ui_style`): ingest adapter runtime management, agent plugin marketplace bundles (`agent_plugins/` with built-in fallback when absent in containers), and UI style packs (reusing `#server-ui-style` and `PUT /api/admin/server/ui-style`). `PUT /api/admin/plugins` switches `auto_enable_new` on or off. Switching a plugin on needs the digest that the administrator saw, and `replace` must name exactly the enabled plugins of the overlap group. Plugin switching and `auto_enable_new` need only the administrator session (no step-up authentication). The CLI `claire plugin enable/disable/auto-enable` uses the same service and audit. The support bundle has `diagnostics/plugins.json`.
- Container: `/app` (src, `.venv`, `plugins`) belongs to `root`; the process user writes only `/app/data` and `/app/vault`. The plugin folder is the read-only mount of `CB_PLUGINS_DIR` at `/app/var/plugins`; `cb-manuscript` resolves it, refuses nesting with the data folder, the vault, the backups, and the project plugin folder, and backs it up (component `plugins`). [code] [measured: image build and `claire migrate` as uid 1000 on 2026-11-19]
- Discovery reads TOML and file hashes only and never imports code. A plugin imports only `claire.plugin_sdk` from the core; the core imports a plugin only in the state `enabled` (`plugin_host.runtime.import_plugin`). The project plugin folder holds only the publisher `claire` and plugins in the lock; the plugin folder refuses the publisher `claire` and the ids of project plugins (no shadowing).
- Audit (`auth.db` `admin_audit`): `plugin.enable` (with `via="auto"` when auto-enabled), `plugin.disable` (with `replaced_by` for a replaced plugin), `plugin.auto_enable_new`, `plugin.delete_record`, with `plugin_id`, `revision`, `core_commit`, `digest`, `origin`, and `via` (`console`, `cli`, or `auto`).
- `claire.plugin_sdk` (API level 1) is the surface for plugins; `tests/test_plugin_sdk_surface.py` keeps its snapshot. `claire.plugin_sdk.testing.load_plugin` loads a plugin for its tests without records.
- `ctx.http_client()` and `ctx.safe_get()` add the host list of `permissions.network` to the private network guard on each request and redirect hop. Without `permissions.private_network`, a plugin never reaches private addresses, whatever the server allows.
- Agent-submitted ingest adapters (`submitted.<slug>`, `src/claire/plugin_host/submissions.py`, `src/claire/plugin_host/submitted_guard.py`) are stored in `<data_dir>/plugin_submissions/submissions.db` and unpacked only after approval into `<data_dir>/submitted_plugins/ingest_adapter/<plugin_id>/`. Static checks (`unpack_and_validate_zip`, `validate_submitted_manifest`, `check_submitted_files`) run before storing a submission, and optional administrator review and isolated conformance checks (`review_submission`, `run_isolated_conformance_subprocess`) stay fail-closed.
- When `src/claire/ingest/fetchers/web.py::_fetch_static` finds thin text, it performs a single same-origin iframe follow-up and `render_html_cdp` falls back to the best non-ad http(s) child frame. `src/claire/ingest/dom_outline.py::probe_sanitized_dom_outline` builds a prose-free structural DOM outline with a bounded static client and re-raises `BlockedAddressError`.

### 2.3 Fetcher contract

`src/claire/ingest/fetchers/base.py`: [code]

- `BaseFetcher`: class methods `can_handle(url)` and `fetch(url, **kwargs) -> Document`. Built-in fetchers also give `name()`.
- `BaseWebAdapter`: class methods `name()` and `try_fetch(url, **kwargs) -> WebAdapterResult | None`. `None` passes control to the next step of the web chain.
- `WebAdapterResult` is a dataclass: `title`, `text`, `links`, `anchors`, `images`, `is_pdf`, `doc_type`, `parser_info`, `biblio`.
- `FetchError`: the message goes to the user and to `raw_inbox.error`.

`tests/test_fetcher_conformance.py` checks every registry entry against this contract and runs `can_handle` with the network blocked. [code]

## 3. Web fetch chain

`fetch_web(url, *, full_content=False)` in `src/claire/ingest/fetchers/web.py` tries these steps in sequence. A step result is usable when `_is_usable` is true: the text has at least `MIN_CONTENT` (300) characters and `validate_web_content` passes. If no step is usable, the longest text is kept for the error message and `FetchError` stops the ingest. [code]

1. Domain web adapters (`get_matching_web_adapters(url, domain_only=True)`).
2. `_fetch_static`: `SafeHttpClient.get` (§4), then by response type:
   - media response (`MediaResponseDetected`, media content type or disposition): `fetch_video` takes over;
   - ODT: `extract_odt_bytes`;
   - PDF (content type, disposition, `.pdf` path, or `%PDF-` bytes): `extract_pdf_bytes` (§5) and the parser fields in `parser_info`;
   - else HTML: `_extract_html`.
3. Other web adapters (adapters with no domain list, such as `discourse`).
4. `_fetch_scrapling`: `curl-cffi` (`stealth` extra) with a browser TLS fingerprint and headers (`impersonate="chrome"`), no browser. `_curl_get_guarded` follows redirects itself (at most `SCRAPLING_MAX_REDIRECTS`, 10): for each hop it checks all addresses of the host (§4) and pins curl to a checked address (`CURLOPT_RESOLVE`). The body stops at `MAX_RESPONSE_BYTES` decoded bytes, the whole fetch at `SCRAPLING_TIMEOUT_SECONDS` (30).
5. `_fetch_cdp`: `render_html_cdp` with the system Chromium (§10.3). A media URL does not go to this step. Caught exceptions in `src/claire/ingest/fetchers/web.py::render_html_cdp` and `src/claire/ingest/fetchers/web.py::_fetch_cdp` are logged at warning level instead of being swallowed silently.

A refusal of the private network guard (`BlockedAddressError`) in a step, also on a redirect hop or on the navigation of Chromium, stops the chain with that error; no later step tries the URL. Other errors of a step pass control to the next step. Each attempted step (`adapter:<name>` for domain and general web adapters, plus `static`, `scrapling` including HTTP status `>= 400` and exceptions, `cdp`, and `vlm`) records a prose-free entry `{"step", "outcome", "http_status", "reason"}` (`outcome` in `ok`, `http_error`, `thin`, `blocked`, `low_quality`, `error`, `skipped`; `reason` is restricted to `http <100-599>`, `blocked: <code>`, `low_quality: <code>`, `thin_content(len=<n>)`, or fixed/identifier codes such as `empty_content`, `empty_html`, `no_result`, `disabled`, `media_unsupported`, `timeout`, `ssl_error`, `dns_error`, `too_many_redirects`, `parse_error`, `fetch_error`, `content_guard_rejected`, or exception class name — any non-matching value becomes `null`). When `src/claire/ingest/fetchers/web.py::fetch_web` raises `src/claire/ingest/fetchers/base.py::FetchError`, it attaches `diagnostics` and includes a concise step summary in the error message. `src/claire/ingest/client_extraction.py::_build_adapter_recovery` propagates `failure_class` and `step_diagnostics` into `metadata.adapter_recovery` for both `src/claire/ingest/client_extraction.py::stage_source` (new URL) and `src/claire/ingest/client_extraction.py::restage_existing_source` (`document_id` with `refetch=True`). [code]
6. VLM step: when no text step is usable, the page has content images, and `enable_vlm_transcription` is on, `get_vision_provider(...).transcribe_images` adds the image text. `parser_info` records `vlm_transcribed`, `vlm_images_count`, `vlm_model`, `vlm_language`.

After a usable step, `fetch_web` decides `doc_type` (`odt`, `pdf`, or `web`), keeps or slices the text according to the configured budget (§7.1, default `0` = no truncation), and sets `meta` keys: `links` (at most 500), `link_anchors`, `fetch_via`, `effective_url`, `images`, `raw_truncated`, `appendix_truncated`, `references_truncated`, `orig_chars`, `raw_chars`, plus `parser_info`. The canonical URL comes from the URL after redirects. [code]

`_extract_html` removes `script`, `style`, `nav`, `header`, `footer` and some app-banner classes, collects at most 12 content images (`_collect_images`, no images inside tables), converts tables (§8.1), and returns the body text. [code]

`_extract_html` calls `graft_page_data_body` (`src/claire/ingest/fetchers/hydration.py`) first, for a page that has its article only in the page data of a web framework and draws it in the browser. The function puts one string of the page data at the start of `<body>`, so the links, the images, the tables, and the text of that string go through the same extraction. [code]

`page_data_roots` (`src/claire/ingest/fetchers/page_data.py`) reads these forms of page data: [code]

| Form | Frameworks |
|---|---|
| `<script type="application/json">` | Next.js Pages Router (`__NEXT_DATA__`), Angular (`ng-state`), Remix, others |
| `<script type="application/json" id="__NUXT_DATA__">` (devalue index form) | Nuxt 3 |
| `name = {...}`, `name = [...]`, `name = JSON.parse("...")` in an inline script (JSON or a JavaScript literal) | Apollo (`__APOLLO_STATE__`), Redux and Vuex (`__PRELOADED_STATE__`, `__INITIAL_STATE__`), Arc (`Fusion.globalContent`), the same pattern with other names |
| `name = (function(a, b){return {...}}(x, y))` | Nuxt 2 (`__NUXT__`) |
| `self.__next_f.push([1, "..."])` (React Server Components stream, text rows resolved) | Next.js App Router |
| `<script type="application/ld+json">`, only `articleBody` and `text` | schema.org data of each framework |

Not read: SvelteKit (`__sveltekit` call), Qwik (`qwik/json`), Astro (`astro-island` attributes), and Gatsby (`page-data.json` is a separate file). [code]

The body is the longest string that obeys all of these conditions: [code]

- its text has at least 300 characters and is not one unbroken ASCII run, JSON, a style sheet, or a script;
- its object, or the level directly above it, holds the page title (`og:title` or `<title>`; a value that is equal to the title, or that is at least 60% of it). A list is a level, so the items of a list below the titled object (related articles) are not the body.

When the DOM text shows this body (three 30-character probes), the page does not change. Else the body goes into the DOM, and the text of the site frame stays after it. A page data body below 300 characters and a body in many short blocks are not read. [code]

Run of 2026-12-07 on stored copies of 272 pages of 107 hosts (home pages and article pages): three pages changed, each got its article (`news.jtbc.co.kr` two articles from the App Router stream, 52 → 1,671 and 46 → 987 characters; `tech.kakao.com` from Nuxt 3, 198 → 2,956); no page took more than one second. `https://www.arte.co.kr/art/review/article/10005` (Pages Router): 1,083 characters (site frame only) before, 5,338 after (4,232 of article). The readers parsed real data of Nuxt 3 (`kream.co.kr`, 3.5 MB), Nuxt 2 (`kakaocorp.com`), Arc (`chosun.com`), `__PRELOADED_STATE__` (`wired.com`, `newyorker.com`), and `ng-state` (`angular.dev`); for Apollo only a test fixture. [measured]

### 3.1 Content guard

`validate_web_content(title, text)` in `src/claire/ingest/fetchers/guard.py` returns `(ok, reason)`. It rejects, by length-limited pattern checks: browser TLS error pages, bot challenges, short access-denied pages, short not-found pages, short login or paywall pages, text with less than 30% alphanumeric characters (from 300 characters), and short UI-shell or hashtag noise with low lexical diversity. The reason strings start with `blocked:` or `low_quality:`. [code]

## 4. Private network guard

`src/claire/ingest/fetchers/http.py`: [code]

- `check_ip_safety(ip_str, *, allow_private, allowlist, hostname) -> (is_safe, reason)` checks an IPv4-mapped IPv6 address (`::ffff:a.b.c.d`) as its IPv4 address:
  1. `STRICTLY_PROHIBITED_NETWORKS` are always refused, also when an allowlist entry matches: `169.254.0.0/16` (cloud metadata), `224.0.0.0/4`, `0.0.0.0/8`, `255.255.255.255/32`, `fe80::/10`, `ff00::/8`, `::/128`, and the metadata addresses `fd00:ec2::254` (AWS, IPv6) and `100.100.100.200` (Alibaba Cloud).
  2. An address or host name that matches the allowlist is accepted. An allowlist entry is a CIDR or IP, a host name, or a `*.domain` pattern.
  3. Loopback (`127.0.0.0/8`, `::1`) is refused also when `allow_private` is true: only an allowlist entry (step 2) permits it.
  4. Private addresses (`PRIVATE_NETWORKS`: RFC 1918, `100.64.0.0/10`, `fc00::/7`, and any address that Python marks private) are accepted only when `allow_private` is true.
  5. Other addresses are accepted.
- `check_url_safety(url, *, allow_private, allowlist)` accepts only `http` and `https`, resolves the host with `socket.getaddrinfo`, and checks every returned address with `check_ip_safety`. A refused address raises `BlockedAddressError` (a `FetchError`, `SSRF policy violation: …`).
- `PinnedTransport(address_check=..., resolver=...)` is the `httpx` transport of all guarded clients: at connect time it resolves the host one time, checks all addresses (`address_policy`, or the rule of the caller), and connects only to a checked address. TLS keeps the host name for SNI and the certificate check, and the `Host` header stays. So a second DNS answer (DNS rebinding) cannot change the address. It uses no proxy and no Unix socket.
- `read_limited(response, limit)` reads a streamed body and raises `ResponseTooLarge` when the decoded body is larger than `limit`, also without `Content-Length` (chunked). It decodes `gzip` and `deflate` in steps of `DECODE_STEP_BYTES` (64 KiB), so a compressed bomb cannot expand in one step; the guarded clients send `Accept-Encoding: gzip, deflate`, and another content coding is refused.
- `outbound_deadline(seconds)` sets a total deadline for the requests in its block: each connect, read, and write of `PinnedTransport` gets only the time that remains, and `read_limited` checks it after each chunk. A passed deadline raises `httpx.ReadTimeout` (`the total deadline of the request passed`).
- `guarded_client(**kwargs)` returns a `GuardedClient` (`httpx.Client`) with a `request` event hook that calls `check_url_safety` before each request (httpx calls it for each redirect hop too) and with `PinnedTransport`. A request without `stream` reads its body with `read_limited` (`max_body_bytes`, default `MAX_RESPONSE_BYTES` = 100 MiB) in a total deadline (`deadline_seconds`, default `OUTBOUND_DEADLINE_SECONDS` = 120); the body of a redirect answer has the same limit (`MAX_REDIRECT_BODY_BYTES` = 64 KiB). A streamed request has the deadline until the head arrives; the caller reads the body with `read_limited`. The policy (`allow_private_networks`, `private_network_allowlist`, comma-separated) comes from the fetch settings unless the caller gives it. `proxy` and `mounts` are refused.
- `SafeHttpClient(timeout=30.0, max_size=100 MiB, ..., deadline=120)` uses the same policy. `get(url)` checks the URL, then streams the request through `guarded_client` with `follow_redirects=True`, raises `MediaResponseDetected` for media responses before it reads the body, and raises `ResponseTooLarge` when the decoded body is larger than `max_size`. The whole `get` has the total deadline `deadline`.
- `run_outbound(fn, ...)` runs a blocking outbound fetch of an API route in its own thread pool of `OUTBOUND_FETCH_WORKERS` (8) threads, not in the default executor of the event loop. Users: the link preview (`POST /api/syndication/link-preview`, deadline 20 seconds), the feed poll and the feed discovery of the account routes, the media proxy, and MCP `extract_stage` URL and `document_id` `refetch=True` fetches (`src/claire/api/mcp_tools.py::build_mcp_app`; all other synchronous MCP tools offload via `asyncio.to_thread` so `sync_playwright()` in `src/claire/ingest/fetchers/web.py::render_html_cdp` never collides with the running asyncio event loop).
- Settings: `CLAIRE_ALLOW_PRIVATE_NETWORKS` (default off, boolean or 0/1) and `CLAIRE_PRIVATE_NETWORK_ALLOWLIST` (default empty) in `src/claire/core/config.py`.

Users of the guard: `_fetch_static`, `_fetch_scrapling`, and `render_html_cdp` in `web.py`; the project plugins through `ctx.http_client()` and `ctx.safe_get()`, which add the host list of the plugin (§2.2); the YouTube page requests, the share link resolver (project plugin `claire.share_link`), the page image download (`store/raw.py` `download_images`), and the Gemini VLM image download (through `guarded_client`); the feed fetcher in `src/claire/feeds/fetch.py` (`check_ip_safety` on each hop, `PinnedTransport`, `read_limited`, total deadline `TOTAL_DEADLINE_SECONDS` = 60) and the media proxy in `src/claire/federation/media_proxy.py` (`check_media_address` on each hop, `PinnedTransport` with the same rule, `read_limited`, total deadline `TOTAL_DEADLINE_SECONDS` = 300), with the same two settings; the WebFinger fallback of `federation/activity_intents.py` (`read_limited`). The VMware Explore presentation download checks its allowed host on each redirect hop in addition (§10.2). [code] A new fetcher that sends HTTP requests uses `guarded_client`, `SafeHttpClient`, or `check_ip_safety` on each hop.

Tests: `tests/test_http_security.py` (also the redirect hop checks) and `tests/test_outbound_http_guard.py` (DNS pinning, decoded limit, deadline, the outbound pool, the guard of the scrapling and Chromium steps). Tests that replace the network use the fixture `mock_guarded_client` in `tests/conftest.py`. [code]

## 5. PDF parsing

### 5.1 Parser tiers

`extract_pdf_stream(stream, url, fallback_title, engine)` in `src/claire/ingest/fetchers/pdf.py`; `extract_pdf_bytes` wraps it. [code]

| Tier | Engine | When |
|---|---|---|
| 1 | `extract_pdf_stream_pypdfium2` (PDFium through `pypdfium2`) | `CLAIRE_PDF_PARSER` is `default` or `pypdfium2` |
| fallback | `extract_pdf_stream_pypdf` | tier 1 returns an error that is not `encrypted…`. The result has `parser_fallback=True` and `parser_fallback_reason` |
| explicit | `extract_pdf_stream_pypdf` | `CLAIRE_PDF_PARSER=pypdf`. No fallback |

- There is no layout-analysis or vision tier for PDF text. Docling is removed from the dependencies. [code]
- `ops/cb_manuscript.py` `_check_pdf_parser` stops `cb-manuscript` preflight when `CLAIRE_PDF_PARSER` (or `pdf_parser` in `ingest_limits.json`) is `pypdf` or `docling`. [code]
- Both engines enforce a fail-closed extracted-character safety ceiling `MAX_PDF_EXTRACT_CHARS` (`100,000,000` characters) to block FlateDecode text bombs rather than truncating multi-thousand-page PDFs. Both take the title from PDF metadata, else from the first two text lines, else from `fallback_title`. Both collect at most 500 HTTP links (PDF link annotations and URLs in the text). pypdfium2 reads the link annotations of a page before the text links. `_drop_url_fragments` removes an address that text detection cut at a line wrap: a host without a dot (`https://www`) or the start of a longer address in the list. [code]
- `PdfExtractResult` is a 6-tuple `(title, text, links, anchors, error, images)` with more attributes: `parser_requested`, `parser_used`, `parser_fallback`, `parser_fallback_reason`, `encoding_flaw_detected`, `encoding_flaws`, `is_scanned`, `encoding_flaw_details`, `pdf_metadata`. [code]
- An empty text layer gives the error `empty PDF content`. `fetch_file` and the web chain then fail. There is no OCR. [code]

### 5.2 Encoding flaw detection

`detect_pdf_encoding_flaws(text, page_count, image_count)` runs after each successful extraction. It reports: empty text layer or image-only scan, low text density with images (`scanned_low_density`, less than 25 characters per page), replacement characters, private-use code points, `(cid:N)` tokens, control characters, mojibake, and separated Hangul jamo. The PDF fetchers copy the result to `meta`: `pdf_parser_requested`, `pdf_parser_used`, `pdf_parser_fallback`, `pdf_parser_fallback_reason`, `pdf_encoding_flaw_detected`, `pdf_encoding_flaws`, `pdf_is_scanned`, `pdf_metadata`. [code] The setting `pdf_detect_encoding_flaws` is not read by `pdf.py`; detection always runs. [code]

These keys go to `IngestReport` (CLI and Telegram summary), to the Telegram completion text in `src/claire/telegram/bot.py`, and to the reader badges. [code]

### 5.3 Appendix and references cut

`slice_pdf_text(text, limit, *, strategy, exclude_appendix, exclude_references)` finds the first heading of an appendix (`APPENDIX_PATTERNS`, English and Korean) and of references (`REFERENCES_PATTERNS`), cuts the text at the earlier one when enabled, then applies the budget with `slice_document_text`. An appendix match is not a heading when it follows a single line break after a line that ends with a lower-case letter, `,`, `;`, `(`, or a dash (`_continues_sentence`): that line is a wrapped body sentence such as "details are in / Appendix B. We want …". It returns `(text, is_truncated, appendix_truncated, references_truncated, orig_chars, raw_chars)`. `CLAIRE_PDF_EXCLUDE_APPENDIX` and `CLAIRE_PDF_EXCLUDE_REFERENCES` (both `False` by default, so full paper text is preserved unless enabled) control it. With `full_content`, neither cut is applied. Presentation PDFs never get the cuts (§10.2). [code]

### 5.4 ODT preference and local files

`fetch_file(path, *, full_content)` in `src/claire/ingest/fetchers/textfile.py` reads `.pdf`, `.odt`, `.docx`, `.html`, `.htm`, `.md`, `.txt`, `.markdown`, `.rst`, `.adoc`, `.asciidoc`, files with no suffix, and ODT bytes with another suffix. Other suffixes raise `FetchError("unsupported file type (M1): …")`. When a `.pdf` path has an `.odt` file with the same stem, the ODT is used and `meta.format_preference="odt_over_pdf"`. Only the operator CLI calls it (§2.1); it refuses a path that is not a regular file and a file larger than `MAX_STAGE_FILE_BYTES` (100 MiB) before it reads. [code]

ODT and DOCX members: `src/claire/ingest/fetchers/zip_limits.py::read_zip_member_limited` reads each ZIP member (`mimetype` up to 1 KiB, `meta.xml`, `content.xml`, and the DOCX XML parts up to `MAX_ZIP_XML_MEMBER_BYTES` = 128 MiB each) and aborts with `ValueError` when decompressed bytes exceed the limit or when compressed entries exceed `MAX_ZIP_COMPRESSION_RATIO` (`500:1`) past `10 MiB` (`_ZIP_RATIO_CHECK_MIN_BYTES`), also when the member header gives a false size (zip bomb). [code]

## 6. PDF metadata reconciliation and paper classification

`src/claire/extract/classifier.py`: [code]

- `classify_paper(doc, settings, *, provider)` calls `provider.classify_paper(doc, effort=pdf_classifier_effort)`. The provider is the job provider, or `get_lowest_effort_provider(settings)`, which returns `get_provider(settings, feature="classify")`: the configured provider for the `classify` feature. It does not compare providers by effort and does not fall back to another provider. `parse_effort_score` still exists and maps effort names and token numbers to scores.
- `reconcile_pdf_metadata(doc, settings, *, provider)`:
  1. classifies the document and gets `author` and `title` from the provider answer;
  2. uses `extract_author_heuristic` and, when `is_dtp_title(doc.title)`, `extract_title_heuristic` on the first page text when the provider gives none;
  3. replaces `doc.author` with the found author (`meta.author_reconciled`, `meta.meta_author_raw`), or removes a typesetter account name found by `is_dtp_typesetter_artifact` (`meta.author_rejected="dtp_typesetter_artifact"`);
  4. replaces a typesetting file name title (`meta.title_reconciled`, `meta.meta_title_raw`);
  5. writes `meta.paper_classification` (`is_paper`, `reason`, `extracted_author`, `extracted_title`, `raw_chars`).
- A provider policy error in this step does not stop `pipeline.ingest`. The extraction step reports the same error. [code]
- `doc_to_prompt` does not add an author line to the prompt. Title, URL, and source type are the prompt header. [code]

## 7. Text budgets and reasoning effort

### 7.1 Stored text budget (fetch time)

| Source | Budget for `raw_text` | Cut function |
|---|---|---|
| web page, x.com, YouTube | `raw_char_budget` (`0` = unlimited) | `slice_document_text` |
| PDF, ODT | `pdf_max_extract_chars` (`0` = unlimited) | `slice_pdf_text` (PDF), `slice_document_text` (ODT) |
| generic video, Naver Clip | `video_max_extract_chars` (`0` = unlimited) | `slice_document_text` |
| presentation PDF in a bundle | `pdf_max_extract_chars`, no appendix or references cut | `slice_pdf_text` |
| free text (`fetch_text`) | no cut | — |

With `full_content=True` (the default for ingestion), the budget is 0 (no cut) in `fetch_web`, `fetch_file`, `fetch_video`, and the presentation extract; when `full_content=False` is explicitly requested (such as `--standard` in the CLI or `full_content: false` in the HTTP API), the table above applies, and `0` (the default) still preserves the full source text without truncation unless an operator configures a positive budget. [code] The values above are the defaults. `data/ingest_limits.json` holds the current values and has priority over environment variables ([`ENVIRONMENT_VARIABLES.md`](ENVIRONMENT_VARIABLES.md)). [code]

### 7.2 Prompt budget (extraction time)

`doc_to_prompt(doc, *, full_content=False)` in `src/claire/extract/prompts.py` selects the limit: [code]

1. full content (`full_content` argument or `meta.full_content`): `0` (no truncation; full `doc.raw_text` is preserved);
2. merged document (`meta.extra_sources` present): `effective_merged_extract_char_budget` (`merged_extract_char_budget`, or `extract_char_budget * 2` when it is 0);
3. `pdf` or `odt`: `pdf_max_extract_chars` (`0` = unlimited);
4. else `extract_char_budget` (`0` = unlimited).

When `meta.content_components` has two or more parts and `limit > 0`, `_slice_component_content` first gives each part a reserve of `limit // max(3, number of parts)`, gives the rest to the longer parts, and keeps the original order; when `limit <= 0`, full content is kept. Else `slice_text` cuts the whole text when `limit > 0`. [code] `GeminiProvider.compose_presentation` also builds the prompt body through `doc_to_prompt`. [code]

### 7.3 Full-content default and prompt-based text-type filtering

- Default `full_content=True`: `IngestReport`, `pipeline.ingest`, `extract_resolve_store`, `_extract_resolve_store_impl`, `ensure_document_detail`, `IngestService.ingest`, `IngestService.ingest_composite`, `IngestService.refresh_document`, `retry_inbox`, `recover_failed`, HTTP `/ingest*` and `/reingest*`, API v1 `IngestRequest`/`IngestResponse`, CLI `ingest`/`reingest`, and new Telegram ingests all default `full_content` to `True`. [code]
- Explicit opt-out (`full_content=False`):
  - CLI: `claire ingest` and `claire reingest` default `full_content` to `True` (`--full`/`--full-content`/`--no-truncate` kept for backward compatibility) and support `--standard` (`--truncate`) to opt out to the stored budgets in §7.1, alongside `--effort/-e {none,minimal,low,medium,high,xhigh,max}`. [code]
  - HTTP API: `POST /ingest`, `POST /ingest-stream`, `POST /reingest`, `POST /reingest-stream`, and `/api/v1/kbs/personal/ingest` (`IngestRequest`) default `full_content` to `True` when omitted and forward an explicit `full_content: false` (or `no_truncate: false`) unconditionally so service defaults never override it. `POST /regenerate` and `POST /regenerate-stream` default `refetch_full` to `True` when `refetch` is true unless `refetch_full` is explicitly supplied in the body; `IngestService.regenerate_components` retains explicit `(refetch, refetch_full)` parameter semantics. [code]
  - Telegram: `_execute_ingest`, `on_document`, and `on_ingest` pass `full_content=True` for new ingests, while `parse_regenerate_flags` keeps `--refetch` and `--refetch-full` (`--full`, `--no-truncate`, `-R`) distinct for document regeneration. [code]
- `pipeline.ingest` passes `full_content` to the fetch function and sets `meta.full_content=True` (when `full_content` is true) and `meta.applied_effort`. [code]
- Prompt-based text-type filtering: because full-content ingestion preserves appendices, reference lists, and surrounding page text without Python-side truncation, extraction prompts (`extract_system_prompt`, `summarize_document_prompt` in `src/claire/extract/prompts.py`) and rendition templates (`non_body` and `appendix` slots with `no_raw_appendix` in `src/claire/extract/rendition_templates.py`) filter out non-body noise (bibliography/reference lists, acknowledgements/funding notices, author biographies, comment/navigation/boilerplate blocks, raw timestamp/log dumps, and raw appendix dumps) while retaining substantive findings. The detail prompt also tells the model not to write sections whose text a cut removed when a positive budget is configured (rule 13 of the detail prompt in `prompts.py`). [code]

### 7.4 Effort selection

In `extract_resolve_store` and `ensure_document_detail` (`src/claire/ingest/pipeline.py`): [code]

1. An explicit effort wins.
2. For `pdf` and `odt`: if `paper_classification.is_paper` is true and `raw_text` has at least `pdf_paper_threshold_chars` (15,000) characters, the effort is `pdf_paper_effort` (`high`). Else it is `pdf_default_effort`, or the provider effort when that is empty.
3. Other sources use the provider effort.

The selected value goes to `meta.applied_effort` and `IngestReport.effort`. [code]

## 8. Tables

### 8.1 Capture

`_format_html_tables_to_adoc` in `web.py` replaces each HTML `<table>` with an AsciiDoc table (`adoc_table`, `adoc_cell` in `src/claire/ingest/fetchers/adoc_text.py`). It removes media elements in cells (`img`, `svg`, `video`, `audio`, `iframe`, `canvas`, `picture`) and keeps their tail text. It keeps the `<caption>`. A table with no data rows is removed. [code] Claire writes no Markdown tables ([decision], RD24).

### 8.2 Budget exemption

`src/claire/extract/table_budget.py`: [code]

- `split_text_segments` finds AsciiDoc (`|===`), Markdown pipe, and raw HTML tables and returns prose and table segments in their original order.
- `slice_text_with_table_exemption_info(text, limit)` counts only prose against `limit`. It keeps every table in full, also after the prose budget is used.
- `slice_document_text(text, limit, strategy)`: `table-exemption` (default) uses the exemption; `strict` cuts at `limit`. `CLAIRE_SLICING_STRATEGY` selects the strategy.
- `has_tables` and `count_tables` serve the table selection below.

### 8.3 Prompts and reprocessing

- The extraction prompt has a `TABLES & DATA MATRICES` rule. The detail prompts keep tables and allow the removal of media in tables. [code]
- `documents_with_tables` in `src/claire/store/db.py` selects documents with tables in `raw_text` or `detail`. `claire reextract --tables`, `claire backfill-detail --tables`, `claire regenerate --tables`, and `claire reprocess --scope tables` use it ([`COMMANDS.md`](COMMANDS.md)). [code]

## 9. Video: publisher captions first, STT second

### 9.1 `fetch_video`

`fetch_video(url, *, full_content, preferred_languages, settings)` in `src/claire/ingest/fetchers/video.py`: [code]

1. `fetch_video` is the media service of the core; plugins call it as `claire.plugin_sdk.fetch_media`. A plugin can give `media_url` (the URL that yt-dlp reads); the document keeps `url`.
2. `resolve_video_target_url` finds a Brightcove embed, an HTML5 `<video>` source, or `og:video` in given HTML.
3. `yt-dlp` reads the metadata (`skip_download`) with `CLAIRE_YTDLP_EXTRACTOR_ARGS`. `acquire_caption` (§9.2) gets a publisher caption.
4. If no valid caption exists and `enable_video_transcription` is on: a cached media file (§9.4) or a `yt-dlp` audio download goes to the STT provider (`get_transcript_provider`) with the STT language of the server (`stt_language`, default `auto`). `stt_language_codes` in `gemini_stt.py` sends `language_codes` (hints of the Interactions API): for `auto` the preferred languages of the job in their order, for one tag that tag only. `ffmpeg` must exist (`find_ffmpeg_executable`), else `stt_error` is set.
5. The text has these blocks: play time, `[영상 챕터]`, `[영상 자막]` or `[영상 음성 전사 (STT)]`, `[영상 설명]`, `[태그]`. With no transcript, the caption block has a notice text.
6. Meta keys include `has_transcript`, `transcript_segments`, `transcript_source` (`manual_caption`, `automatic_caption`, or `stt`), `caption_status`, `caption_language`, `caption_format`, `caption_content_hash`, `caption_error`, `is_stt`, `stt_error`, `stt_truncated` (budget cut, or more than 120 seconds between the last segment and the end), `video_cached`, `video_cache_used`.

Guard and limits of `yt-dlp`: [code]

- `src/claire/ingest/fetchers/video.py::check_media_url` checks each URL before `yt-dlp` reads it (the media URL, the original URL of the retry, and each caption track URL in `captions._read_caption`) with `http.check_url_safety` and the private network policy of the job. A URL that is not http(s), or whose host resolves to a refused address, raises `FetchError`.
- `src/claire/ingest/fetchers/ytdlp_proxy.py::ytdlp_guarded_proxy` runs a temporary loopback HTTP and HTTPS `CONNECT` proxy bound to `127.0.0.1` with a per-invocation secret verified by `hmac.compare_digest`, validates every resolved address with `http.check_ip_safety` under the private network policy of the job, and connects directly to the validated IP address. `src/claire/ingest/fetchers/video.py::fetch_video`, `src/claire/laboratory/stt_hints.py::download_audio`, and `plugins/ingest_adapter/claire.youtube/adapter.py` set `opts["proxy"]` to this URL (exported to plugins through `claire.plugin_sdk`).
- The STT download takes `CLAIRE_VIDEO_MAX_DURATION_SEC` and `CLAIRE_VIDEO_MAX_DOWNLOAD_BYTES` (`_MediaDownloadLimits`): a play time above the limit or a live stream skips the download and sets `stt_error`; the `yt-dlp` options get `max_filesize`, a `match_filter` (play time, live stream, the address of each format URL), a progress hook that stops a download past the size limit, `noplaylist`, and `playlistend=1`. A refused download does not try the fallback format.

`is_video_or_audio_url` sends Brightcove, Vimeo, TikTok, Chzzk, Instagram reels, media file suffixes, and query values with media suffixes to the `video` fetcher. A local file path has no host, so the registry does not give it to the `video` fetcher, and `check_media_url` refuses a URL that is not http(s). [code]

YouTube has its own fetcher in the project plugin `claire.youtube` (`fetch_youtube`): `youtube-transcript-api` first, then `yt-dlp` captions, then STT. [code]

### 9.2 Captions

`src/claire/ingest/fetchers/captions.py`: [code]

- The order of a video: publisher (manual) captions, then automatic captions, each in the order of `effective_preferred_languages` (the preferred languages of the account of the job, [EXTRACTION.md](EXTRACTION.md) §2.3); a caption in another language is not a candidate; STT only when no valid caption exists. `accounts/provider_view.media_language_order` gives this order to `/admin/providers`, `/account/providers`, and `/support/pipeline`.
- `select_caption_candidates` normalizes language tags, matches the preferred languages exactly first and then by primary subtag, prefers manual captions to automatic captions, and prefers inline data, then HTTPS VTT, then HTTP VTT, then other tracks.
- `_read_caption` reads inline data or downloads the track with the `yt-dlp` session. `MAX_CAPTION_BYTES` is 32 MiB.
- `is_valid_speech_vtt` needs a `WEBVTT` header, timed cues, and text, and refuses thumbnail sprite tracks (`xywh`).
- If a preferred caption is advertised but every download fails, `acquire_caption` returns `download_failed` and `fetch_video` raises `FetchError`. Caption URLs are not stored in meta or errors.

### 9.3 STT providers

`get_transcript_provider` in `src/claire/extract/transcript/factory.py` returns `GeminiTranscriptProvider`, `MockTranscriptProvider`, or `UnavailableTranscriptProvider` (raises when the configured provider cannot run). A member context never falls back to the mock. Details: [`PROVIDERS.md`](PROVIDERS.md). [code]

`GeminiTranscriptProvider` in `src/claire/extract/transcript/gemini_stt.py`: [code]

- Model: the server administrator selects it on `/admin/providers` (`providers.json` `stt.model`). `src/claire/core/stt_models.py` has the list `STT_MODELS`: `gemini-transcribe-live-1` (the default model when `stt.model` is empty), `gemini-transcribe-1`, and `gemini-3.5-transcribe`. `effective_stt_model` raises `ValueError` for a value that is not in the list; `Settings.provider_unavailable_reason("stt")` then gives the cause, the status card shows STT as not ready, and the factory gives `UnavailableTranscriptProvider`. No other model is used in its place. `PATCH /providers` refuses a model that is not in the list (400).
- Client: `genai.Client` explicitly sets `http_options={"api_version": "v1beta"}` because `transcription_config` and the Live API are `v1beta` (`google-genai` >= 3 defaults to `v1`). `pyproject.toml` needs `google-genai>=3.9` (`uv.lock`: 3.9.0, released 2026-12-10).
- `gemini-transcribe-1` and `gemini-3.5-transcribe`: the audio file goes to the Files API, then one `interactions.create` with `transcription_config` (the same request for both models). Audio chunks of `min(video_chunk_duration_sec, 240)` seconds for `gemini-3.5-transcribe` (10K input tokens for each minute) with at least 62 seconds between chunk calls; `video_chunk_duration_sec` for `gemini-transcribe-1`. On HTTP 429 it reads `retryDelay` and tries again a limited number of times.
- `gemini-transcribe-live-1`: Live API (`client.aio.live.connect`, WebSocket). Audio chunks of `min(video_chunk_duration_sec, 540)` seconds, because Google closes a Live connection after 10 minutes. Each chunk is one connection: `pcm_of_audio` converts it with `ffmpeg` to 16-bit mono PCM at 16 kHz, and the provider sends frames of 100 ms (`audio/pcm;rate=16000`) at the speed of the audio, then `audio_stream_end`. At most `LIVE_CONCURRENT_SESSIONS` (3) connections run at the same time, so a video of 48 minutes takes approximately 16 minutes. Each final `server_content.input_transcription` is one segment, at its `start_offset`/`end_offset` when the API gives them (utterance timestamps, no word timestamps), else from the end of the last segment to the audio that was sent. A normal close (WebSocket code 1000) after the end of the stream ends the chunk; another close raises. A quota error (429, `RESOURCE_EXHAUSTED`) waits for the delay and starts the connection again, at most 5 times. The token use of each chunk (`usage_metadata`) goes to the budget hooks.
- `stt_custom_vocabulary`, else `DEFAULT_CUSTOM_VOCABULARY`, goes into the request (Live: at most 1,000 entries).
- Timestamps are rebased to the full audio.

### 9.4 Media cache

`src/claire/store/video_cache.py` keeps a downloaded media file in `data/cache/video/` when STT fails after the download, for `video_cache_ttl_sec` (default 259,200 s, three days). The next fetch of the same URL uses the cached file. A file smaller than 1 KiB is deleted. The cached file is deleted after a successful transcript or a failed STT on the cached file. `claire video-reprocess` uses the same path. [code]

## 10. VMware Explore presentation bundles

The project plugin `claire.vmware_explore` (`plugins/ingest_adapter/claire.vmware_explore/adapter.py`: discovery and download) and the core format service `src/claire/ingest/fetchers/presentation.py` (`extract_presentation`, `compose_video_presentations`). [code]

### 10.1 Discovery

- `vmware_explore_video_id(url)` accepts only `https://www.vmware.com/explore/video/<digits>` (also without `www`).
- `discover_presentations(url)` reads the static HTML first. `select_presentation_candidates` takes only HTTPS links inside a `.presentation-details` element that has a heading `Presentation PDF`, at most ten (`_MAX_PRESENTATIONS`).
- With no static candidate, it calls `render_html_cdp(url, click_tab_label="Presentation")`. Empty HTML gives `discovery_failed` / `render_failed`. With no candidate, `rendered_session_is_ready` decides between `absent` (the session detail rendered: the video ID, at least 100 characters, a heading, and two of `Details`, `Speakers`, `Share`) and `discovery_failed` / `session_not_ready`.
- `fetch_vmware_explore` raises `FetchError("presentation_pdf.discovery_failed: …")` for `discovery_failed`, before the media part. It downloads and extracts each candidate, then calls `fetch_media(url, media_url=<Brightcove player URL>)`, then `compose_video_presentations`. For `absent` it sets `meta.presentation_pdf={"status": "absent"}`.

### 10.2 Download and extraction

`download_presentation(candidate, settings)`: [code]

- HTTPS only, no user information in the URL, host in `_ALLOWED_PRESENTATION_HOSTS` (`static.rainfocus.com`).
- The network client of the plugin (`ctx.http_client()`) applies the private network guard and the host list of the plugin to each request; redirects are followed by hand, at most five, and each hop must pass the host rule again.
- The media type must be a PDF type, `Content-Length` and the streamed size must not exceed `presentation_pdf_max_bytes` (100 MiB), and the body must start with `%PDF-`.
- The stored public URL has no query and no fragment (`_redact_url`).
- Errors are `PresentationFetchError` with the status `invalid`, `download_failed`, `extract_failed`, or `bundle_incomplete_media`.

`extract_presentation(attachment, settings, *, full_content)` uses `extract_pdf_bytes` with `pdf_parser` and `slice_pdf_text` without the appendix and references cut. [code]

### 10.3 Rendering with active waiting

`render_html_cdp(url, *, wait_seconds=2.5, click_tab_label=None, interaction_timeout_seconds=12.0, post_click_wait_seconds=1.5)` in `web.py` uses `patchright` (`stealth` extra, alongside `curl-cffi`) with the system Chromium (`_system_chromium_executable`).

Network boundary of Chromium: [code]

- The URL gets `check_url_safety` before Chromium starts.
- Chromium has no network of its own: it sends every request to `_NO_NETWORK_PROXY` (`127.0.0.1:1`, nothing answers; `--proxy-bypass-list=<-loopback>`), with service workers blocked, WebRTC limited to the proxy, and DNS prefetch off.
- The route handler `_BrowserRequestGuard` (`context.route("**/*")` and `page.route("**/*")`) fetches each request of the page (navigation, frames, scripts, XHR, images) with `guarded_client` (§4) and gives the answer to Chromium with `route.fulfill`. It follows redirects itself, because Chromium does not give the request of a redirect hop to the route handler. Each answer has the limit `MAX_RESPONSE_BYTES`, all answers together `BROWSER_MAX_TOTAL_BYTES` (100 MiB), and all requests share the timeout of the rendering.
- A refused subresource or frame is aborted. A refused navigation of the main frame raises `BlockedAddressError` after the rendering.
- TLS is checked by the guarded client, so Chromium has no certificate flags. `--no-sandbox` stays: the `api` container runs with the default seccomp profile of Docker, which refuses the user namespaces of the Chromium sandbox (Playwright also adds this flag by default).
 With `click_tab_label`, after the first wait it looks for the `role=tab` element with that exact name. If the tab is not there yet, it waits for `state="attached"` for at most 4 seconds, then clicks it and waits `post_click_wait_seconds`. If the tab does not appear, it returns the DOM without a click, so that the caller can decide `absent`. A failed click or a render error returns an empty string. [code]

### 10.4 Composition and storage

- `compose_video_presentations(video_doc, presentations)` needs `has_transcript`; else it raises `bundle_incomplete_media`. It inserts one block per PDF after the transcript block: `---`, `[발표자료 PDF — <session code>]`, `출처: <public URL>`, text. [code]
- Meta: `presentation_pdf` (first item), `presentation_pdfs`, `content_components` (`transcript` and `presentation_pdf` spans with hashes and character counts), `extra_sources` (the PDF as `source_type="pdf"`), combined `orig_chars` and `raw_chars`. The binaries go to `Document.attachments` as `SourceAttachment` (`src/claire/ontology/base.py`), with `required=True`. [code]
- `pipeline.ingest` stores required attachments before the document write (`_store_required_doc_attachments` → `save_document_attachments` in `src/claire/store/raw.py`) at `data/raw/attachments/<document_id>/<kind>/<sha256>.pdf`. A failed store stops the ingest with `attachment_store_failed`. [code]
- `preserve_presentation_history` adds replaced PDF versions to `meta.presentation_history`. `_link_existing_presentation_documents` records an existing standalone PDF document in `presentation_document_ids` and does not delete or absorb it. [code]

## 11. Composite ingestion: Telegram file plus link

### 11.1 Caption parsing

`on_document` in `src/claire/telegram/bot.py` takes documents, native videos, and audio (`filters.Document.ALL | filters.VIDEO | filters.AUDIO`). `parse_caption_composite(caption, theme_mgr)` removes the theme tag (`parse_message_theme`) and the flags (`parse_regenerate_flags`), then takes the first URL (`router._URL_RE`) as the composite URL. The bot ignores the text before and after the URL, because the ingest focus is sealed ([`DATA_LIFECYCLE.md`](DATA_LIFECYCLE.md) §4). With no URL, the file is a single ingest. [code]

### 11.2 Service and composer

- `IngestService.ingest_composite(file_path, file_name, url, …)` writes a `raw_inbox` row with `kind="composite"`, `file_ref`, `file_name`, and a JSON payload (`url`, `attachment_name`, `effort`, `full_content`, `kb_id`). The replay of failed rows reads this payload. [code]
- `fetch_composite_components` in `src/claire/ingest/composite.py` reads the kept file and parses its bytes with `fetch_file_bytes` (no `.odt` sibling rule), and reads the URL with `router.fetch`. A missing file, a zero-byte file, an empty file text, a URL fetch error, or an empty URL text raises `FetchError`. Then the row gets `status="error"` and no document is written. [code]
- `compose_composite_document(file_doc, url_doc, file_name, …)` always uses the URL document as the primary document. [code]
  - Video or YouTube URL plus PDF: the PDF block follows the transcript; meta gets `presentation_pdf`, `presentation_pdfs`, and `content_components`.
  - Other URL plus PDF: the PDF block and `presentation_pdf` meta, no `content_components`.
  - Other file: an `[첨부 보조 자료 — <name>]` block.
  - Always: `extra_sources` (primary and file), `composite_ingest=True`, `composite_kind="attachment_with_link"`, combined counts and hash.
  - The PDF binary goes to `attachments` with `required=False`, so the pre-write store (§10.4) does not save it; the inbound copy from `save_inbound_file` stays. [code]
- The composed document goes to `IngestService.ingest(..., prefetched=composite_doc)`: one extraction for both sources. [code]
- A media file is not parsed by `fetch_file_bytes`, so an attached MP4 or audio file with a link in the caption fails in `fetch_composite_components`. [code]

## 12. Validation before extraction

`validate_extractable_content(doc)` in `pipeline.py`: [code]

- empty `raw_text` fails;
- a `video` or `youtube` document with `has_transcript=False`, no presentation, and non-empty `stt_error` fails regardless of description length (`video_stt_failed`);
- a `video` document with `has_transcript=False` and no presentation fails when the text without the notice, play time, and tag blocks is shorter than 250 characters (`video_transcript_missing`);
- `web` and `custom` documents must pass `validate_web_content`.

The failure text is `insufficient_content: …`. [code]

## 13. Tests

`tests/test_router.py`, `tests/test_registry.py`, `tests/test_fetcher_conformance.py`, `tests/test_http_security.py`, `tests/test_pdf_pypdfium2.py`, `tests/test_pdf_encoding_flaws.py`, `tests/test_pdf_appendix.py`, `tests/test_pdf_references_and_biblio.py`, `tests/test_pdf_author_reconciliation.py`, `tests/test_pdf_budget_and_effort.py`, `tests/test_initial_full_ingest_and_effort.py`, `tests/test_table_ingest_budget.py`, `tests/test_table_regenerate.py`, `tests/test_video_captions.py`, `tests/test_gemini_stt.py`, `tests/test_video_cache.py`, `tests/test_video_presentation.py`, `tests/test_composite_ingest.py`, `tests/test_recover_stale_received.py`. These test files exist at the basis commit; this document did not run them. [unverified]
