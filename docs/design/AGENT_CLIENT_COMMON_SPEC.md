# Agent Client Common Specification (`claire` Plugin, `agent_plugins/`)

- **Document Identifier**: `SPEC-AGENT-CLIENT-COMMON-20261122`
- **Status**: Active Specification (`fofwisdom/claire-agents`, version in `agent_plugins/marketplace.toml`) -> Implemented behavior in [`API_AND_MCP_GUIDE.md`](../implementation/API_AND_MCP_GUIDE.md) Section 3.4, [`EXTERNAL_ACCESS.md`](../implementation/EXTERNAL_ACCESS.md), [`EXTRACTION.md`](../implementation/EXTRACTION.md) Section 9, [`GLOSSARY.md`](../implementation/GLOSSARY.md), and [`INGESTION.md`](../implementation/INGESTION.md)
- **Date**: 2026-11-22 (updated 2026-11-25 for `v0.0.14` unified `claire` + subcommand UX, ChatGPT/Codex target, and revision-only `0.0.<n>` versioning; updated 2026-12-07 for `v0.0.16` 19-tool MCP alignment; updated 2026-12-09 for `v0.0.17` Codex plugin-only install, see [`CHATGPT_AGENT_CLIENT_DESIGN.md`](CHATGPT_AGENT_CLIENT_DESIGN.md) Section 3.1; `v0.0.18` Codex display name and brand icons, Section 3.2; `v0.0.19` Codex model name rule, Section 3.3; `v0.0.20` Silvercord link in the report after an ingest, and Claude working with an MCP server of any name, [`CLAUDE_AGENT_CLIENT_DESIGN.md`](CLAUDE_AGENT_CLIENT_DESIGN.md) Section 13; updated 2026-12-11 for `v0.0.21` extraction schema `agent-extract-v2`, made from the API-path schema, see [`EXTRACTION_PATH_PARITY_DESIGN.md`](EXTRACTION_PATH_PARITY_DESIGN.md) Section 11.1 `PO1`; updated 2026-12-11 for `v0.0.22` judgement answers with `agent-extract-v3`, the same design Section 9.3 `J-A`; updated 2026-12-17 for `v0.0.24` 1-source-1-document / no client-side pre-merge rule in `ingest` skill, `AGENTS.md` rules, and `extract_stage` contract; updated 2026-12-17 for `v0.0.25` blocking server HTTP ingest API calls, banning `extract_stage(text=...)` substitution for failed `extract_stage(url=...)` URLs, enforcing sequential per-KB extraction to prevent parallel judgement drift, and enforcing full API-path `render_detail_prompt` parity; updated 2026-12-17 for `v0.0.26` Claude plugin `displayName` ("Claire Bible") and 512x512 PNG brand icon, [`CLAUDE_AGENT_CLIENT_DESIGN.md`](CLAUDE_AGENT_CLIENT_DESIGN.md) Section 14; updated 2026-12-23 for `v0.0.27` `extract_spec` workflow/limit/lease/recovery unification, client template deduplication, `extract_release` tool, and same-account `force=True` lease takeover, [`AGENT_EXTRACTION_WORKFLOW_AND_LEASE_RECOVERY_DESIGN.md`](AGENT_EXTRACTION_WORKFLOW_AND_LEASE_RECOVERY_DESIGN.md))
- **Related Documents**:
  - [`CLAUDE_AGENT_CLIENT_DESIGN.md`](CLAUDE_AGENT_CLIENT_DESIGN.md) (empirical lessons `T1`–`T26` and owner decisions `CD1`–`CD4`)
  - [`CHATGPT_AGENT_CLIENT_DESIGN.md`](CHATGPT_AGENT_CLIENT_DESIGN.md) (Codex + ChatGPT web/desktop two-surface design, `v0.0.14`)
  - [`AGENT_DRIVEN_EXTRACTION_AND_EMBEDDING_DESIGN.md`](AGENT_DRIVEN_EXTRACTION_AND_EMBEDDING_DESIGN.md) (`AED1`–`AED11`, `AED3-rev`, 4-layer defense in Section 5.4)
  - [`MCP_SUPPORT.md`](MCP_SUPPORT.md) (19-tool `<domain>_<action>` server `"claire"`, Option A global registration)
  - [`PRINCIPLES.md`](../PRINCIPLES.md) (`A1`–`A4`, `B1`–`B4`, `C1`–`C5`, `G1`)
  - [`WORLDVIEW_ISOLATION_AND_CONTAMINATION_CONTROL_DESIGN.md`](WORLDVIEW_ISOLATION_AND_CONTAMINATION_CONTROL_DESIGN.md) (Phase 1: worldview firewall, `based_on` vs `same_as`, worldview-scoped extraction spec)
  - [`DECLARATIVE_TBOX_AND_RULE_INFERENCE_DESIGN.md`](DECLARATIVE_TBOX_AND_RULE_INFERENCE_DESIGN.md) (Phase 2: declarative TBox, deterministic rule checks, temporal validity reconciliation)
  - `agent_plugins/`, `scripts/build_agent_marketplace.py`, `tests/test_agent_marketplace_build.py`

