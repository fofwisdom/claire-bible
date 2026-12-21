# UI Styles and Design Tokens

This document describes the pluggable UI Style system for Claire Bible. It explains how UI styles are stored, resolved, and injected without a flash of unstyled content (FOUC), how administrators and users select them in the Web UI, and how contributors add a new style file.

> **Terminology distinction**:
> - **Domain `theme`**: a knowledge-base group (`/themes/{number}/`), managed in `themes` tables.
> - **`colorScheme` (`light` | `dark`)**: light/dark display mode controlled by `data-color-scheme="light|dark"` on `<html>` and `localStorage['claireColorScheme']` (auto-migrated once from `localStorage['claireTheme']`).
> - **`uiStyle`**: a pluggable CSS token override under `src/bible/static/css/styles/<slug>.css`, selected in the Web UI on `/admin/server` and `/account/profile` (`data-ui-style="<slug>"`).

---

## 1. Architecture

**[code]** Claire Bible separates the shared base token contract from optional per-style override stylesheets:

1. **Base token contract (`src/bible/static/css/theme.css`)**: Defines the default light (`:root`), explicit light (`[data-color-scheme="light"]`), dark (`[data-color-scheme="dark"]`), and system-dark (`@media (prefers-color-scheme: dark)`) tokens, font faces, `accent-color`, `<meta name="color-scheme">` mapping rules via `:has()`, and `@media (forced-colors: active)` fallbacks.
2. **Built-in style discovery and validation (`src/bible/web/ui_styles.py`)**: Discovers single-file styles strictly under `src/bible/static/css/styles/<slug>.css` (ignoring `_*.css` template files) plus the synthetic `"default"` style (`theme.css`). It parses `@style-*` metadata comments, rejects unsafe or forbidden CSS constructs, checks WCAG 2.1 AA contrast ratios, reads override CSS, and computes a 20-character SHA-256 ETag prefix (`style_override_etag`).
3. **Architecture boundary (`src/claire/core/ports.py`, `src/claire_bible/bootstrap.py`)**: Core API modules do not import `bible.web.ui_styles` directly. They call `WebUIRendererPort` through `get_web_ui_renderer()`:
   - `list_ui_styles()`: returns style metadata dicts (`id`, `name`, `description`, `author`, `version`).
   - `is_valid_ui_style_id(style_id)`: returns `True` only for `"default"` or a discovered valid style slug.
   - `style_override_href(style_id)`: returns `None` for `"default"` or invalid IDs, else `"/static/css/styles/<slug>.css?v=<etag>"`.
   - `compose_style_css(style_id="default")`: composes the base CSS (with optional override appended).
4. **Content-hashed page bundles (`src/bible/web/pages.py`, `src/claire_bible/web/pages.py`)**: Standalone page builders (`_build_standalone_workspace_html`, `_build_standalone_shared_html`, `_build_standalone_syndication_html`) embed `theme.css` verbatim via `ui_styles.compose_style_css(ui_styles.DEFAULT_UI_STYLE)` into content-hashed CSS bundles (`workspace`, `syndication`, `share`) recorded in `BUNDLE_ASSETS`. These bundles are immutable and shared by all users. Calling `reload_ui_style_bundles()` rebuilds those bundles and clears localized page caches.
5. **Static serving (`src/claire/api/static_assets.py`)**: `BundleStaticFiles` serves `/static/css/theme.css` as the base token contract with `Cache-Control: public, max-age=0, must-revalidate`, a quoted SHA-256 `ETag` digest prefix, `If-None-Match` (`304 Not Modified`), and `HEAD` support. Override stylesheets are served under `/static/css/styles/<slug>.css` with cache-busting `?v=<etag>` query parameters.
6. **Persistence (Schema v98)**:
   - Server default: `server_settings.default_ui_style` (`src/claire/accounts/ui_style_prefs.py::SERVER_UI_STYLE_KEY`). Defaults to `"default"` when absent or no longer installed. Migrated idempotently from v97 `server_settings.default_ui_theme` if present.
   - Per-user preference: `accounts.ui_style` (`TEXT`, nullable). `NULL` means follow the server default. Migrated idempotently from v97 `accounts.ui_theme` if present.
   - Anonymous preference: `claire_ui_style` cookie (`src/claire/accounts/ui_style_prefs.py::UI_STYLE_COOKIE_NAME`).
