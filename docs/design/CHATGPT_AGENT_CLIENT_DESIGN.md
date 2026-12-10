# ChatGPT (Codex + ChatGPT Web/Desktop) Agent Client Design

- **Document Identifier**: `DESIGN-CHATGPT-AGENT-CLIENT-20261125`
- **Status**: Implemented in marketplace `v0.0.14` (source templates, build gates, `/account/mcp` console UI, unit tests, and Playwright E2E) -> Current behavior in [`API_AND_MCP_GUIDE.md`](../implementation/API_AND_MCP_GUIDE.md) Sections 3.4 and 4.1, [`EXTERNAL_ACCESS.md`](../implementation/EXTERNAL_ACCESS.md), [`EXTRACTION.md`](../implementation/EXTRACTION.md) Section 9, and [`AGENT_CLIENT_COMMON_SPEC.md`](AGENT_CLIENT_COMMON_SPEC.md). Live Codex CLI/app and ChatGPT web runtime behavior is `[unverified]` pending manual acceptance testing.
- **Date**: 2026-11-25
- **Related Documents**:
  - [`AGENT_CLIENT_COMMON_SPEC.md`](AGENT_CLIENT_COMMON_SPEC.md) (`v0.0.14` canonical vendor-neutral `claire` + 3-subcommand and `[adapter]` specification)
  - [`CLAUDE_AGENT_CLIENT_DESIGN.md`](CLAUDE_AGENT_CLIENT_DESIGN.md) (precedent two-surface architecture: isolated coding harness + read-only chat connector)
  - [`AGENT_DRIVEN_EXTRACTION_AND_EMBEDDING_DESIGN.md`](AGENT_DRIVEN_EXTRACTION_AND_EMBEDDING_DESIGN.md) (`AED8` owner clarification, `AED9` 4-layer defense, `AED4-rev`)
  - `agent_clients/clients/codex/`, `agent_clients/docs/chatgpt.{ko,en}.md.tmpl`, `scripts/build_agent_marketplace.py`

Evidence tags follow [`PRINCIPLES.md`](../PRINCIPLES.md) F1: **[code]**, **[decision]**, **[proposal]**, **[external]**, **[unverified]**.

---

## 1. Goal and Owner Decisions (2026-11-25)

On 2026-11-25, the repository owner approved adding an official **ChatGPT (Codex + ChatGPT Web/Desktop)** `agent_client` following the same two-surface security boundary established by [`CLAUDE_AGENT_CLIENT_DESIGN.md`](CLAUDE_AGENT_CLIENT_DESIGN.md):

1. **Codex app / Codex CLI (`target = "codex"`, `claire-codex` `v0.0.14`)**: Full ingest, isolated extraction, regeneration from stored raw text, and knowledge graph queries via the unified `claire` skill (`$claire ingest`, `$claire regenerate`, `$claire query`) over Option A (`[mcp_servers.claire]` in `~/.codex/config.toml` via `codex mcp add claire --url ...` and `codex mcp login claire`).
2. **ChatGPT Web & Desktop Normal Chat (Developer Mode Custom MCP Connector)**: **Read-only (`readonly` scope)** search and graph traversal only. Users clear `Allow write access` (`쓰기 권한 허용`) on the OAuth 2.1 consent screen (`CL6` / `CD2`), preventing `extract_read` and write calls on the server because web/desktop chat has no isolated extractor subagent.
3. **`AED8` Clarification**: Server-side `host-cli` providers (`AntigravityProvider`, `CodexProvider`) remain permanently retired (`AE8`), while ChatGPT/Codex joins Antigravity and Claude as a supported OAuth 2.1 `agent_client`.

---

## 2. Two-Surface Architecture & `AED9` 4-Layer Defense

| Surface | Status | MCP Registration | Isolation Control (Layer 1) |
| :--- | :--- | :--- | :--- |
| **Codex app & Codex CLI** | Supported (`[unverified]` live runtime) | Codex settings: **Settings -> MCP servers -> Add server** (`claire`, Streamable HTTP, `https://<server>/mcp`) -> **Restart** -> **Authenticate**; terminal: `codex mcp add claire --url "https://<server>/mcp"` + `codex mcp login claire` | Unified `skills/claire/SKILL.md` (`$claire ingest`, `$claire regenerate`, `$claire query`) starts a separate extraction subagent with `skills/claire/references/extractor.md`; optional hardening by hand: `agents/claire-extractor.toml` (`features.shell_tool = false`) and `rules/AGENTS.md` |
| **ChatGPT web & desktop normal chat** | Query only (`readonly`) | Settings -> Connectors -> Developer Mode -> OAuth (`https://<server>/mcp`) | User clears `Allow write access` on `/oauth/authorize` (`CD2`); server rejects `extract_read` and writes |