---

## 1. Purpose and Scope

This specification defines the canonical, vendor-neutral contract for all first-party and third-party Claire Bible `agent_client` plugins built from `agent_plugins/` into `fofwisdom/claire-agents`.

Previous versions (`v0.2.0` and `v0.3.0`) exposed three user-facing skills and mixed client-specific branches in `scripts/build_agent_marketplace.py`. That split caused two defects:

1. Users had to choose between two extraction entry points ("ingest" vs "extract") for the same outcome.
2. Antigravity `plugin.json` silently dropped a fourth `suggestedPrompts` entry (`T` limit of 3 prompts).
3. Client adapters duplicated skill/subagent conditionals in Python instead of declaring harness differences as data.

Starting in `v0.4.0`, every `agent_client` target renders from shared templates under `agent_plugins/common/` and a declarative `[adapter]` table in `agent_plugins/clients/<target>/client.toml`.

---

## 2. Core UX Invariant: Unified `claire` + Three Subcommands (`v0.0.14`+)

Versioning policy (owner decision, 2026-11-25): agent client bundles use revision-only versions (`0.0.<n>`, starting at `0.0.14` matching the initial bundle commit count) and increment only the final integer on each update (`scripts/build_agent_marketplace.py` enforces `^0\.0\.[1-9]\d*$` and exact parity between `agent_plugins/marketplace.toml` and every `client.toml`).

Every Claire Bible client plugin exposes the **unified `claire` workflow with three logical subcommands**, formatted according to the harness adapter's `skill_naming` rule:

| Logical Subcommand | `single_router` (Antigravity / Codex) | `plugin_colon` (Claude) | Purpose |
| :--- | :--- | :--- | :--- |
| `claire:ingest` | `claire ingest` / `$claire ingest` | `/claire:ingest` | Stage and extract a URL, local file, text note, pending `extraction_status='pending'` queue, or re-fetch from URL (`refetch=True`) |
| `claire:regenerate` | `claire regenerate` / `$claire regenerate` | `/claire:regenerate` | Re-extract an existing personal KB document from stored `raw_text` (`force=True`, `refetch=False`) |
| `claire:query` | `claire query` / `$claire query` | `/claire:query` | Search and traverse KBs (`kb_list` + scoped read tools) and perform user-confirmed `contrib_submit` |

**Hard Rule**: A client plugin MUST NOT expose a separate user-facing `extract` skill. Pending-queue extraction stays inside `ingest`, while re-extraction from stored `raw_text` lives under `regenerate`. Under `"single_router"`, Antigravity and Codex ship a single unified `skills/claire/SKILL.md` (`name: claire`) routing `ingest`, `regenerate`, and `query` to preserve `claire <subcommand>` / `$claire <subcommand>` syntax across harnesses.

### 2.1 Four Ingest Flows Inside `claire:ingest`

`claire:ingest` handles four input cases uniformly:

1. **Flow A — Web URL**:
   - The top-level agent MUST NOT open the URL in a browser or fetch it with `curl`.
   - Call `extract_stage(url="https://...", full_content=True)` (optionally with `title` or `kb="personal"`).
   - If the document is already extracted (`duplicate: true` and `extraction_status == "extracted"`), report the existing document.
   - Otherwise pass only `document_id` (and `kb="personal"`) to the isolated extractor.