7. **Resolution order (`src/claire/accounts/ui_style_prefs.py::resolve_effective_ui_style`)**:
   - **Signed-in request**: `accounts.ui_style` -> `server_settings.default_ui_style` -> `"default"`. A stale `claire_ui_style` cookie is ignored when signed in.
   - **Anonymous request**: `claire_ui_style` cookie -> `server_settings.default_ui_style` -> `"default"`.
8. **Zero-FOUC injection (`src/claire/api/ui_style_middleware.py::UIStyleMiddleware`)**: Runs on `text/html` HTTP responses inside `AuthenticationMiddleware` (alongside `I18nMiddleware` in `src/claire/api/security.py::wrap_web_app`):
   - Skips non-HTML responses, empty/`HEAD` bodies, path `/ns` (RDF vocabulary page), and any response whose `Content-Security-Policy` header contains `sandbox` (sandboxed remote rendition iframes).
   - When the effective style is `"default"`, passes the response body and all original headers (including `ETag`) through unchanged so `If-None-Match`/`304` and `HEAD` behavior stay intact.
   - When the effective style is non-default, replaces any existing `data-ui-style="..."` on `<html>` (or adds it if absent), injects `<link id="claire-ui-style-link" rel="stylesheet" href="/static/css/styles/<slug>.css?v=<etag>"/>` immediately before `</head>` if not already present so the override loads after page bundles and wins the CSS cascade, strips the stale `ETag` header, and updates `Content-Length`.
9. **Client light/dark synchronization (`src/bible/static/js/appbar.js`, `src/bible/static/js/app.js`, `src/bible/static/js/silvercord.js`)**: Light/dark mode toggles (`#color-scheme-btn`, `applyColorScheme()`, `toggleColorScheme()`, `window.toggleClaireColorScheme`) update both `document.documentElement[data-color-scheme]` and `<meta name="color-scheme">` (`"dark"`, `"light"`, or `"light dark"` when cleared to system preference). On startup, `localStorage['claireColorScheme']` auto-migrates once from legacy `localStorage['claireTheme']`. `appbar.js` listens to `storage` events for `claireColorScheme` to sync across browser tabs without write loops, and listens to `matchMedia("(prefers-color-scheme: dark)")` `change` events to notify `window.__CLAIRE_ON_COLOR_SCHEME_CHANGE` when no explicit `claireColorScheme` is stored.
10. **Live canvas token reading (`src/bible/static/js/app.js`, `src/bible/static/js/graph/workspace_controller.js`)**: Graph canvases and the Home mini-map read live CSS custom properties (`--net-bg`, `--fg`, `--muted`, `--border`, `--accent`, `--accent2`, `--proto`, `--remote`, `--fic`, `--graph-node-font`, `--graph-edge`, `--graph-edge-hi`, `--graph-node-border`, `--graph-lit`) via `getComputedStyle(document.documentElement)` with static hex fallbacks for non-DOM tests or missing values, and re-read tokens on color scheme or UI style changes.

---

## 2. Token Reference

All default values below come from `src/bible/static/css/theme.css`.

### Surface Tokens

| Token | Light default | Dark default | Purpose |
| :--- | :--- | :--- | :--- |
| `--bg` | `#ffffff` | `#0e1116` | Primary page background |
| `--bar-bg` | `#f6f8fa` | `#161b22` | Application bar background |
| `--panel-bg` | `#f6f8fa` | `#10151c` | Secondary panel and recessed section background |
| `--docs-bg` | `#f6f8fa` | `#10151c` | Document list pane background |
| `--card-bg` | `#ffffff` | `#161b22` | Card surface background |
| `--detail-bg` | `#ffffff` | `#0e1116` | Detail pane background |
| `--net-bg` | `#ffffff` | `#0e1116` | Graph canvas and mini-map background |
| `--chip-bg` | `#eaeef2` | `#1f2937` | Chip and subtle pill background |
| `--hover` | `#eef1f4` | `#161b22` | Interactive hover surface |
| `--active` | `#ddf4ff` | `#1f2937` | Active or selected row surface |
| `--nodebtn-hover` | `#dde3ea` | `#2a3344` | Hover background for graph node action buttons |
| `--sec-bg` | `#eaeef2` | `#30363d` | Secondary button background |
| `--mark-bg` | `#fff8c5` | `#4d3800` | Highlight mark background |

### Text Tokens

| Token | Light default | Dark default | Purpose |
| :--- | :--- | :--- | :--- |
| `--fg` | `#1f2328` | `#d7dbe0` | Primary foreground text |
| `--muted` | `#656d76` | `#8b949e` | Secondary and metadata text |
| `--sec-fg` | `#24292f` | `#d7dbe0` | Secondary button foreground text |
| `--btn-fg` | `#ffffff` | `#ffffff` | Primary button foreground text |
| `--mark-fg` | `#633c01` | `#ffdf5d` | Highlight mark foreground text |

