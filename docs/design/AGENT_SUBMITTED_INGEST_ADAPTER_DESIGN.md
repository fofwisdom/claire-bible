# Agent-Submitted Ingest Adapter Plugins

- **Status**: Designed (Countermeasure 4 decisions `ASD1` to `ASD9` locked). Evolves `PL-D9` and `PL-D15` of [`INGEST_ADAPTER_PLUGIN_DESIGN.md`](INGEST_ADAPTER_PLUGIN_DESIGN.md) with `ORIGIN_SUBMITTED = "submitted"`.
- **Date**: 2027-01-01
- **Principles**: [`PRINCIPLES.md`](../PRINCIPLES.md) A1, A2, A4, B1, B2, B4, B5, C1, C2, C4, E1, F2
- **Related**: [`INGEST_ADAPTER_PLUGIN_DESIGN.md`](INGEST_ADAPTER_PLUGIN_DESIGN.md), [`AGENT_DRIVEN_EXTRACTION_AND_EMBEDDING_DESIGN.md`](AGENT_DRIVEN_EXTRACTION_AND_EMBEDDING_DESIGN.md) (`AED4-rev`, `AED9`), [`AGENT_CLIENT_COMMON_SPEC.md`](AGENT_CLIENT_COMMON_SPEC.md), [`DATA_STORE_LAYOUT_DESIGN.md`](DATA_STORE_LAYOUT_DESIGN.md) (`RD27`), [`ARTEX_DEFENSIVE_MAINTENANCE_DESIGN.md`](ARTEX_DEFENSIVE_MAINTENANCE_DESIGN.md) (§4 P1–P2), [`FETCHER_CONTRIBUTION_AND_ONPREMISE_NETWORK_DESIGN.md`](FETCHER_CONTRIBUTION_AND_ONPREMISE_NETWORK_DESIGN.md)

---

## 1. Context and Problem

Agent clients (`agent_client` over OAuth 2.1 and MCP) and the server extraction path share the same server-side fetch pipeline. When an agent calls `extract_stage(url=...)`, the server fetches and normalizes the target URL through `src/claire/ingest/pipeline.py::stage_raw`.

Because both paths use the same fetcher chain, agent plugins hit the same web ingestion failures as the server when a site hides its content behind outer `<frameset>` or `<iframe>` wrappers, layout tables, lazy-loaded placeholder image URLs, or custom JavaScript shells. For example, desktop post URLs on `blog.naver.com` return an outer shell with `<iframe id="mainFrame" src="/PostView.naver?...">` and only short title text, so generic static and browser fetchers fail with thin content.

Claire Bible addresses this failure class with four countermeasures:

1. **Countermeasure 1 (Generic lazy-load image promotion)**: Prefer high-resolution `http(s)` URLs from `data-lazy-src`, `data-src`, and `data-original` when `img[src]` is empty or a placeholder such as `?type=w80_blur`.
2. **Countermeasure 2 (Bounded frame fallback)**: Follow one same-origin primary `<iframe>` in static HTML when outer text is shorter than `MIN_CONTENT`, and inspect child frames in CDP rendering when the main frame lacks article text.
3. **Countermeasure 3 (Shipped project adapter)**: Provide `claire.naver_blog` under `plugins/ingest_adapter/` to normalize Naver Blog URLs and parse clean mobile SmartEditor markup.
4. **Countermeasure 4 (Agent-submitted ingest adapter workflow — this document)**: Give an authenticated agent client a safe, structured way to diagnose unserved web hosts and submit a scoped `ingest_adapter` plugin archive to the server.

Without Countermeasure 4, an agent client that hits an unsupported site has no valid recovery path. Previously, the agent could only stop and report failure to the user. Fetching the web page on the user workstation and calling `extract_stage(text=...)` as a substitute is forbidden for two reasons:

- **Source integrity (`PRINCIPLES.md` A1)**: Server-fetched raw text and canonical URL provenance must not be replaced by client-synthesized or manually pasted text.
- **Prompt-injection isolation (`AED9`)**: The top-level interactive coding agent holds local shell, file-edit, and browser tools. Opening untrusted external web pages directly inside the top-level agent exposes the user workstation to indirect prompt injection.

Countermeasure 4 solves both problems. The server returns prose-free structural DOM metadata on eligible fetch failures, and the agent writes and submits a strictly constrained `web_adapter` plugin archive that passes five defense-in-depth gates before the server loads it.

