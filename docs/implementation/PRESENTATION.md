# Presentation Implementation Reference

> **Status: Sealed for redesign (2026-12-15).** Slide presentations are temporarily sealed across the runtime surface. All presentation routes in `src/claire/api/server.py` stay mounted for route and credential-scope contracts and return `410 Gone` (`cache-control: no-store`); `src/claire/api/usercontent.py` returns `404 Not Found` (`cache-control: no-store`) and `None` for presentation bindings and viewing tokens; `src/claire/store/queries.py` returns `has_presentation = False` and `presentation_status = None`; `src/claire/cli.py` fails closed with exit code `4` on `claire presentation` and rejects `--presentation`; `POST /kb`, `PATCH /kb/{number}/`, and `PATCH /@{u}/` reject `presentation_enabled=true` with `400` (`presentation_sealed`) and serialize `"presentation_enabled": false`; and `src/bible/static/js/app.js` and `src/bible/static/js/manage_panels.js` disable and hide presentation UI controls. Database schema (`document_presentations`, `knowledge_bases.presentation_enabled`), `src/bible/slides/`, and `src/claire/extract/presentation_service.py` remain on disk as reference for the redesign.

Basis: commit d15ae8e0 (2026-11-16). Readers: agents that change the slide presentations of documents. Design principles: [`LLM_PRESENTATION_AUTHORING_AND_COMPOSITION_DESIGN.md`](../design/LLM_PRESENTATION_AUTHORING_AND_COMPOSITION_DESIGN.md). Commands: [`COMMANDS.md`](COMMANDS.md) §3.11.

This document tells what the code does now. Use file paths and function names as anchors; find them with `grep -n "<name>" <file>`. Evidence tags: **[code]** (examined in the source at the basis commit), **[decision]** (owner decision), **[unverified]**.

## 1. Overview

A presentation is a reveal.js slide deck of one document. It has two stages:

1. **Composition.** The LLM writes a new AsciiDoc deck with speaker notes from the body of the document. This stage costs LLM tokens.
2. **Compilation.** `asciidoctor-revealjs` converts the deck to one HTML file. This stage does not call the LLM.

**[code]** `PresentationService` in `src/claire/extract/presentation_service.py` runs the two stages through `SlideRendererPort` (`src/claire/core/ports.py`, backed by `src/bible/slides/`): `compose_presentation`, `compile_presentation`, and `get_or_create_presentation` (composition only when no valid deck exists, then compilation). The mechanical split of the body into slides does not exist; compilation without a composed deck fails.

## 2. Storage

- **[code]** Table `document_presentations` in `claire.db`, one row per `(document_id, kb_id)` (`src/claire/store/db.py`). Each helper takes `kb_id` as a required argument and reads or changes only the row of that knowledge base. Columns: the deck (`presentation_adoc`), `content_hash` (SHA-256 of the body at composition), `adoc_hash`, `cache_key` (SHA-256 of `adoc_hash:theme:transition`), `theme` (default `night`), `transition` (default `slide`), `slide_count`, `file_path`, `file_size`, `status`, `error_message`, `authoring_provider`, `authoring_model`, `prompt_version`, `compose_duration_ms`, `compile_duration_ms`, `created_at`, `updated_at`. Helpers: `save_document_presentation`, `save_presentation_adoc`, `get_document_presentation`, `get_presentation_adoc`, `update_document_presentation_status`.
- **[code]** Files: `<data_dir>/presentations/<kb_id>/<document_id>.adoc` (the deck) and `<data_dir>/presentations/<kb_id>/<document_id>.html` (the compiled page), from `presentation_file` in `src/claire/extract/presentation_service.py`. `data_dir` comes from the theme settings; `get_settings_for_kb` changes only the database path, so all themes use the same `presentations` folder with one subfolder for each knowledge base. The document ID must have the form `doc_` and 12 lowercase hexadecimal digits (`is_document_id` in `src/claire/ontology/base.py`, the form that `new_id("doc")` makes); another value gives `ValueError`, so a path cannot leave the folder.
- **[code]** Old flat layout (`<data_dir>/presentations/<document_id>.*`): at each start, `relocate_flat_presentation_files` (called from `app_lifespan` in `src/claire/api/server.py`) moves each such file to the folder of the knowledge base of its document (`documents.kb_id`) and writes the new path to `document_presentations.file_path`. A file whose name is not a document ID, whose document is not in the database, or whose new path is in use stays where it is, with a warning in the log. An error does not stop the start.
- **[code]** `slide_count` is the count of `== ` and `=== ` lines plus one.