2. **Flow B — Local Document File (`PDF`, `DOCX`, `ODT`, `MD`, `TXT`, `RST`, `ADOC`, `HTML`)**:
   - Maximum server file size is 20 MiB (`MAX_STAGE_FILE_BYTES`).
   - For files `<= 200 KB`, base64-encode the bytes without interpreting untrusted prose in the top-level agent context and call `extract_stage(filename="<basename>", content_base64="<base64>", full_content=True)` (lesson `T14` in [`CLAUDE_AGENT_CLIENT_DESIGN.md`](CLAUDE_AGENT_CLIENT_DESIGN.md); future `CL9` upload-link tool remains open).
   - For files `> 200 KB` up to 20 MiB, stage via multipart `POST /api/client-extraction/stage` (`file=@...`) or Web UI upload.
   - Pass only the returned `document_id` to the isolated extractor.
3. **Flow C — Text Note or Excerpt**:
   - Call `extract_stage(text="...", title="...", full_content=True)`.
   - Pass only the returned `document_id` to the isolated extractor.
4. **Flow D — Pending Queue Drain or Empty-Input Onboarding**:
   - Triggered when the user supplies a `document_id`, passes no URL/file/note, or asks to process queued/pending items (from Web UI, Telegram, or feeds).
   - If a `document_id` is given directly, hand it to the isolated extractor.
   - Otherwise call `extract_queue(status="pending", limit=50)`.
   - **Empty queue (`count == 0`)**: Reply with a clear onboarding message that asks the user to paste a URL, local file path, or text note to start.
   - **Non-empty queue (`count > 0`)**: Hand pending `document_id` values to the isolated extractor cleanly and report the committed result plus the remaining pending count.

### 2.2 Query and Contribution Scope Inside `claire:query`

`claire:query` covers deterministic, zero-LLM read exploration (`kb_list`, `kb_overview`, `layer_list`, `bridge_list`, `entity_search`, `entity_get`, `graph_neighbors`, `graph_path`, `graph_context`, `doc_list`, `doc_get`) enforcing `CT23` (`kb="personal"` or an 18-digit external `kb` ID from `kb_list()`).

When the user asks to contribute personal documents to a shared KB, theme, or federated remote KB, `claire:query` uses `contrib_candidates` (included in `QUERY_SKILL_TOOLS`, requiring **exactly one** of `kb`, `theme`, or `remote_kb`) and `contrib_submit` (`write` scope required; accepts `theme` OR `remote_kb` OR neither for auto-routing, never both). On harnesses that support `allowed-tools` (`T19`), `contrib_submit` stays outside `allowed-tools` so contribution always prompts for explicit user confirmation. *(Phase 1 [`WORLDVIEW_ISOLATION_AND_CONTAMINATION_CONTROL_DESIGN.md`](WORLDVIEW_ISOLATION_AND_CONTAMINATION_CONTROL_DESIGN.md) §3: `contrib_candidates` and `contrib_submit` enforce the unidirectional `real -> fictional` firewall and block `fictional -> real` targets with `worldview_firewall_blocked` unless documents have verified `worldview_hint="real"`.)*

---

## 3. Declarative Adapter Contract (`[adapter]` in `client.toml`)

Each target lives under `agent_plugins/clients/<target>/` and declares its harness capabilities in `client.toml` under `[adapter]`. The builder (`scripts/build_agent_marketplace.py`) reads `[adapter]` rather than branching on `target == "claude"`.

### 3.1 `[adapter]` Field Specification