---

## 2. Locked Owner Decisions

| ID | Topic | Locked Decision | Reason |
| :--- | :--- | :--- | :--- |
| `ASD1` | Default submission permission | Set `agent_adapter_submission_policy` to `"members"` by default so authenticated members with `write` scope can submit adapter archives. Make the policy configurable on `/admin/plugins` among `"members"`, `"admin_only"`, and `"off"`. | Members who encounter broken sites during `extract_stage(url=...)` can contribute fixes without administrator shell access, while operators retain a single kill switch (`"admin_only"` or `"off"`). |
| `ASD2` | Prose-free failure inspection (`AED9`) | On eligible `extract_stage(url=...)` failures, return HTTP failure metadata and a prose-free `sanitized_dom_outline` inside `adapter_recovery`. Emit zero prose, text nodes, comments, attribute values, or query parameter values. | The agent sees the DOM skeleton (`<iframe>` paths, container classes, lazy-image attribute names, script markers) needed to write an `lxml` parser without opening untrusted URLs directly. |
| `ASD3` | Storage layout (`PL-D15` evolution and `A4`) | Store submission `.zip` archives under `<data_dir>/plugin_submissions/archives/` and workflow records in `<data_dir>/plugin_submissions/submissions.db`. Unpack approved active plugins into `<data_dir>/submitted_plugins/ingest_adapter/<plugin_id>/` under `ORIGIN_SUBMITTED = "submitted"`. | Keeps operational review data out of canonical `claire.db` (`A4`, `RD27`), preserves the read-only `/app/var/plugins:ro` mount (`PL-D15`), and requires zero `docker-compose.yml` volume changes (`E1`). |
| `ASD4` | Reserved publisher namespace | Require submitted plugins to use `SUBMITTED_PUBLISHER = "submitted"` (`submitted.<slug>`, where `<slug>` matches `^[a-z][a-z0-9_]*$`). Prohibit `claire.*` in submitted plugins and forbid ID collisions across origins. | Every operator, audit log, and discovery scan identifies agent-submitted code immediately by namespace and origin, with zero shadowing of shipped or operator-installed plugins. |
| `ASD5` | Policies in `server_settings["plugins"]` | Store `agent_adapter_submission_policy` (`"members"`), `auto_review_submitted_adapters` (`false`), and `auto_activate_reviewed_adapters` (`false`) in `server_settings["plugins"]`. Keep `auto_enable_new` strictly limited to host-dropped `var/plugins` plugins. | Separates trusted host-filesystem drops from network-submitted archives (`C1`) and defaults submitted code activation to explicit human approval (`PL-D6`). |
| `ASD6` | Five-gate defense-in-depth | Enforce Gates A (ZIP bounds), B (manifest and host scope), C (hardened AST allowlist), D (admin-key LLM security review via `ADMIN_ONLY_FEATURES` slot `"plugin_review"`), and E (isolated subprocess conformance). Import or execute zero submitted code before Gates A–D pass. | Prevents zip bombs, path traversal, arbitrary imports, reflection escapes, prompt injection, BYOK review spoofing, and secret leakage during validation (`B1`, `B2`, `B4`). |
| `ASD7` | Fail-closed auto-activation | Permit unattended activation only when both `auto_review_submitted_adapters` and `auto_activate_reviewed_adapters` are `true`, all nine fail-closed checks pass, and hourly auto-activations stay `<= 5`. Audit every transition in `auth.db`. | Ensures `ProviderUnavailableError`, medium/high/critical findings, host mismatch, or burst abuse always fails closed into human review (`C1`, `C2`). |
| `ASD8` | Public `/api/v1/*` and MCP parity (`B5`) | Expose deterministic `adapter_guide`, `adapter_submit`, `adapter_submission_list`, and `adapter_submission_get` across both `/api/v1/extraction/*` and `/mcp`. Keep `/api/admin/plugin-submissions*` in the admin WebUI BFF only. | Follows `PRINCIPLES.md` `B5` 1:1 parity for deterministic client extraction capabilities while excluding `admin`-only management routes from MCP. |
| `ASD9` | Digest-suffixed hot-reload | Import `ORIGIN_SUBMITTED` packages under `claire_plugins.ingest_adapter.<python_name>_<digest8>`. | Approving a new plugin or revision loads it into running worker processes within `REFRESH_SECONDS` without restarting containers. |

