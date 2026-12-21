# Architectural & Platform Decisions (Implemented Baseline)

- **Scope**: Finalized platform, tooling, frontend, and documentation governance decisions with rejected alternatives and enforcement gates.
- **Principles**: [`PRINCIPLES.md`](../PRINCIPLES.md) (F3, G2)

This document records settled engineering decisions so contributors and agents do not re-introduce rejected dependencies, brittle patterns, or parallel implementations.

---

## 1. Frontend Static Analysis: Biome v2 Standalone Binary

- **Decision [결정]**: Adopt the pinned Biome v2 standalone Linux binary (`scripts/install_biome.sh`, installed into `.tools/biome` locally and `/usr/local/bin/biome` in `ops/dev/toolbox.Dockerfile`), configured by `biome.json` and custom GritQL plugins under `ops/lint/biome/`, and wired into `scripts/ci.sh` (`CB_REQUIRE_BIOME=1` makes it mandatory).
- **Rationale**:
  - Matches the repository's single-binary Rust/standalone toolchain pattern (`uv`, `ty`, `nh3`, Deno `2.9.8`) with zero root `package.json` or root `node_modules`.
  - Covers both vanilla JavaScript (`src/bible/static/js/**/*.js`) and CSS (`src/bible/static/css/**/*.css`) in one pass with formatter disabled (`"formatter": { "enabled": false }`) so existing vanilla formatting is not churned.
  - Enforces project-specific invariants via GritQL rules in `ops/lint/biome/` (forbidding `innerHTML = ""`/`''` in favor of `replaceChildren()`, deprecated `fetch` `importance`, `eval`/`document.write`, legacy `var(--error)`, `color-mix(in oklch, ...)`, and legacy `claire-switch` JS references).
- **Rejected Alternatives**:
  - **ESLint + Stylelint**: Requires a root `package.json`, `node_modules` tree, plugin lockfile maintenance, and separate JS/CSS parsers.
  - **pylint / ad-hoc regex Python checks**: Already using `ty` for Python; regex-only checks miss AST structure that GritQL handles cleanly.
- **Enforcement**: `tests/test_biome_lint.py` and `scripts/ci.sh`.

---

## 2. Switch Control Enhancement Without `input-switch-polyfill`

- **Decision [결정]**: Render `<input type="checkbox" switch>` with pure CSS in `src/bible/static/css/console_ui.css` (`appearance: none` + `::before` thumb) and apply only a lightweight `role="switch"` progressive enhancement in `src/bible/static/js/shared_ui.js` when `!("switch" in HTMLInputElement.prototype)`.
- **Rationale**: `src/bible/static/css/console_ui.css` already provides full cross-browser visual parity without runtime dependencies; adding accessibility semantics (`role="switch"`) is a few lines of feature-detected DOM enhancement.
- **Rejected Alternative**: **`input-switch-polyfill`** — unnecessary external JS dependency and bundle weight for visual styling that is already solved in CSS.
- **Enforcement**: `tests/test_console_ui_contract.py::test_console_static_sources_have_no_legacy_switch_error_var_or_fake_cards`, `tests/test_frontend_api_contract.py`, and `e2e/frontend_platform_contracts.spec.js`.

---

## 3. HTML Sanitization Without Pre-emptive `dompurify`

- **Decision [결정]**: Keep HTML sanitization server-side via `nh3` (`src/claire/api/usercontent.py`, `src/claire/accounts/user_home.py`, `src/claire/federation/notes.py`, `src/claire/federation/knowledge/actors.py`, `src/claire/federation/remote_renditions.py`) combined with safe client DOM APIs (`textContent`, `replaceChildren()`, and `esc()` helpers) and sandboxed `usercontent` iframes. Do **not** pre-emptively add `dompurify`.
- **Trigger to Revisit**: Only if a genuine client-side untrusted HTML rendering path is introduced where server-side `nh3` or sandboxed iframe isolation is impossible; in that event, prefer native `Element.setHTML()` with a lazy-loaded DOMPurify fallback rather than eager global bundling.
- **Rejected Alternative**: Pre-emptively vendoring or installing `dompurify` into static assets or `node_modules` without an active client-side untrusted HTML sink.
- **Enforcement**: `ops/lint/biome/` (`no-innerhtml-empty.grit`, `no-eval-docwrite.grit`), `tests/test_biome_lint.py`.