## 3. States

| Status | Meaning |
| :--- | :--- |
| `composing` | The LLM writes the deck. |
| `authored` | A deck exists, not compiled (`--no-compile`, or `PUT .../adoc` with `recompile: false`). |
| `compiling` | `asciidoctor-revealjs` runs. |
| `ready` | The HTML file exists. |
| `stale` | The body changed after the composition, or the deck is not valid for the current prompt. |
| `failed` | Composition or compilation failed. `error_message` has the scrubbed error. |

- **[code]** `set_document_detail` sets the presentation of the document to `stale` when it stores a new body.
- **[code]** A deck is valid only when it has `authoring_provider`, `presentation_adoc`, and `prompt_version` equal to `PRESENTATION_PROMPT_VERSION` (`pres-v2`, `src/claire/extract/prompts.py`). `get_presentation_metadata` reports `ready` with an invalid deck as `stale` and sets `is_ready`.
- **[code]** A request without a row reports `not_created`.
- **[code]** `document_detail` (`src/claire/store/queries.py`) gives `has_presentation` and `presentation_status` to the reader.

## 4. Composition

- **[code]** `compose_presentation_prompt_adoc` (`src/claire/extract/prompts.py`) asks for an AsciiDoc reveal.js deck (the prompt text is Korean; it names no output language):
  - one message per slide, with a conclusion sentence as the slide title;
  - a layout of headline, visual (image, table, quote, admonition, or code), and evidence;
  - at least two tables and two admonitions in the deck;
  - horizontal slides (`==`) for topics and vertical slides (`===`) for details;
  - `[.notes]` speaker notes on all slides;
  - the reveal.js header attributes, a 16:9 page of 1280 x 720;
  - no Markdown;
  - about `slide_budget - 2` to `slide_budget + 4` slides (at least 4).
- **[code]** Providers: `compose_presentation` in `GeminiProvider` and the mock provider (`src/claire/extract/`).
- **[code]** The source text is `detail`, or `raw_text` when `detail` is empty. A document without both fails.
- **[code]** The provider is the provider of the account that owns the theme (`provider_context`). A member theme needs the tier feature `presentation` (`require_feature`); the effort is clamped (`clamp_effort`). See [`PROVIDERS.md`](PROVIDERS.md).
- **[code]** Concurrency: one composition at a time per process (`_PRES_SEMAPHORE`, a one-thread executor). Requests with the same `kb_id:document_id:theme:transition` wait for the running job (`_PRES_IN_FLIGHT`). The deduplication key of the compiler also has the knowledge base.
- **[code]** `compose_presentation` and `get_or_create_presentation` read the document only in the knowledge base of the service (`WHERE id = ? AND kb_id = ?`); a document of another knowledge base gives `KeyError`. The theme and the transition are checked before the LLM call.

## 5. Compilation

- **[code]** `prepare_presentation_adoc_for_compile` (`src/bible/slides/preprocessor.py`) sets the reveal.js header attributes: theme, transition, `revealjs_center: false`, 1280 x 720, margin 0.04, PDF options, `highlight.js`, `icons: font`, `customcss` (`/static/css/reveal-claire.css`), and `revealjsdir` (`/static/vendor/reveal.js`). It changes `include::`, `sys::`, and `eval::` lines to comments. The deck source (from a user or from the LLM) is not trusted:
  - The theme must be in `PRESENTATION_THEMES` (the files of `static/vendor/reveal.js/dist/theme/`) and the transition in `PRESENTATION_TRANSITIONS` (`none`, `fade`, `slide`, `convex`, `concave`, `zoom`); else `ValueError` (`validate_presentation_style`, also on `SlideRendererPort`). The routes check the values first and give 400 `invalid_presentation_style`.
  - A passthrough block (`++++`) becomes a literal block (`....`), so its content shows as text.
  - A block attribute line with the style `pass`, `stem`, `latexmath`, or `asciimath`, with `subs=`, or with an attribute reference becomes a comment.
  - Inline `pass:` macros, math macros, `+++`, `$$`, and `{set:` become character references outside listing, literal, and comment blocks. The content of those blocks does not change.
  - An attribute entry stays only when its name is in a short allowed set (author, dates, description, captions, and similar) or is a reveal.js option (`revealjs_*`, not `revealjs_plugins*`) with a plain token value (`[A-Za-z0-9./_-]`). Other attribute entries (for example `docinfo`, `stylesheet`, `highlightjsdir`, `stem`, `allow-uri-read`, `safe-mode`) become comments.