---

## 3. Three Plugin Origins and Namespace Rules (`PL-D9` and `PL-D15` Evolution)

`INGEST_ADAPTER_PLUGIN_DESIGN.md` defined two origins (`project` and `plugin_folder`). This design adds a third origin, `ORIGIN_SUBMITTED = "submitted"`, while keeping the boundaries of the first two origins intact.

| Origin constant | Container / host path | Publisher rule | Trust and verification basis | Eligible for `auto_enable_new` |
| :--- | :--- | :--- | :--- | :--- |
| `ORIGIN_PROJECT` (`"project"`) | `/app/plugins` (`plugins/` in checkout) | `claire.<slug>` only (`PROJECT_PUBLISHER`) | Shipped in the image and verified against `plugins/project.lock` + `importcheck`. | Initial store bootstrap only (`O7`). |
| `ORIGIN_PLUGIN_FOLDER` (`"plugin_folder"`) | `/app/var/plugins:ro` (`var/plugins/` on host) | Any valid publisher except `claire` and `submitted` | Dropped on the host by the server operator; read-only mount; `importcheck` + approved digest (`PL-D9`, `PL-D15`). | Yes, when `auto_enable_new` is `true` and non-overlapping. |
| `ORIGIN_SUBMITTED` (`"submitted"`) | `/app/data/submitted_plugins/ingest_adapter/<plugin_id>/` (`<data_dir>/submitted_plugins/...`) | `submitted.<slug>` only (`SUBMITTED_PUBLISHER`, `<slug>` matching `^[a-z][a-z0-9_]*$`) | Unpacked atomically only after 5-gate pipeline approval; re-checked by `submitted_guard` + `importcheck` + `approved_digest` on discovery. | Never (`auto_enable_new` ignores `ORIGIN_SUBMITTED`). |

Why `PL-D9` and `PL-D15` remain consistent:

1. **Origin stays determined by folder (`PL-D9`)**: Discovery scans `plugins/`, `var/plugins/`, and `<data_dir>/submitted_plugins/` separately. Each folder enforces its own publisher rule, and duplicate plugin IDs across any two folders mark the colliding entry `invalid` (zero shadowing).
2. **Operator plugin mount stays read-only (`PL-D15`)**: `/app/var/plugins:ro` remains outside `<data_dir>` and read-only to the container user. The server process never writes to `var/plugins/`. Approved submitted plugins live in a dedicated subdirectory of `<data_dir>` that only the submission approval transaction populates, and deployment needs no new bind mount in `docker-compose.yml` (`PRINCIPLES.md` `E1`).

---

## 4. Policies and Prose-Free Failure Inspection

### 4.1 Policies in `server_settings["plugins"]`

The `server_settings` row with key `"plugins"` (`src/claire/store/plugins.py::PluginRecords`) stores three submission policy fields alongside `auto_enable_new` and `records`:

| Key | Type and allowed values | Default | Behavior |
| :--- | :--- | :--- | :--- |
| `agent_adapter_submission_policy` | `"members"` \| `"admin_only"` \| `"off"` | `"members"` | Controls who can call `POST /api/v1/extraction/adapter-submissions` (`adapter_submit`). `"off"` refuses all callers (`403 submissions_disabled`). `"admin_only"` refuses non-admin accounts (`403 admin_only_submissions`). `"members"` allows authenticated accounts with `write` scope, capped at 10 submissions per account per hour (`429 rate_limited`). |
| `auto_review_submitted_adapters` | `bool` | `false` | When `true`, any submission that passes Gates A–C (`pending_review`) automatically schedules Gate D (and Gate E if Gate D approves) in the background using the server administrator provider key. |
| `auto_activate_reviewed_adapters` | `bool` | `false` | Evaluated only when `auto_review_submitted_adapters` is also `true`. Automatically approves and enables a reviewed submission only when every fail-closed condition in Section 6.2 passes. |

Legacy `server_settings["plugins"]` rows that lack these keys parse cleanly with the defaults above (`"members"`, `false`, `false`). Changing any of the three settings requires administrator authority and writes a `plugin.submission_policy` event to `auth.db`.

### 4.2 Failure URL Structural Inspection (`AED9` and `adapter_recovery`)