### Border and Elevation Tokens

| Token | Light default | Dark default | Purpose |
| :--- | :--- | :--- | :--- |
| `--border` | `#d0d7de` | `#2a2f37` | Hairline divider and card border color |
| `--shadow` | `rgba(31,35,40,.28)` | `rgba(1,4,9,.6)` | Elevated dialog and popover shadow color |
| `--detail-width` | `360px` | `360px` | Default document detail panel width |

### Accent and Semantic Tokens

| Token | Light default | Dark default | Purpose |
| :--- | :--- | :--- | :--- |
| `--accent` | `#0969da` | `#58a6ff` | Primary accent, links, and focus outline |
| `--accent2` | `#1a7f37` | `#7ee787` | Secondary accent and positive emphasis |
| `--btn-bg` | `#1f883d` | `#238636` | Primary action button background |
| `--rel` | `#9a6700` | `#d29922` | Relation emphasis color |
| `--warn` | `#9a6700` | `#d29922` | Warning foreground text |
| `--warn-bg` | `#fff8c5` | `#332300` | Warning background surface |
| `--danger` | `#cf222e` | `#f85149` | Error and destructive foreground text (never use `--error`) |
| `--danger-bg` | `#ffebe9` | `#38161a` | Error and destructive background surface |
| `--remote` | `#8250df` | `#c297ff` | Remote or federated layer accent |
| `--remote-bg` | `#fbefff` | `#2a193f` | Remote or federated layer background |
| `--fic` | `#bf3989` | `#f778ba` | Fictional worldview indicator |
| `--fic-bg` | `#ffeff7` | `#38142a` | Fictional worldview background |
| `--proto` | `#7c3aed` | `#a78bfa` | Prototype and inferred-edge indicator |
| `--proto-bg` | `#f5f3ff` | `#241c3d` | Prototype background |
| `--ok` | `#1a7f37` | `#7ee787` | Success foreground text |
| `--ok-bg` | `#dafbe1` | `#0d351d` | Success background surface |

### Graph Canvas Tokens

| Token | Light default | Dark default | Purpose |
| :--- | :--- | :--- | :--- |
| `--graph-node-font` | `#1f2328` | `#d7dbe0` | Graph node and mini-map label text |
| `--graph-edge` | `#c4ccd6` | `#3a4250` | Default graph edge stroke |
| `--graph-edge-hi` | `#1a7f37` | `#7ee787` | Highlighted graph edge stroke |
| `--graph-node-border` | `#d0d7de` | `#2a2f37` | Graph node border stroke |
| `--graph-lit` | `#0969da` | `#ffffff` | Lit or emphasized graph node accent |

### Scrollbar Tokens

| Token | Light default | Dark default | Purpose |
| :--- | :--- | :--- | :--- |
| `--scroll-thumb` | `#8c959f` | `#6e7681` | Scrollbar thumb color |
| `--scroll-track` | `#eaeef2` | `#161b22` | Scrollbar track color |

### Font Tokens

| Token | Default value |
| :--- | :--- |
| `--font-sans` | `'Noto Sans KR','Noto Sans Korean',system-ui,-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif` |
| `--font-serif` | `'Noto Serif KR',Georgia,serif` |
| `--font-mono` | `'D2Coding','D2 Coding','SFMono-Regular',Menlo,Monaco,Consolas,'Liberation Mono',monospace` |

---

## 3. Contributor Single-File Workflow

Contributors add a UI style with a single CSS file. Do not edit `src/bible/static/css/theme.css` or component stylesheets for a custom palette.

1. Copy `src/bible/static/css/styles/_template.css` to `src/bible/static/css/styles/<slug>.css`. The slug must match `^[a-z0-9][a-z0-9_-]{0,47}$`. Files that start with `_` are ignored during discovery.
2. Add `@style-*` metadata comments at the top of the file:

```css
/* @style-name: My Style */
/* @style-description: Short summary of the palette. */
/* @style-author: Your Name */
/* @style-version: 1.0.0 */
```

3. Override tokens in three blocks so explicit toggles and system dark-mode preference both work:
   - `:root { ... }` for light defaults
   - `[data-color-scheme="dark"] { ... }` for explicit dark mode
   - `@media (prefers-color-scheme: dark) { :root:not([data-color-scheme="light"]) { ... } }` for zero-JS and system dark mode