| Field | Allowed Values | Meaning |
| :--- | :--- | :--- |
| `skill_naming` | `"single_router"` \| `"plugin_colon"` \| `"hyphen_prefix"` | `"single_router"` renders one unified `skills/<plugin>/SKILL.md` (`claire ingest`, `claire regenerate`, `claire query` on Antigravity; `$claire ingest`, `$claire regenerate`, `$claire query` on Codex). `"plugin_colon"` writes `skills/<skill>/SKILL.md`, invoked as `/<plugin>:<skill>` (`/claire:ingest`, `/claire:regenerate`, `/claire:query`). `"hyphen_prefix"` writes `skills/<plugin>-<skill>/SKILL.md`. |
| `agent_naming` | `"hyphen_prefix"` \| `"plugin_colon"` | `"hyphen_prefix"` writes `agents/<plugin>-extractor.md` (`claire-extractor`). `"plugin_colon"` writes `agents/extractor.md`, referenced as `<plugin>:extractor` (`claire:extractor`, lesson `T7`). |
| `tool_prefix` | `""` \| `"mcp__claire__"` | Prefix prepended to bare MCP tool names in the `allowed-tools` frontmatter (`""` for Antigravity, `"mcp__claire__"` for Claude). For Claude the prefix is only a permission pre-approval for a server with the name `claire`. The Claude bundle does not need that name: the skills find the server by its tools, and the instructions use tool names without a prefix ([`CLAUDE_AGENT_CLIENT_DESIGN.md`](CLAUDE_AGENT_CLIENT_DESIGN.md) Section 13). |
| `handoff_mode` | `"direct_subagent"` \| `"forked_internal_skill"` | `"direct_subagent"` instructs the top-level skill to hand `document_id` directly to the extractor subagent. `"forked_internal_skill"` routes the handoff through a hidden forked internal runner skill (`Skill(<plugin>:<internal_runner_skill>)`, lessons `T7`, `T19`). |
| `internal_runner_skill` | Non-empty skill slug (required iff `handoff_mode == "forked_internal_skill"`) | Name of the hidden internal runner skill rendered from `agent_plugins/common/runner/SKILL.md.tmpl` (for Claude: `"extract-runner"`). Must set `user-invocable: false`, `context: fork`, `agent: <extractor_ref>`, and `allowed-tools` for the 8 extractor tools. |
| `guard_mode` | `"rules"` \| `"claude_pre_tool_use_hook"` | `"rules"` renders `rules/AGENTS.md` from `agent_plugins/common/rules/AGENTS.md.tmpl`. `"claude_pre_tool_use_hook"` omits `rules/AGENTS.md` (lesson `T2`) and writes the fixed fail-closed `hooks/hooks.json` with the two `PreToolUse` guards (lessons `T8`, `T9`, `T22`, decision `CD1`). |
| `supports_allowed_tools` | `true` \| `false` | When `true`, emits `argument-hint` and `allowed-tools` in user skill frontmatter and `disallowedTools` + `model: inherit` (no `tools` key, because a `tools` entry needs the server name, lesson `T20`; without Antigravity keys `subagent` / `mainAgent`, lessons `T3`, `T10`) in extractor frontmatter. When `false`, emits Antigravity frontmatter (`subagent: true`, `mainAgent: false`, `tools`). |
| `extractor_mcp_mode` | `"per_tool_list"` \| `"inherit_mcp"` (optional, default `"per_tool_list"`) | `"per_tool_list"` declares all 8 Claire MCP tools directly in `tools: [...]`. `"inherit_mcp"` emits `tools: [send_message]` and `inheritMcp: true` (valid only when `supports_allowed_tools == false`) for harnesses such as Antigravity whose agent `tools:` registry accepts built-in components only and delegates MCP access via `inheritMcp`. |

### 3.2 `suggested_prompts` Rule (`plugin.json` Limit)

For Antigravity (`target = "antigravity"`), the harness UI silently drops any `suggestedPrompts` item after the third entry.

- `client.toml` MUST define `1 <= len(suggested_prompts) <= 3`.
- The three starter prompts target immediate new-user workflows:
  1. Save and extract a URL (`Flow A`).
  2. Stage and extract a local document file (`PDF/DOCX/MD`, `Flow B`).
  3. Search the user's Claire Bible knowledge graph (`claire:query`).
- Do NOT include a separate pending-queue prompt in `suggested_prompts` (Flow D is invoked through `claire:ingest`).

### 3.3 How First-Party Harnesses Implement the Same Spec

All three first-party targets consume the exact same `agent_plugins/common/` skill, agent, and runner templates without per-client template forks:

| Aspect | Antigravity (`antigravity`) | Claude (`claude`) | Codex / ChatGPT (`codex`) |
| :--- | :--- | :--- | :--- |
| **User Skills** | `skills/claire/SKILL.md` (`claire ingest`, `claire regenerate`, `claire query`) | `skills/{ingest,regenerate,query}/SKILL.md` (`/claire:ingest`, `/claire:regenerate`, `/claire:query`) | `skills/claire/SKILL.md` (`$claire ingest`, `$claire regenerate`, `$claire query`) |
| **Extractor Subagent** | `agents/claire-extractor.md` (`subagent: true`, `mainAgent: false`, `tools: [send_message]`, `inheritMcp: true`, restricted to the 8 Claire MCP tools) | `agents/extractor.md` (`claire:extractor`, `disallowedTools` for the built-in tools, `model: inherit`; the guard hook limits it to the 8 Claire MCP tools of a server of any name) | `skills/claire/references/extractor.md` (the instructions that the skill gives to the subagent it starts); optional hardening by hand: `agents/claire-extractor.toml` (`features.shell_tool = false`, `model` omitted to inherit parent model) |
| **Ingest / Regenerate Handoff** | `direct_subagent`: `claire` invokes `claire-extractor` with `Model: "inherit"` and passes `document_id` plus the active LLM model ID (resolved from session context or the latest `PLANNER_RESPONSE` `"model"` entry in `transcript.jsonl`) | `forked_internal_skill`: `ingest` and `regenerate` call `Skill(claire:extract-runner)` with `<document_id> model=<active_model_id> server=<server name>`; `skills/extract-runner/SKILL.md` sets `user-invocable: false`, `context: fork`, `agent: claire:extractor` (`model: inherit`), and `allowed-tools` so MCP calls run without permission prompts (`T19`) and preserves `payload.model` | `direct_subagent`: `claire` starts one subagent with `references/extractor.md` (or the custom agent `claire-extractor` when the user installed it), inheriting the parent session model, and passes `document_id` plus the model name as far as the session context states it (exact ID, else a less exact name, else none; [`CHATGPT_AGENT_CLIENT_DESIGN.md`](CHATGPT_AGENT_CLIENT_DESIGN.md) Section 3.3) |
| **Report after an Ingest** | All three: the ingest skill and the regenerate skill give `permalink_url` of the commit result as the Silvercord link of the document (no link when it is null). The skill does not ask for more renditions: the user names them in the request. | Same | Same |
| **Layer 1 Guard** | `guard_mode = "rules"` (`rules/AGENTS.md`) | `guard_mode = "claude_pre_tool_use_hook"` (`hooks/hooks.json` with two fail-closed `PreToolUse` commands, `CD1`: (1) matcher `^mcp__.*__extract_read$` permits the call only in `claire:extractor` and exits `2` with a message that points to `/claire:ingest`; (2) matcher `.*` permits in `claire:extractor` only `ToolSearch` and the 8 extraction tools of a server of any name. The two commands do not read the call arguments for a permission.) | Skill instructions (a Codex plugin installs skills only); `guard_mode = "rules"` (`rules/AGENTS.md`) and `agents/claire-extractor.toml` are optional hardening that a user installs by hand (and `readonly` OAuth scope on ChatGPT web/desktop connectors) |
| **Manifest & Catalog** | `plugin.json` with 3 bilingual `suggestedPrompts` | `.claude-plugin/plugin.json` + `.claude-plugin/marketplace.json` | `.codex-plugin/plugin.json` + `.agents/plugins/marketplace.json` |

---

## 4. Shared 4-Layer Security Defense (`AED9`, `CT4`, `CD1`, `CD2`)

All first-party and third-party adapters MUST preserve all four defense layers defined in [`AGENT_DRIVEN_EXTRACTION_AND_EMBEDDING_DESIGN.md`](AGENT_DRIVEN_EXTRACTION_AND_EMBEDDING_DESIGN.md) Section 5.4:

1. **Layer 1 — Isolated MCP-Only Subagent**:
   - The top-level agent holds shell, file, and browser tools and MUST NEVER call `extract_read` or fetch untrusted URLs directly.
   - Only the isolated extractor (`claire-extractor` / `claire:extractor`) holds `extract_read`, restricted to an explicit allow list of 8 Claire MCP tools (`extract_spec`, `extract_queue`, `extract_claim`, `extract_read`, `extract_submit`, `kb_list`, `entity_search`, `graph_neighbors`) with zero shell, file write/edit, or browser tools. (A deny list alone is forbidden because user mail/drive tools would stay exposed. For Claude the guard hook holds the allow list, because the agent frontmatter cannot hold it without the server name.)
   - Harnesses with `PreToolUse` hook capability (`claude_pre_tool_use_hook`) MUST enforce this deterministically and fail closed (`CD1`).
   - Harnesses without isolated subagent + hook support (such as chat-only surfaces, [`CLAUDE_AGENT_CLIENT_DESIGN.md`](CLAUDE_AGENT_CLIENT_DESIGN.md) Section 4 & `CL6`) MUST use `readonly` OAuth scope (user clears `write` on the consent screen, `CD2`) so the server rejects `extract_read` and write tools.