### Why Read-Only on ChatGPT Web/Desktop
ChatGPT web and desktop chat sessions run in a single conversation context without isolated subagents or deterministic pre-tool hooks. Allowing `extract_read` there would expose untrusted third-party source text to the main chat context alongside other user connectors and tools. Enforcing `readonly` on the OAuth 2.1 consent screen preserves `AED9` Layer 1 on the server without relying on prompt compliance.

---

## 3. Codex Bundle Packaging (`plugins/codex/claire`)

Built deterministically by `scripts/build_agent_marketplace.py` from `agent_clients/clients/codex/client.toml` (`[adapter]`) and shared `agent_clients/common/` templates:

- `.codex-plugin/plugin.json`: Standard Codex plugin manifest (`name = "claire"`, `skills = "./skills/"`, zero embedded `mcpServers` per Option A, `interface.displayName`, `interface.composerIcon`, `interface.logo`; Section 3.2).
- `assets/icon.png`, `assets/logo.png`, `skills/claire/agents/openai.yaml`, `skills/claire/assets/icon-small.svg`, `skills/claire/assets/icon-large.png`: Display name and brand icons (Section 3.2).
- `.agents/plugins/marketplace.json`: Repository-level Codex marketplace index referencing `./plugins/codex/claire`.
- `skills/claire/SKILL.md`: Unified router skill (`name: claire`) supporting `$claire ingest`, `$claire regenerate`, and `$claire query`. It holds the Codex sections `Connection Check` and `Handoff to claire-extractor` (Section 3.1).
- `skills/claire/references/extractor.md`: The extraction instructions (the body of the shared extractor template). The skill gives this text to the subagent that it starts.
- `agents/claire-extractor.md` & `agents/claire-extractor.toml`: Optional hardening, not installed by the plugin. The TOML file is a Codex custom agent definition generated by `_render_codex_extractor_toml()` with `name = "claire-extractor"`, `features.shell_tool = false`, and `developer_instructions` equal to `skills/claire/references/extractor.md`. A user copies it to `~/.codex/agents/` by hand.
- `rules/AGENTS.md` & `README.md`: Shared 4-layer defense rules (optional hardening: a user adds the text to `~/.codex/AGENTS.md` by hand) and setup instructions.
- Release archives: `claire-codex-v0.0.14.zip` and `claire-codex-v0.0.14.tar.gz` with root prefix `claire/` and `SHA256SUMS`.

### 3.1 The Plugin Alone Must Work

Facts from the Codex documentation (`learn.chatgpt.com/docs`, pages `build-plugins`, `mcp`, `agent-configuration/subagents`, read 2026-12-09) **[external]**:

- A plugin can hold skills, an `mcp.json` file with a fixed server address, assets, and hooks. A server address that each user supplies is available only to plugin templates of partner developers. Custom agents and `AGENTS.md` rules are not plugin content.
- Custom agent files are read only from `~/.codex/agents/` and `.codex/agents/`.
- `sandbox_mode`, `approval_policy`, and `mcp_servers` in a custom agent file do not override the parent configuration. A subagent inherits the sandbox, the approval settings, the MCP servers, the skills, and the model of the parent. A custom agent file can turn off capabilities with feature keys such as `features.shell_tool`.
- Codex starts a subagent after a direct request or an applicable skill instruction. The built-in agents are `default`, `worker`, and `explorer`.
- An MCP server is added in the app (**Settings -> MCP servers -> Add server**, then **Restart**, then **Authenticate**) or with `codex mcp add` and `codex mcp login`. The app, the CLI, and the IDE extension share this configuration.

Each Claire server has a different address, so the plugin cannot hold the `claire` MCP server. The design that follows from these facts:

1. **Install = marketplace plugin only.** The user adds the marketplace `fofwisdom/claire-agents` and installs `Claire Bible`. No archive download and no manual file copy is part of the usual path.
2. **Connection = one server entry in the Codex settings.** `/account/mcp` shows the MCP address (`#pref-mcp-chatgpt-url`) and the steps. When the `claire` tools are absent, the skill gives the same steps in the chat (`Connection Check`). The skill must not download archives, install files, or edit `~/.codex` by hand, and it runs the two `codex mcp` commands only when the user tells it to.
3. **Extraction = a subagent that the skill starts.** The skill reads `references/extractor.md` and gives the full text to one subagent (built-in `default` agent), with only `document_id`, `kb`, the instruction of the subcommand, and the model name (Section 3.3). If a custom agent `claire-extractor` is available (optional hardening), the skill uses that agent. The top-level agent never calls `extract_read`.
4. **Layer 1 on Codex is an instruction-level separation.** The subagent has a separate context, but Codex gives no tool limit for each agent and the subagent inherits the parent sandbox. The optional custom agent file removes the shell tool. Layers 2 to 4 (nonce fence, OAuth scope, server validation) do not change.

The build gate `_check_bundle_conformance` enforces: the reference file is equal to `developer_instructions`, `sandbox_mode` is absent, `features` is exactly `shell_tool = false`, and the skill holds the connection steps.

### 3.2 Display Name and Brand Icons