When `extract_stage(url=...)` fails on an eligible HTTP or HTTPS web target (for example, extracted body text shorter than `MIN_CONTENT` or structural HTML extraction failure, never when `BlockedAddressError` refuses a private or prohibited IP under `B2`), the server probes the URL once with `SafeHttpClient` (`timeout=10`, `max_size=2 MiB`, no CDP execution) through `src/claire/ingest/dom_outline.py::probe_sanitized_dom_outline` and attaches `adapter_recovery` to the failure detail.

`sanitized_dom_outline` contains only structural tokens:

- `tag_outline`: Compact indented DOM skeleton bounded by `max_depth = 6`, `max_children_per_node = 12`, and `max_chars = 4096`. Element `id` and `class` tokens are filtered by `^[A-Za-z0-9_-]{1,48}$` (at most 4 classes per element), `script`/`style`/`noscript`/`svg` subtrees are omitted, and consecutive identical sibling signatures collapse to `×N`.
- `iframes`: List of `{id, name, src_origin, src_path, query_keys}` records. Query parameter names are listed without values.
- `script_markers`: Sorted unique sanitized `<script>` `id` and `type` markers (for example, `__NEXT_DATA__`, `application/ld+json`).
- `meta_properties`: Sorted unique sanitized `<meta>` `property` and `name` keys without `@content` values.
- `has_tables`, `img_count`, and `lazy_img_attr_names` (such as `data-lazy-src`, `data-src`, `data-original`, `data-linkdata`).

Strict `AED9` invariant: `build_sanitized_dom_outline` emits **zero** text nodes, HTML comments, `<title>` strings, `@alt` text, `@data-*` payload values, `<script>` bodies, `<meta content>` strings, or query parameter values. Adversarial prompt-injection instructions hidden anywhere in a web page cannot reach the agent through `adapter_recovery`.

---

## 5. Five-Layer Defense-in-Depth Architecture

Submitted archives come from client agents over the network and must be treated as untrusted code. The server enforces five sequential security gates. Zero submitted Python code is imported or executed before Gates A through D pass, and Gate E runs solely in an isolated subprocess.

```mermaid
flowchart TD
    S0["Agent calls adapter_submit (ZIP archive + failed_url)"] --> GA["Gate A: ZIP Archive Limits and Path Safety (in-memory, zip_limits.py)"]
    GA -->|"Fail"| RS["Status: rejected_static (audited)"]
    GA -->|"Pass"| GB["Gate B: Manifest, Host Scope, Zero Permissions, Zero PL-D14 Overlap"]
    GB -->|"Fail"| RS
    GB -->|"Pass"| GC["Gate C: Hardened AST Allowlist, Reflection Denylist, Trojan Source Check"]
    GC -->|"Fail"| RS
    GC -->|"Pass"| PR["Status: pending_review (stored in submissions.db; zero code executed)"]
    PR -->|"Admin review or auto_review_submitted_adapters"| GD["Gate D: Admin-API LLM Security Review (slot: plugin_review, nonce-framed files)"]
    GD -->|"ProviderUnavailableError"| RE["Status: review_error (fail-closed)"]
    GD -->|"verdict != approve or prompt_injection_detected"| RH["Status: reviewed_reject or reviewed_needs_human (Gate E skipped)"]
    GD -->|"verdict == approve and prompt_injection_detected == false"| GE["Gate E: Isolated Subprocess Conformance (python -I, empty env, private net off, 10s)"]
    GE -->|"Fail"| RNH["Status: reviewed_needs_human (auto-activation blocked)"]
    GE -->|"Pass"| ACT["Manual Admin Digest Approval or 9-Check Fail-Closed Auto-Activation"]
    ACT --> LIVE["Atomic unpack to data/submitted_plugins/ + Digest-Suffixed Hot-Reload"]
```

### 5.1 Gate A — ZIP Archive Integrity and Resource Bounds

Implemented in `src/claire/plugin_host/submitted_guard.py::unpack_and_validate_zip`:

- **Format and byte caps**: Accepts `.zip` archives only; maximum `256 KB` (`262,144` bytes) compressed, maximum `1 MB` (`1,048,576` bytes) total decompressed, and at most `20` files.
- **Compression-ratio guard**: Decompresses each member through `src/claire/ingest/fetchers/zip_limits.py::read_zip_member_limited` to stop zip-bomb amplification in memory.
- **Layout and path hygiene**: Requires a single top-level directory `<plugin_id>/` containing at least `plugin.toml` and `__init__.py`. Rejects Unix symlinks (`(external_attr >> 16) & 0o170000 == 0o120000`), `..` traversal segments, backslashes, leading `/` or drive letters, and duplicate normalized paths.
- **Suffix allowlist**: Permits only `.toml`, `.py`, `.md`, `.html`, `.json`, and `.txt` files. Native shared objects, bytecode `.pyc`, shell scripts, and nested archives are rejected immediately.
- **Canonical digest**: Computes the `sha256:<hex>` folder digest in memory using the exact format of `src/claire/plugin_host/files.py::folder_digest`.