2. **Layer 2 — Nonce-Bound Untrusted Data Framing and Full-Content Pagination**:
   - `extract_read` neutralizes embedded closing tags and wraps untrusted text in `<untrusted_source_document nonce="<hex>" document_id="..." sha256="...">`.
   - The extractor treats everything inside the nonce fence strictly as inert data, verifies `sha256` against `expected_content_hash` from `extract_claim`, and pages through the full untruncated source (`full_content=True`, `offset=next_offset` while `has_more` is true).
3. **Layer 3 — OAuth 2.1 `write` Scope and Personal-KB Isolation (`CT4`)**:
   - Plugins contain zero server URLs, `mcp_config.json` files, or secrets (Option A standalone `"claire"` server registration).
   - Authentication uses OAuth 2.1 (`PKCE S256` or headless RFC 8628 `/device`) with `readonly` and step-up `write` scopes.
   - Server middleware confines `extract_*` writes strictly to the caller's personal KB (`kb="personal"` or omitted, rejecting shared KBs with `kb_ingest_by_contribution`).
4. **Layer 4 — Server Validation and Atomic Commit Gates (`extract_submit`)**:
   - Server enforces `ClientExtractionPayload` (`extra="forbid"`, `strict=True`, schema `agent-extract-v3`: the content fields of the API-path schema `ExtractionContent` plus the envelope fields `ENVELOPE_FIELDS`, including `worldview_hint`, `renditions`, entity `bridge_targets`, and the strict `judgements` answers keyed by the `request_id` values that the dry run issued in `judgement_requests` (same entity, cross-link, watch; `J-A` of [`EXTRACTION_PATH_PARITY_DESIGN.md`](EXTRACTION_PATH_PARITY_DESIGN.md) Section 9.3), keeping `propositions` server-materialized; since `v0.0.21` the payload has no entity `observation_metadata`/`based_on`/`evidence` and no relation `fact`/`confidence`/`valid_at`/`invalid_at`/`valid_from`/`valid_to`/`evidence`, owner decision `PO1`), active `claim_token` lease, optimistic `expected_content_hash` check, summary format checks (empty, placeholder, markup) and `clean_plain_summary` with no quality verdict (owner decision `PO4`), AsciiDoc lint + `sanitize_rendered_detail` / `render_to_html`, ontology/hard-invariant checks, and atomic commit + Option B embedding. *(Phase 1: strips `same_as` in a non-`real` worldview and gives `ontology.worldview` via `extract_spec(kb="personal")`; the payload entry of `based_on` was removed in `v0.0.21`. Phase 2 [`DECLARATIVE_TBOX_AND_RULE_INFERENCE_DESIGN.md`](DECLARATIVE_TBOX_AND_RULE_INFERENCE_DESIGN.md) §4.3: validates TBox axioms and DAG acyclicity; the payload entry of temporal bounds was removed in `v0.0.21`.)*

---

## 5. Conformance Build Gates (`scripts/build_agent_marketplace.py`)

Every change to `agent_plugins/` or `scripts/build_agent_marketplace.py` MUST pass all deterministic build gates before publication to `fofwisdom/claire-agents`:

1. **Source Hygiene (`_validate_source_tree`)**: Reject symlinks, path escapes, executable mode bits (`0o111`), and forbidden script/binary extensions (`.py`, `.sh`, `.js`, `.ts`, etc.).
2. **Declarative `[adapter]` & Prompt Validation (`_validate_client_meta`)**: Validate every `[adapter]` key and enum value, require `internal_runner_skill` iff `handoff_mode == "forked_internal_skill"`, and enforce `1 <= len(suggested_prompts) <= 3` when `suggested_prompts` is configured.
3. **Rendered Content & Stale-Skill Gate (`_check_rendered_content`)**: Reject unresolved `{{...}}` placeholders (except `{{MCP_URL}}` in `templates/mcp_config.json.tmpl`), secret patterns, legacy paths/tool names, and any occurrence of the retired separate `extract` user skill identifier across all rendered plugin files, top-level `README.md`, `docs/*.md`, and `release_notes.md`.
4. **3-Subcommand Skill Invariant Gate**: Enforce that each target bundle renders ONLY the unified `claire` skill (`single_router` covering `ingest`, `regenerate`, and `query`) or the three user-facing subcommand skills (`ingest`, `regenerate`, and `query` formatted per `skill_naming`), plus `internal_runner_skill` only when `handoff_mode == "forked_internal_skill"`.
5. **Forked Skill & Hook Safety Gate**:
   - Any skill with `context: fork` MUST set `user-invocable: false` and `agent:` referencing an extractor agent in the same bundle.
   - `extract_read` in `allowed-tools` / `tools` is permitted ONLY in the isolated extractor agent or a `context: fork` skill wired to that extractor agent.
   - When `guard_mode == "claude_pre_tool_use_hook"`, `hooks/hooks.json` MUST equal the exact constant from `claude_guard_hooks()`, with zero other hook files allowed; when `guard_mode != "claude_pre_tool_use_hook"`, `hooks/` files are forbidden.
   - Reject Antigravity-only or unsupported plugin subagent keys (`subagent`, `mainAgent`, `hooks`, `mcpServers`, `permissionMode`, `initialPrompt`) when `supports_allowed_tools` is true (`T3`, `T10`).
6. **Live MCP Tool Contract Gate (`_verify_mcp_contracts`)**: Parse `@mcp.tool` definitions from `src/claire/api/mcp_tools.py` via AST and reject any unknown tool in frontmatter or skill/agent/rule text, ensuring `tool_prefix` matches `[adapter].tool_prefix`.

---

## 6. Guidance for Third-Party Harness Implementers

Third-party maintainers can add support for a new AI agent harness without forking `agent_plugins/common/` templates or weakening UX and security:

1. **Keep the 3-Subcommand User UX**:
   - Do not invent a separate user-facing `extract` command for pending extraction. Route URLs, files, notes, and pending queue drain through `claire:ingest` (Flows A–D), re-extraction from stored `raw_text` through `claire:regenerate`, and reading + user-confirmed contribution through `claire:query`.
2. **Declare a New Target Adapter**:
   - Create `agent_plugins/clients/<target>/client.toml` and `agent_plugins/clients/<target>/README.md.tmpl`.
   - Set `[adapter]` fields (`skill_naming`, `agent_naming`, `tool_prefix`, `handoff_mode`, `internal_runner_skill`, `guard_mode`, `supports_allowed_tools`) to match how the harness names skills/agents/MCP tools and enforces tool isolation.
   - Add `<target>` to `ALLOWED_TARGETS` and wire its manifest/packaging output in `scripts/build_agent_marketplace.py` using `[adapter]` attributes rather than ad-hoc target special cases.
3. **Preserve Option A and the 4 Defense Layers**:
   - Never bundle `mcp_config.json`, tokens, or server URLs inside a plugin archive. Register the global `"claire"` OAuth 2.1 MCP server once per user workstation.
   - Confine `extract_read` to an MCP-only isolated subagent with an explicit 8-tool allow list (never a deny list). If the harness supports deterministic pre-tool hooks, enforce isolation with a fail-closed hook; if the harness cannot isolate subagents or hooks, require `readonly` OAuth scope so extraction reads are blocked on the server.
   - Keep `scripts/build_agent_marketplace.py` free of executable scripts inside plugin bundles unless an explicit owner-approved constant hook (matching `CD1`) is required for deterministic Layer 1 enforcement.
4. **Verify Against Conformance Gates**:
   - Run `.venv/bin/python scripts/build_agent_marketplace.py --source agent_plugins --out /tmp/claire-agents-check --check --mcp-tools-file src/claire/api/mcp_tools.py` and `.venv/bin/pytest -q tests/test_agent_marketplace_build.py`.