Facts from the plugin and skill documentation (`developers.openai.com/plugins/build/plugins`, `learn.chatgpt.com/docs/build-skills`, read 2026-12-10) **[external]**:

- The manifest `name` is the plugin identifier and the component namespace. `interface.displayName` is the user-facing plugin name. `interface.composerIcon` and `interface.logo` are paths that start with `./` from the plugin root, with the files under `./assets/`. The documentation gives no pixel size and shows `.png` files only.
- A skill folder can hold `agents/openai.yaml`. Its `interface.display_name` is the user-facing name of the skill, and `interface.icon_small` and `interface.icon_large` are its icons (the example uses `./assets/small-logo.svg` and `./assets/large-logo.png`).
- The documentation does not say how the app builds the label of a plugin skill in the skill picker.

Design:

- The plugin shows the Claire Bible brand icon: `assets/icon.png` (96 px, `composerIcon`) and `assets/logo.png` (256 px, `logo`), copies of the web icons in `src/bible/static/icons/`.
- The skill shows the name `Claire Bible` and the same brand icon: the builder writes `skills/claire/agents/openai.yaml` from `display_name` of `client.toml`, and the skill holds `assets/icon-small.svg` and `assets/icon-large.png`.
- The plugin identifier `claire` and the skill name `claire` (`$claire`) do not change. The observed picker label was `Claire: Claire` (plugin identifier, then skill name) **[unverified]**: the skill part becomes `Claire Bible`; a change of the first part needs a new plugin identifier, which makes a different plugin for users who installed `claire`.
- `brandColor` is not set: the icon has a transparent background and the documentation does not say where the color is drawn.
- The build gate checks the two manifest paths, the presence of all icon files, the PNG signature of binary assets, and that `agents/openai.yaml` is equal to the generated text.

### 3.3 Model Name of an Extraction

Observation (2026-12-10): a Codex ingest gave a complete extraction, but the agent sent no `payload.model` because it could not confirm the exact model ID. The model picker of the app showed the model to the user at that time.

Facts from the Codex documentation (read 2026-12-10) **[external]**:

- No page says that the agent gets the name of its model in its context.
- Each command hook gets the field `model` on standard input ("Codex-specific extension. Active model slug"). The standard output of a `SessionStart` or `SubagentStart` hook becomes developer context.
- `model` in `~/.codex/config.toml` is the default model, not the model of the active session.
- The transcript file holds session data, but the documentation says that its format is not a stable interface.
- `/status` and the model picker show the model to the user, not to the agent.

Design:

- The skill tells the top-level agent to give the model name as far as its context states it: the exact model ID first, then a less exact name (a display name or a model family) as the context states it, and no name when the context states none. The agent must not take a name from memory, guess a version, or copy a model name from the instructions. The subagent copies the given name to `payload.model`.
- The skill and the plugin do not read `config.toml` or the transcript file for the model.
- When an agent client sends no model, the server shows the name of the agent client for the document (`docs/implementation/EXTRACTION.md` Section 9). This applies to all agent clients.
- **[proposal]** A plugin hook (`SessionStart`, `SubagentStart`) can write the `model` field of its input to the context, which gives the exact model slug to the agent. The plugin has no hook now: a hook is a command that runs on the computer of the user and needs the approval of the user, and its behaviour is not observed with a live Codex.

---

## 4. `/account/mcp` Console Integration & Guides

- `agent_clients/docs/chatgpt.{ko,en}.md.tmpl`: Bilingual setup guides: marketplace plugin install, server connection in the Codex settings, connection check, optional hardening, and the ChatGPT web/desktop read-only custom connector.
- `console_syndication_panels.py` + `console_syndication.js` + `en.json` / `ko.json`: `#pref-mcp-chatgpt-url` (the MCP address with the steps for the Codex settings), `#pref-mcp-copy-chatgpt-url`, `#pref-mcp-chatgpt-guide`, `#pref-mcp-chatgpt-setup` (the two terminal commands), `#pref-mcp-copy-chatgpt-setup`, and `agent_marketplace.chatgpt_guide_url` inside `#pref-mcp-client-bundles`. The page gives no prompt that tells Codex to install files.

---

## 5. Follow-Up (Future Work)

- **Empirical Runtime Acceptance (`[unverified]`)**: Test on a live server with the Codex app: marketplace install of `Claire Bible`, `$claire` without a server (the skill must give the connection steps), **Add server** -> **Restart** -> **Authenticate**, `$claire query`, `$claire ingest` with the subagent started from `references/extractor.md`, the optional `~/.codex/agents/claire-extractor.toml` (`features.shell_tool = false`), and the ChatGPT web Developer Mode `readonly` connector.
- **Optional `PreToolUse` Guard for Codex (`[proposal]`)**: Codex supports `hooks.json` `PreToolUse` hooks; once the exact JSON stdin payload emitted by Codex for MCP tool calls and subagent invocations is empirically verified, evaluate adding a fail-closed `PreToolUse` guard equivalent to `claude_guard_hooks()`.