4. Use `src/bible/static/css/styles/warm-paper.css` (editorial warm-paper palette) or `src/bible/static/css/styles/clean-slate.css` (flat-slate visual prototype palette with blue primary accents) as reference implementations.
5. Verify validation, contrast, route behavior, and lint rules:

```bash
.venv/bin/pytest -q tests/test_ui_styles.py tests/test_ui_style_web_routes.py tests/test_biome_lint.py
npx playwright test e2e/ui_style_override.spec.js
```

Note: The UI style test suite validates every discovered built-in style in `src/bible/static/css/styles/*.css` (skipping `_*.css`) against both `validate_style_css()` and `check_style_contrast()`, and runs without environment variables.

---

## 4. Web UI Controls and API Endpoints

UI styles are configured in the Web UI. Environment variables are not used to activate UI styles.

### Server Default (Administrator)

- **Console page**: `/admin/server`, card `#server-ui-style` (client controller `src/bible/static/js/console_ui_style.js`).
- **Endpoint**: `PUT /api/admin/server/ui-style` (`src/claire/api/accounts_routes/server.py::ADMIN_SERVER_UI_STYLE_PATH`). Requires an administrator session (`404` otherwise) and same-origin request (`403` otherwise).
- **Request body**: `{"ui_style": "<slug>"}`. Returns `400` (`invalid_request` or `invalid_ui_style`) for unknown or malformed values.
- **Response body**: `{"ui_style": "<slug>", "styles": [...], "href": "<url>|null"}`.
- **Persistence and audit**: Writes `server_settings.default_ui_style` and records `admin_audit` action `server.ui_style.update` with `old` and `new` values.
- **Read endpoint**: `GET /api/admin/server` includes `ui_style` and `ui_styles`.

### Per-User and Anonymous Selection

- **Console page**: `/account/profile`, card `#settings-ui-style` (switch to follow the server default, plus a style picker when disabled).
- **Signed-in API**: `GET /api/me` returns `ui_style` (`null` when following the server default), `server_ui_style`, `effective_ui_style`, and `ui_styles`. `PATCH /api/me` accepts `{"ui_style": "<slug>" | null}`, persists `accounts.ui_style`, and sets or clears the `claire_ui_style` cookie.
- **Public cookie/session API**: `POST /api/ui-style` (`src/claire/api/accounts_routes/me.py::UI_STYLE_API_PATH`) accepts `{"ui_style": "<slug>" | null}`. When signed in, it updates the account preference and syncs the cookie. When anonymous, it sets or clears the `claire_ui_style` cookie. It returns `ui_style`, `effective_ui_style`, and `href`.

Changes take effect on the next HTML response immediately (no server restart and no bundle rebuild required). `console_ui_style.js::applyUiStyle` also updates `document.documentElement.dataset.uiStyle` and `<link id="claire-ui-style-link">` in place right after save.

---

## 5. Security and Accessibility Rules

- **Blocked CSS constructs**: `validate_style_css()` rejects `</style`, `<script`, `@import`, `javascript:`, `expression(`, `var(--error)`, and `color-mix(in oklch` (case-insensitive checks where applicable).
- **Path safety**: Style discovery rejects invalid slugs and skips any resolved path that escapes its parent directory.
- **WCAG 2.1 AA contrast**: `check_style_contrast()` enforces a contrast ratio of at least `4.5:1` for `--fg` on `--bg`, `--fg` on `--card-bg`, `--fg` on `--panel-bg`, and `--btn-fg` on `--btn-bg` in both light and dark modes (supporting `#rgb`, `#rrggbb`, `light-dark()`, and single-level `var()` lookups). Keep `--muted` readable on `--bg` and `--card-bg` as well.
- **Forced Colors Mode**: Base `theme.css` keeps `@media (forced-colors: active)` fallbacks using `ButtonBorder`, `CanvasText`, and `Highlight`. Style override files must not remove or defeat those rules.
- **Color-scheme synchronization**: Templates declare `<meta name="color-scheme" content="light dark"/>`. `theme.css` maps meta content back to CSS `color-scheme` with `:root:has(> head > meta[name="color-scheme"][content="dark"|"light"])`, and `appbar.js`, `app.js`, and `silvercord.js` keep `<meta name="color-scheme">` synchronized whenever `data-color-scheme` changes.
- **Biome static rules**: Never use `var(--error)` (use `var(--danger)` instead) and never use `color-mix(in oklch, ...)`.