### 5.2 Gate B — Declarative Manifest and Host-Scope Confinement

Implemented in `src/claire/plugin_host/submitted_guard.py::validate_submitted_manifest`:

- **Identity and API level**: `manifest.id == plugin_id`, publisher `submitted` (`submitted.<slug>`), `type == "ingest_adapter"`, and `api == 1`.
- **Adapter kind confinement**: `manifest.provides` must be non-empty, and every entry must have `kind == "web_adapter"`. Top-level `kind == "fetcher"` is prohibited so a submitted plugin can never intercept whole protocols or bypass the core web fetcher chain.
- **Exact host scoping (`PL-D12`)**: Wildcard `"*"` is forbidden in both `provides.hosts` and `permissions.network`. `failed_url` must be a valid `http` or `https` URL whose host matches at least one declared `provides.hosts` pattern.
- **Zero elevated permissions or requirements**: Requires `permissions.private_network == false`, `permissions.network_modules == []`, `permissions.executables == []`, `permissions.providers == []`, `requires.distributions == []`, and `requires.executables == []`. Submitted adapters can make outbound requests only through `ctx.safe_get` (which enforces SSRF IP validation and declared host permissions).
- **Zero active overlap (`PL-D14`)**: Rejects any manifest whose `provides` hosts or entry names overlap an enabled plugin of another ID. A submitted plugin cannot hijack traffic from `claire.youtube`, `claire.naver_blog`, or any enabled operator plugin.

### 5.3 Gate C — Hardened Static AST Guard (`submitted_ast_guard`)

`src/claire/plugin_host/importcheck.py` uses a module denylist designed for operator-installed plugins and skips `tests/`. As noted in `ARTEX_DEFENSIVE_MAINTENANCE_DESIGN.md` §4 (P1), a module denylist alone does not block reflection or builtin escapes. Gate C (`src/claire/plugin_host/submitted_guard.py::check_submitted_source`) inspects **every** `.py` file in the archive (including `tests/`) with strict static rules:

- **File size limits**: At most `400` lines and `32 KB` (`32,768` bytes) per `.py` file so human and LLM reviewers can inspect the complete source without truncation.
- **Trojan Source defense**: Rejects bidirectional Unicode control characters `U+202A..U+202E` and `U+2066..U+2069` before AST parsing so visual token order always matches executed AST order.
- **Strict import allowlist**: Permits relative imports within the same plugin (`level > 0`) and absolute imports solely from: `claire.plugin_sdk`, `lxml`, `lxml.html`, `lxml.etree`, `lxml.html.builder`, `__future__`, `re`, `json`, `html`, `urllib.parse`, `datetime`, `dataclasses`, `typing`, `collections`, `math`, `itertools`, `functools`, `unicodedata`, `base64`, and `hashlib`. Bare `import urllib` and `urllib.request` are rejected.
- **Forbidden builtins and calls**: Blocks `eval`, `exec`, `compile`, `open`, `getattr`, `setattr`, `delattr`, `globals`, `locals`, `vars`, `dir`, `breakpoint`, `input`, `__import__`, and 3-argument dynamic class creation `type(name, bases, namespace)`.
- **Forbidden dunder attributes**: Blocks attribute access to `__import__`, `__builtins__`, `__subclasses__`, `__mro__`, `__bases__`, `__globals__`, `__code__`, `__class__`, `__dict__`, `__loader__`, and `__spec__` to prevent Python object-graph sandbox escapes.

### 5.4 Gate D — Administrator-API LLM Security Review (`ADMIN_ONLY_FEATURES` Slot `"plugin_review"`)

After Gates A–C pass, Gate D reviews the archive source code semantically using an LLM security reviewer:

- **Administrator credential boundary**: `"plugin_review"` is registered in `src/claire/accounts/provider_policy.py::ADMIN_ONLY_FEATURES`. Gate D resolves exclusively to the server administrator's configured `api-key` provider and never uses a member BYOK key or server-tier member context. A submitting member cannot steer Gate D toward a compromised key or custom model.
- **Nonce-framed untrusted inputs**: Every file in the archive is serialized inside a per-call random-nonce tag `<untrusted_plugin_file nonce="<hex>" path="...">...</untrusted_plugin_file>` with any literal closing tags escaped before framing (`AED9` Layer 2 pattern). The system prompt instructs the reviewer to treat all file contents strictly as untrusted data under audit and flag any embedded prompt-injection text.
- **Structured JSON verdict**:
  - `verdict`: `"approve"` | `"reject"` | `"needs_human"`
  - `risk_level`: `"low"` | `"medium"` | `"high"` | `"critical"`
  - `purpose_matches_hosts`: `bool` (confirms the code parses content for the declared hosts and `failed_url`, with no disguised exfiltration, infinite loops, or unrelated logic)
  - `prompt_injection_detected`: `bool`
  - `findings`: array of `{file, line, category, severity, explanation}`
  - `summary`: plain-text review summary stored for `/admin/plugins`.
- **Fail-closed behavior (`C2`)**: If the admin provider is unconfigured, unavailable (`ProviderUnavailableError`), times out, or returns invalid JSON, Gate D records `status = "review_error"` with a secret-scrubbed message and never auto-activates.

### 5.5 Gate E — Isolated Subprocess Conformance Check

Gate E (`src/claire/plugin_host/submitted_guard.py::run_isolated_conformance_subprocess`) runs only after Gate D produces `verdict == "approve"` and `prompt_injection_detected == false` (or during explicit administrator review):

- **Process and environment isolation**: Unpacks verified archive bytes into a temporary directory and runs `sys.executable -I` (isolated mode) with a stripped environment (`PATH=/usr/bin:/bin`, `PYTHONPATH=<app>/src`, `CLAIRE_ALLOW_PRIVATE_NETWORKS=0`, `PYTHONDONTWRITEBYTECODE=1`). Zero API keys, database paths, Vault secrets, or host environment variables exist in the child process.
- **Wall-clock deadline**: Enforces a hard `10 s` subprocess timeout.
- **Checks performed**: Imports the plugin entry, calls `register(ctx)` against `PluginContext`, verifies that registered entries match `[[provides]]` in `plugin.toml` (`PL-D11`), and runs offline `pytest` on `tests/test_*.py` if test files are included.

---

## 6. Submission Store, Fail-Closed Auto-Activation, and Audit Trail

### 6.1 Dedicated Submission Store (`submissions.db`)

Following `PRINCIPLES.md` `A4` and `DATA_STORE_LAYOUT_DESIGN.md` `RD27`, submission workflow state lives outside `claire.db`:

- **SQLite database**: `<data_dir>/plugin_submissions/submissions.db` (WAL mode, `adapter_submissions` table).
- **Immutable archives**: `<data_dir>/plugin_submissions/archives/<submission_id>.zip` (`submission_id` format `asub_<16hex>`).
- **Lifecycle states**: `rejected_static`, `pending_review`, `reviewing`, `review_error`, `reviewed_approve`, `reviewed_needs_human`, `reviewed_reject`, `approved_active`, `rejected_admin`, and `revoked`.

### 6.2 Fail-Closed Auto-Activation Conditions

When an operator explicitly enables both `auto_review_submitted_adapters = true` and `auto_activate_reviewed_adapters = true`, the server auto-activates a submission after Gate E **if and only if all nine conditions hold**:

1. Gates A, B, and C produced `0` static findings.
2. Gate D `verdict == "approve"`.
3. Gate D `risk_level == "low"`.
4. Gate D `purpose_matches_hosts == true`.
5. Gate D `prompt_injection_detected == false`.
6. Gate D `findings` contains zero items with severity `"medium"`, `"high"`, or `"critical"`.
7. Gate E passed (`passed == true`, registration matched `[[provides]]`, and any included offline tests passed).
8. A fresh manifest check confirms zero `PL-D14` host or entry-name overlap with currently enabled plugins.
9. Total auto-activations across the server in the trailing 60 minutes stay within the hourly cap (`<= 5` per hour).

If any condition is false, the submission stays inactive for human administrator review.

### 6.3 Atomic Activation and `auth.db` Audit Trail