- **[code]** `compile_presentation_html` (`src/bible/slides/converter.py`) runs `asciidoctor-revealjs` (or `asciidoctor -r asciidoctor-revealjs -b revealjs`) with the deck on standard input, safe mode `secure`, `allow-uri-read!`, a reduced environment, and a timeout of 30 seconds. At most two compilations run at the same time. The output goes to a temporary file, gets the HUD (Section 6), and replaces the final file.
- **[code]** `compile_presentation` returns the existing record without work when the deck, the theme, and the transition did not change, the status is `ready`, and the file exists.
- **[code]** Toolchain in the image (`Dockerfile`): `ruby`, gems `asciidoctor ~> 2.0.26` and `asciidoctor-revealjs ~> 5.2.0`. reveal.js 5.1.0 is in `src/bible/static/vendor/reveal.js/`. `claire presentation doctor` reports the compiler path (`find_asciidoctor_executable`).

## 6. Viewer

- **[code]** `inject_hud_toolbar` (`src/bible/slides/hud.py`) adds a toolbar to the compiled page. The toolbar shows the title and the slide coordinates, and has buttons for speaker notes, overview, PDF (reveal.js `print-pdf`), link copy, and full screen. It hides itself until the pointer is near the top. It takes the light or dark theme from the parent page or from the system setting. In an `iframe`, or with `embed=true`, it is hidden. `sanitize_presentation_assets` corrects the reveal.js asset paths and the image paths, and adds `<base href="/">` and the favicon tags (`src/bible/web/favicon.py`).
- **[code]** `GET /p/presentation?id=<document ID>` or `?s=<share token>` (`presentation_page` in `src/claire/api/server.py`) gives the compiled deck. The gate rule is `public`; `_resolve_presentation_target` finds the document by a share token (not hidden, not pending) or by ID in the selected theme, and the document must be visible to the request (below). The route never composes (`allow_compose=False`). When no compiled file exists, `render_unready_presentation_page` (`src/bible/slides/views.py`) shows the status; while the status is `composing`, `compiling`, or `authored`, the page reloads every 4 seconds. A file without the current HUD gets it again before it is served.
- **[code]** The deck never runs with the rights of the app origin:
  - With a usercontent host, the route redirects (303) to `<usercontent origin>/p/presentation?id=<document ID>&token=<viewing token>` (`embed` and `print-pdf` stay). `presentation_viewing_token` (`src/claire/api/usercontent.py`) binds the token to the account and the `visibility_epoch` of the knowledge base, the knowledge base, the document, and an expiry of one hour.
  - Without a usercontent host, the route sends the deck with the policy of `deck_content_security_policy` and `sandbox allow-scripts allow-popups allow-popups-to-escape-sandbox allow-modals` (no `allow-same-origin`): the deck has an opaque origin and cannot read the cookies or the pages of the app.
  - In both cases `script-src` is only `'nonce-<nonce>'`. `nonce_trusted_deck_scripts` (`src/bible/slides/hud.py`, also on `SlideRendererPort`) gives the nonce only to scripts in `<head>` and after the last `</section>` (the reveal.js runtime, the start script, and the HUD), and to such a script with `src` only when the address is a path below `/static/`. A script inside a slide gets no nonce.
- **[code]** The HUD has no inline event handlers (`data-cb-action` and one listener). It accepts `postMessage` only from the parent window: `cb-theme-change` (`dark` or `light`) and `cb-command` (`overview`, `speaker`, `coords`, `print`). It sends `cb-slidechanged` to the parent.
- **[code]** The workspace (`src/bible/templates/index.html`, `src/bible/static/js/reader.js`) has the center tab `presentation`. It shows the page in an `iframe` with `embed=true`. The deck is on another origin, so the toolbar of the workspace sends `cb-command` messages for the overview, the speaker view, the slide coordinates, and the PDF print frame, and sends the theme after each load; it takes `cb-slidechanged` only from the presentation frame. When no deck exists, a writer sees a button that calls `POST /document/presentation/generate?wait=false` and then polls `GET /document/presentation` every 2.5 seconds for at most 120 seconds.
- **[code]** The share page (`src/bible/templates/share.html`) shows a link to `/p/presentation?s=<token>` when `has_presentation` is true.
- **[code]** The `usercontent` host also has `/p/presentation` (`presentation_route` in `src/claire/api/usercontent.py`). The `id` must be a document ID with a knowledge base row; a pending document, a document without a compiled file, and each other value give 404. A document of a knowledge base that is not public, or a hidden document, needs a valid `token` (403 otherwise). It serves `presentations/<kb_id>/<document_id>.html` with `nonce_trusted_deck_scripts`, `deck_content_security_policy` (`frame-ancestors` the app origin and the usercontent origin), `Cache-Control: private, no-store`, and `Referrer-Policy: no-referrer`, and changes the media references (`transform_media_urls_in_html`).