---

## 4. Browser Support Policy (Baseline Widely Available + Progressive Enhancement)

- **Decision [결정]**: Target **Baseline Widely Available** web platform features as the required floor. Newly Available or Limited Availability features (such as `input[switch]`, `popover="auto"`, `closedby="any"`, `scheduler.yield()`, `AbortSignal.timeout()`, `AbortSignal.any()`, `CSS.highlights`, and CSS Anchor Positioning) are permitted **only** with feature detection (`"scheduler" in window`, `"timeout" in AbortSignal`, `"highlights" in CSS`, `@supports (...)`) and lightweight fallback or graceful degradation.
- **System Color & Contrast Parity**: Maintain `<meta name="color-scheme" content="light dark"/>` in HTML templates, matching `color-scheme` declarations in `src/bible/static/css/theme.css`, and `@media (forced-colors: active)` fallback rules (`ButtonBorder`, `CanvasText`, `Highlight`) so Windows High Contrast / forced-colors mode stays legible.
- **Rejected Alternatives**: Transpilers, bundlers, or polyfill suites (`core-js`, Babel, Webpack/Vite, `node_modules` for runtime browser code).
- **Enforcement**: [`PRINCIPLES.md`](../PRINCIPLES.md) G2, `tests/test_frontend_api_contract.py`, `e2e/frontend_platform_contracts.spec.js`.

---

## 5. `ClaireApi` IIFE Global Endpoint Registry

- **Decision [결정]**: Centralize client HTTP endpoint templates, KB-scoped path construction, and fetch priority defaults in `src/bible/static/js/api_endpoints.js` exposed as a frozen `window.ClaireApi` IIFE global, loaded right after `i18n.js` and before `shared_ui.js` in both standalone template scripts and the concatenated inline bundles of `src/bible/web/pages.py` (`src/bible/web/pages.py::_build_standalone_workspace_html`, `src/bible/web/pages.py::_build_standalone_shared_html`, `src/bible/web/pages.py::_build_standalone_syndication_html`).
- **Rationale**:
  - `src/bible/web/pages.py` concatenates JS files directly into classic `<script>` tags without an ES module bundler; ES `import`/`export` syntax would throw a syntax error at runtime.
  - Every `ClaireApi.ENDPOINTS` and `ClaireApi.KB_PATHS` entry is contract-verified against the real Starlette application (`src/claire/api/server.py::create_app`, `src/claire/api/security.py::ROUTE_POLICY`, `src/claire/api/v1/router.py::V1_ROUTE_SPECS`).
  - Background requests (`kb.documentSeen`, `system.stats`, `kb.stats`, `admin.mcpTelemetry`) carry `priority: "low"` via `ClaireApi.priorityOf()` without using the deprecated `importance` property.
- **Rejected Alternative**: Switching all static assets to ES modules (`<script type="module">`) or duplicating raw URL strings across `reader.js`, `syndication_live.js`, `shared_ui.js`, and `i18n.js`.
- **Enforcement**: `tests/test_frontend_api_contract.py`, `ops/lint/biome/`, `e2e/frontend_platform_contracts.spec.js`.

---

## 6. Documentation SSOT Symbol Pointers (`path::Symbol`)

- **Decision [결정]**: Implementation documents under `docs/implementation/` must not duplicate source-of-truth signature lists or hardcode file line numbers (`<path>:<line>` or `#L<line>`). Instead, reference Python code via AST-verified pointers `` `path/to/file.py::Symbol` `` (top-level functions, async functions, classes, module assignments, and `Class.method` / `Class.attr` dotted paths) alongside concepts, invariants, and pitfalls.
- **Rationale**: Hardcoded line numbers rot on the very next unrelated edit; AST symbol pointers fail CI immediately when a symbol is renamed or removed.
- **Rejected Alternative**: Line-number citations (`<file>:<line>`, `#L<line>`) or manual copy-pasted API/function signature tables.
- **Enforcement**: [`PRINCIPLES.md`](../PRINCIPLES.md) F3, `tests/test_docs_consistency.py::test_symbol_pointers_resolve`, `tests/test_docs_consistency.py::test_no_hardcoded_line_numbers`.