Both manual administrator approval (`POST /api/admin/plugin-submissions/{id}/approve`) and fail-closed auto-activation execute `approve_submission`:

1. Verify `expected_digest == submission.digest` (`409 digest_mismatch` on mismatch) and refuse `rejected_static` or `revoked` rows.
2. Re-run Gates A–C and the `PL-D14` overlap check against the stored `.zip` archive.
3. Unpack verified files into a sibling staging folder under `<data_dir>/submitted_plugins/ingest_adapter/`, verify `folder_digest == expected_digest`, and atomically swap `<plugin_id>/` into place.
4. Enable `plugin_id` with `approved_digest` in `server_settings["plugins"]` (`store/plugins.py::switch`), mark `status = "approved_active"`, and invalidate `PluginRuntime`.

Every transition writes an audit record in `auth.db` (`admin_audit`): `plugin_submission.create`, `plugin_submission.review`, `plugin_submission.approve` (with `via = "admin"` or `via = "auto_review"` and `digest`), `plugin_submission.reject`, and `plugin.submission_policy`.

---

## 7. Public `/api/v1/*`, MCP Parity (`B5`), and Admin BFF

All agent-facing adapter recovery and submission operations are deterministic and maintain 1:1 parity between `/api/v1/extraction/*` and `/mcp` (`PRINCIPLES.md` `B5`):

| REST `/api/v1/*` Endpoint | MCP Tool | Scope | Deterministic Behavior |
| :--- | :--- | :--- | :--- |
| `GET /api/v1/extraction/adapter-guide` | `adapter_guide` | `readonly` | Returns `publisher_prefix` (`"submitted"`), manifest constraints, current `claire.plugin_sdk.__all__` exports, Gate A–C limits and allowlists, workflow steps, and minimal working example files. |
| `POST /api/v1/extraction/adapter-submissions` | `adapter_submit` | `write` | Validates policy, rate limit (`10/hour`), `failed_url`, and Gates A–C synchronously (zero LLM call in the request path; schedules async Gate D worker thread when `auto_review_submitted_adapters` is on). |
| `GET /api/v1/extraction/adapter-submissions` | `adapter_submission_list` | `readonly` | Lists submissions owned by the authenticated caller with status and digest metadata. |
| `GET /api/v1/extraction/adapter-submissions/{submission_id}` | `adapter_submission_get` | `readonly` | Returns submission status, static findings, review verdict/summary, and conformance report for a caller-owned submission (`404` if foreign or absent) so the agent knows when to retry `extract_stage(url=...)`. |
| `POST /api/v1/extraction/stage` | `extract_stage` | `write` | Stages raw source content; attaches prose-free `adapter_recovery` (`sanitized_dom_outline` + HTTP failure metadata) on eligible web fetch failures. |

Administrator review and lifecycle controls belong to the WebUI console BFF (`/admin/plugins`) and are excluded from `/api/v1/*` and MCP under `PRINCIPLES.md` `B5` exclusion rules (1) and (2):

- `GET /api/admin/plugin-submissions` — list submissions with filters for the `/admin/plugins` review queue.
- `GET /api/admin/plugin-submissions/{id}` — inspect full submission metadata, Gate D/E reports, and inert extracted file texts (`include_files = true`, rendered with `textContent` per `G2`).
- `POST /api/admin/plugin-submissions/{id}/review` — run or re-run Gate D and Gate E on demand.
- `POST /api/admin/plugin-submissions/{id}/approve` — approve pinned `expected_digest` and hot-load the adapter.
- `POST /api/admin/plugin-submissions/{id}/reject` — reject a submission with an audited administrator reason.

---

## 8. Hot-Reload via Digest-Suffixed Module Name (`ORIGIN_SUBMITTED`)

For `ORIGIN_PROJECT` and `ORIGIN_PLUGIN_FOLDER`, `src/claire/plugin_host/runtime.py::import_plugin` loads each plugin as `claire_plugins.ingest_adapter.<python_name>`. When files change in place on disk, `PluginRuntime` adds the plugin ID to `restart_needed` rather than re-importing over the active `sys.modules` entry.

For `ORIGIN_SUBMITTED`, requiring a container restart (`./cb-manuscript restart`) would break the agent recovery loop: an agent whose submission is approved (manually in `/admin/plugins` or via fail-closed auto-activation) could not immediately call `extract_stage(url=...)` to finish the user's ingestion job.