## 7. HTTP API

All routes are in `src/claire/api/server.py`; the access rules are in `src/claire/api/security.py`. Before any file or LLM work, each route checks the ID (`is_document_id`, else 400) and the document (`_resolve_presentation_target`): it must be a document of the selected knowledge base, and a hidden or pending document only for a requester for whom `_sees_hidden` is true (the rule of `GET /document`); else 404. JSON answers have no `file_path`.

| Method and path | Access | Function |
| :--- | :--- | :--- |
| `GET /document/presentation?id=` | `read` | Record of the presentation, or `not_created`. |
| `POST /document/presentation/generate` | `owner` | `get_or_create_presentation`. Parameters in the query or in a JSON body: `id`, `slide_theme`, `transition`, `force`, `wait`. With `wait=false`: 200 with a `ready` record, or 202 and a background task. |
| `POST /document/presentation/compose` | `owner` | Composition, then compilation unless `no_compile`. Parameters: `id`, `focus`, `slide_budget`, `theme`, `transition`, `no_compile`. |
| `POST /document/presentation/compile` | `owner` | Compilation only. Parameters: `id`, `theme`, `transition`, `force` (default true). |
| `GET /document/presentation/adoc?id=` | `read` | The deck as JSON (`presentation_adoc`), only from the row of the knowledge base. There is no read of a file. |
| `PUT /document/presentation/adoc` | `owner` | Stores an edited deck (`authoring_provider` `manual`) and compiles it unless `recompile` is false. |
| `GET /p/presentation` | `public` | The viewer page (Section 6). |

- **[code]** `generate`, `compose`, `compile`, and `PUT .../adoc` also check the tier feature `presentation` of the theme (`_require_theme_feature`).

## 8. Per-Theme Switch

- **[code]** Each theme has `presentation_enabled` (`KnowledgeBaseInfo` in `src/claire/store/knowledge_base.py`, column `themes.presentation_enabled`, default 0). [`THEMES.md`](THEMES.md) tells where theme records are stored.
- **[code]** In single theme mode, theme 0 takes the value from `CLAIRE_PRESENTATION_ENABLED` (default `false`), not from its row (`_load_single_mode_theme0`). The default theme that the code builds (`_build_default_theme`) takes the same value.
- **[code]** Changes: `claire kb define ... --presentation` and `claire kb update <theme> --presentation | --no-presentation`, `POST /kb` and `PATCH /kb/{number}/` (or `PATCH /@{u}/` for the personal knowledge base) with `presentation_enabled`, and the theme panel of the console (`src/bible/static/js/manage_panels.js`). `claire kb list` shows the value.
- **[code]** When the switch is off, every route of Section 7 refuses: the JSON routes give 403 `presentation_disabled`; `/p/presentation` gives 403 with the page of status `disabled`.
- **[code]** When the switch is off, the workspace hides the center tab (`syncPresentationFeatureUI` in `src/bible/static/js/app.js`). If the presentation view is open, it shows the empty banner with the message that the function is off and no generate button; it does not change the view (`reader.js`).
- **[code]** The CLI `claire presentation` does not check the switch. It is the operator path.
- **[code]** The `usercontent` route `/p/presentation` does not check the switch. The app route checks it before it redirects.

## 9. Tests

`tests/test_presentation.py`, `tests/test_presentation_security.py`, `tests/test_e2e_presentation_resilience.py`, `tests/test_theme_presentation_flag.py`, `tests/test_e2e_theme_presentation_toggle.py`, `tests/test_usercontent_security.py`, and the Playwright spec `e2e/presentation_isolation.spec.js`.