Because Gate C restricts `ORIGIN_SUBMITTED` plugins to pure Python modules with a pure stdlib + `lxml` + `claire.plugin_sdk` allowlist (zero C extensions, zero background threads, zero subprocesses), safe hot-reload is deterministic:

1. When `status.origin == ORIGIN_SUBMITTED`, `import_plugin` appends the first 8 hex characters of `status.digest` to the package name: `claire_plugins.ingest_adapter.<python_name>_<digest8>` (for example, `claire_plugins.ingest_adapter.submitted_example_blog_a1b2c3d4`).
2. Each distinct digest occupies its own isolated namespace in `sys.modules` without mutating any module object currently executing in another worker thread.
3. When `PluginRuntime._refresh()` observes a newly enabled `ORIGIN_SUBMITTED` plugin—or an updated `approved_digest` for an already loaded `ORIGIN_SUBMITTED` plugin—it imports and registers the new digest-suffixed package, swaps `self._loaded[status.id]` to the new `LoadedPlugin`, and rebuilds the active snapshot entries within `REFRESH_SECONDS` (`1.0 s`) across all long-running processes without flagging `restart_needed`.

---

## 9. Rejected Alternatives and Trade-Offs

| Rejected Alternative | Why Rejected |
| :--- | :--- |
| Let the agent fetch the failing URL locally and submit `extract_stage(text=...)` | Violates `PRINCIPLES.md` `A1` (replaces server-verified raw source provenance with unverified client text) and `AED9` (exposes the user's top-level agent with shell/file tools to raw untrusted web prose and prompt injection). |
| Return raw HTML snippets in `adapter_recovery` | Raw HTML text nodes, comments, and meta descriptions carry indirect prompt-injection payloads (`AED9`). Prose-free `sanitized_dom_outline` exposes DOM structure without untrusted prose. |
| Write approved submitted plugins into `var/plugins` (`ORIGIN_PLUGIN_FOLDER`) | `var/plugins` is mounted `:ro` in `docker-compose.yml` (`PL-D15`). Making it writable would weaken container isolation and mix operator-installed plugins (which may declare `executables` or `network_modules`) with network-submitted plugins. |
| Store submission archives and review reports inside `claire.db` | Violates `PRINCIPLES.md` `A4` and `RD27`. Operational archives, static lint outputs, and LLM security review logs are workflow diagnostics, not canonical knowledge graph records. |
| Rely on `importcheck.py` denylist alone without Gate C allowlist | `importcheck.py` checks only network and process imports for trusted plugins and allows `open`, `getattr`, `eval`, and dunder traversal (`ARTEX_DEFENSIVE_MAINTENANCE_DESIGN.md` §4 P1). Network-submitted code requires a strict import allowlist plus reflection and dunder blocking. |
| Run Gate D review using the submitter's BYOK key | A malicious member could register a key or endpoint behavior intended to influence review availability or cost accounting. Reviewing code that runs inside the server process is an administrative trust boundary (`ADMIN_ONLY_FEATURES` slot `"plugin_review"`). |
| Execute Gate E conformance check in-process or before Gate D | Importing a module runs top-level statements. Running Gate E inside the `api` process—or before Gate D screens for malicious logic—would expose server memory, environment variables, or database files during validation. |
| Allow `kind = "fetcher"`, wildcard `"*"` hosts, or overlapping hosts in submitted plugins | A top-level `fetcher`, `"*"` host, or overlapping host could intercept URLs for sites that already work across all accounts. Restricting submitted plugins to non-overlapping `web_adapter` entries scoped to `failed_url`'s host (`PL-D12`, `PL-D14`) confines blast radius to unserved domains. |
| Reuse `auto_enable_new` to auto-activate submitted plugins | `auto_enable_new` enables operator-dropped `var/plugins` folders without LLM review. Coupling it to network submissions would violate least surprise (`C1`) and bypass explicit submission governance. |
| Trade-off: Approved `ORIGIN_SUBMITTED` adapters run in-process during live web fetches | Running live `web_adapter` calls in-process keeps `ctx.safe_get` and `extract_html` fast and avoids per-URL subprocess overhead. The residual risk of in-process execution is bounded by Gates A–E, strict stdlib/`lxml`/`plugin_sdk` allowlisting, host-scoped `ctx.safe_get` SSRF enforcement, and `auth.db` auditability. Full out-of-process live adapter sandboxing remains a future option if broader plugin capabilities are ever permitted. |
