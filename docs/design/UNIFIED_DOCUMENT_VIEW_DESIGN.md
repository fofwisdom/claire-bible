# Unified Document View Across Workspace, Silvercord, and Syndication (`UNIFIED_DOCUMENT_VIEW_DESIGN`)

- **Document Identifier**: `DESIGN-UNIFIED-DOC-VIEW-20261203`
- **Status**: Implemented (`DQ1=A`, `DQ2=A`, `DQ3=A`, `DQ4=B`, `DQ5=A`; verified against `HEAD e4aa3d10`, `SCHEMA_VERSION = 95`): `src/bible/static/css/doc_view.css` and `src/bible/static/js/doc_view.js` (`ClaireDocView`) are unified across Workspace (`src/bible/templates/index.html`), Silvercord (`src/bible/templates/share.html`), and Syndication (`src/bible/templates/syndication.html`), and `src/claire/api/usercontent.py::create_usercontent_app` serves sandboxed document bodies with `doc_view.css` and `.doc-content`.
- **Date**: 2026-12-03
- **Base commit**: `56f9049a`
- **Visual prototype**: [`prototypes/unified_document_view_prototype.html`](prototypes/unified_document_view_prototype.html)
- **Related**: [`SILVERCORD_RENDERING_DESIGN.md`](SILVERCORD_RENDERING_DESIGN.md), [`DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md`](DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md), [`HOME_OVERVIEW_AND_CONTEXT_PANEL_DESIGN.md`](HOME_OVERVIEW_AND_CONTEXT_PANEL_DESIGN.md), [`FEDERATION_REMOTE_READING_DESIGN.md`](FEDERATION_REMOTE_READING_DESIGN.md), [`ASCIIDOC_ENHANCEMENT_DESIGN.md`](ASCIIDOC_ENHANCEMENT_DESIGN.md), [`../implementation/DOCUMENT_FORMAT.md`](../implementation/DOCUMENT_FORMAT.md) (§3.2), [`../implementation/PERMALINKS.md`](../implementation/PERMALINKS.md) (§3), [`../implementation/FEDERATION.md`](../implementation/FEDERATION.md), [`../implementation/WEBUI.md`](../implementation/WEBUI.md) (§6, §12), [`../implementation/GLOSSARY.md`](../implementation/GLOSSARY.md)

## 1. Owner request and goal

Owner request (2026-12-03):

> 문서 뷰의 렌더링이 일관되지 않은 문제.
>
> 문서 뷰는 현재의 유저 홈에서 시작하여 실버코드 및 신디케이션에서도 표시하도록 확장되어왔습니다. 뷰를 호출할 때마다 각각의 렌더링으로 구현하여 UX가 일관되지 않습니다. 텍스트의 렌더링 서식 기준은 문서 홈을 따르고, 시각 요소를 위한 배치들은 신디케이션과 실버코드 페이지에서도 장점을 흡수하여 통합 경험을 구현해야 합니다.
>
> 이를 위해 시각 프로토타입과 함께 설계를 진행합시다.

**Goal.** Replace the three independent document view renderers in User Home (Workspace), Silvercord, and Syndication with one shared rendering layer (`doc_view.css` + `doc_view.js`). Use the User Home document reader as the authoritative baseline for text formatting, AsciiDoc blocks, math, highlights, entity marks, provenance badges, and the heading rail. Absorb the strongest visual and structural traits of Silvercord (centered reading measure, customizable rendition picker, `+1`, lazy long-body deferral) and Syndication (serif/sans toggle, framed `초록` callout, compact contextual header, clickable entity chip bar) into one consistent experience.

---

## 2. Current state audit (`[code]`)

Each host currently builds and styles the document surface in its own files, with duplicated helpers that have drifted apart.

| Area | User Home / Workspace (`index.html`, `reader.css`, `reader.js`, `app.js`, `workspace.css`) | Silvercord (`share.html`, `silvercord.css`, `silvercord.js`) | Syndication (`syndication.html`, `syndication.css`, `syndication_live.js`) | Usercontent Sandbox (`src/claire/api/usercontent.py`) |
| :--- | :--- | :--- | :--- | :--- |
| **CSS & typography baseline** | Loads `reader.css`, `workspace.css`. `#reader .rbody .doc-content` sets `font-size: var(--read-fs, 16px)` and `line-height: 1.75` (`reader.css:55-56`). | Loads `reader.css` without `#reader` ancestor, so `.doc-content` drops to `14px` (`reader.css:55`). Does not load `workspace.css`. | Does NOT load `reader.css`. Redefines `.doc-content` in `syndication.css:368-388` (`15px`, `line-height: 1.78`, `h2` `1.24em`). | Links `reader.css:623`, but wraps HTML in `<article class="cb-document-content">` (`usercontent.py:626`) instead of `.doc-content`. |
| **Paragraph justification & indent** | `.doc-content > p` applies `text-align: justify; text-indent: 1em` (`reader.css:59`). | `deferLongBody()` (`share.html:457-478`) wraps body sections under `h2` inside `<div class="sc-body-part">`. Body paragraphs cease to be direct children of `.doc-content`, so `초록` keeps `text-indent: 1em` and `justify` while the body loses both. | `syndication.css:375` sets `.doc-content p { margin: 0.68em 0 }` with no `text-indent` and no `justify`. | No `.doc-content` wrapper, so `reader.css` rules do not match. |
| **Highlight `<mark>` styling** | `workspace.css:348` styles `mark` with `--mark-bg` (`#fff8c5` / `#4d3800`) and `--mark-fg` (`#633c01` / `#ffdf5d`). | `workspace.css` is absent, so `<mark>` falls back to the browser default bright yellow (`#ffff00`) with black text even in dark mode. | `sanitizeContentHtml()` (`syndication_live.js:245`) omits `mark` from `ALLOWED_TAGS` and strips all `<mark>` highlights. | Server sanitizer keeps `<mark>`, but `reader.css` does not define `.doc-content mark`. |
| **AsciiDoc blocks & KaTeX** | Full `.admonitionblock`, `.quoteblock`, `.colist`, `.imageblock`, `.mathblock`, `a.xref` (`reader.css:75-101`), `DOMPURIFY_OPTS` (`doc_content.js:18-21`), and `applyMathRendering` with KaTeX (`doc_content.js:28-74`). | Same `reader.css`, `doc_content.js`, and KaTeX assets (`share.html:26-29, 43`). | Does NOT load `doc_content.js` or KaTeX. Custom `sanitizeContentHtml` (`syndication_live.js:240-260`) omits `<math>` tags. No AsciiDoc admonition/mathblock/colist CSS rules. | Static HTML without KaTeX runtime; lacks `.doc-content` class. |
| **Font size & family controls** | `A−` / `A+` (`12–28px`, persisted in `claireReadFS`, `reader.js:99-110`). No `고딕`/`명조` toggle. | None (`share.html` has no font size or font family controls). | `A−` / `A+` + `고딕`/`명조` (`sans`/`serif`) persisted in per-KB `claire_synd_prefs_v2:*` (`syndication_live.js:17-18, 492-494`). | Fixed reader styling. |
| **Metadata & provenance badges (`docMetaHtml`)** | `reader.js:485-651` renders origin link, raw/transcript/presentation links, parser/truncation tags, `source-badge` (`원문 보존`), and `model-badge` (`gemini-4-hydrogen-high`). | `share.html:127-318` keeps an outdated copy of `docMetaHtml` that lacks `source-badge` and `model-badge`. | `syndication_live.js:498-503` renders `.tt-art-meta` (`theme · author · time · type · open source`), with no parser/truncation/source/model badges. | Not applicable (body frame only). |
| **Summary (`초록`) framing** | Plain `.rsection` (`초록`) + `.doc-content` (`reader.js:821-826`). | Plain `.sec` (`초록`) + `.doc-content` (`share.html:354-358`). | Tinted left-accent `.tt-summary-callout` (`syndication.css:388`, `syndication_live.js:466`), but displays raw `Claire 적재 초록 (doc_...)` prefix and plain escaped string without `.doc-content` formatting or entity marks. | Not applicable. |
| **Rendition (`정리본`) selector & label** | `app.js:7729-7939` monkey-patches `renderReader` to prepend `#ws-rendition-bar` above `#rbody` with a plain `<select>` and `+ 정리본 추가` popover, while `#rbody` still prints the legacy `상세` section heading (`reader.js:830`). | `share.html:360-628` places an inline `.sc-rendition-bar` directly between `초록` and body with customizable `<select>` (`appearance: base-select`), `+1`, `+ 정리본 추가` native `popover`, and provenance subline (`기본 · v3 · FoW · 2026. 12. 3.`). | No rendition switcher or add control, even though `hydrateLiveDocument()` (`syndication_live.js:1219-1241`) already fetches `kb.document`. | Renders the requested rendition HTML directly. |
| **Heading rail (`cb-heading-rail`)** | `updateReaderRail()` (`reader.js:876-1074`) tracks `.rbody` container scroll. | `updateSharedRail()` (`share.html:657-869`) is a duplicated copy tracking `window` scroll. | Absent. | Absent. |
| **Entity marks (`::highlight`)** | `applyEntityMarks()` (`reader.js:1847-2183`) runs automatically on `renderReader` and updates `#rlegend`. | `applySilvercordEntityMarks()` (`silvercord.js:313-565`) duplicates the logic, omits `#rlegend`, and only runs after the user opens the graph panel (`SD2`). | Absent. Clickable entity chips sit in `.tt-entity-bar` at the bottom (`syndication_live.js:475-481`). | Absent. |
| **STT transcript modal** | `openSttReader()` (`reader.js:1077-1284`). | Duplicated `openSttReader()` (`share.html:872-1060`). | Absent. | Not applicable. |

---

## 3. Design Principles & Absorbed Strengths

1. **Text Formatting Baseline (from User Home / Workspace).**
   - All hosts render document bodies and `초록` through one canonical `.doc-content` ruleset (`16px` default `--doc-fs`, `1.75` line-height, `word-break: keep-all`, `text-align: justify` + `text-indent: 1em` on body paragraphs, full AsciiDoc block styles, `--mark-bg`/`--mark-fg` highlight tokens, `DOMPURIFY_OPTS`, and KaTeX math rendering).
   - Fix the Silvercord `.sc-body-part` regression uniformly by targeting `:is(.doc-content, .doc-content > .sc-body-part) > p` while keeping image-only paragraphs at `text-indent: 0`.
   - Standardize provenance metadata (`docMetaHtml` with `source-badge`, `model-badge`, parser/STT/VLM/truncation tags), the elastic diamond heading rail (`cb-heading-rail`), CSS Custom Highlight entity marks (`::highlight(claire-entity)`), and the STT transcript modal.

2. **Layout & Visual Strengths Absorbed from Silvercord.**
   - **Optimal Reading Measure**: Constrain wide reading canvases to `max-width: 780px` centered in the stage (responsive via CSS Container Queries `@container doc-stage`), preventing 120+ character lines in Workspace and Syndication 2-pane mode.
   - **Inline `정리본` Control & Provenance Subline**: Place the `정리본` bar directly between `초록` and the body using the customizable `<select>` (`appearance: base-select`) with native fallback, `+1` toggle (on Silvercord), `+ 정리본 추가` native `popover`, and one clean provenance line (`기본 · v3 · FoW · 2026. 12. 3.`). Remove the redundant `상세` heading (`DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md` Section 4 Note 1).
   - **Long-Body Deferral**: Use `deferLongBody` (`content-visibility: auto` on `.sc-body-part.is-deferred` below the first viewport) in all hosts so large documents stay fast while headings remain exposed to the rail and browser Find-in-Page.
   - **Zero-Leak Privacy Boundary (`SD2`)**: Preserve `SILVERCORD_RENDERING_DESIGN.md` SD2 strictly: initial `#docdata` on Silvercord omits `nodes` and internal `ent_*` IDs; entity marks attach lazily after `/silvercord/{token}/graph` loads.

3. **Layout & Visual Strengths Absorbed from Syndication.**
   - **Shared Typography Controls**: Bring `고딕` / `명조` (`sans`/`serif`) switching alongside `A−` / `A+` to all three hosts (`claireReadFS` and `claireReadFont` stored globally with safe fallback to existing prefs).
   - **Framed `초록` Callout**: Adopt the tinted left-accented callout framing (`border-left: 3px solid var(--accent2)`) for `초록` so readers separate the 1–3 sentence abstract from the body at a glance, while removing the noisy `Claire 적재 초록 (doc_...)` prefix and rendering `초록` with canonical `.doc-content` typography + entity marks.
   - **Contextual Header & Action Strip**: Keep each host's clean header hierarchy (title + source-type pill + compact metadata line) and an optional host action strip (publish/dispatch in Syndication; share/matrix banner in Workspace).
   - **Bottom Entity & Tag Chip Bar**: Expose clickable entity and source-tag chips at the foot of the document when no right-hand Context/Graph panel is open (or always in Syndication).

---

## 4. Unified 6-Zone Document View Anatomy (`UDV1`–`UDV6`)

Every host renders the same ordered 6-zone document surface inside a `.doc-stage` container (`container-type: inline-size`):

| Zone | ID | Component | Visibility Across Hosts |
| :--- | :--- | :--- | :--- |
| **1. Header & Provenance** | `UDV1` | Document `<h1>` + source-type badge + unified reading controls (`A−`, `A+`, `고딕`/`명조`, host icons) + compact context line (KB/author/time on Syndication) + unified `docMetaHtml` origin links and monospace badges (`원문 보존`, model, parser/STT/VLM/truncation). | **All 3 hosts** (Workspace suppresses redundant `<h1>` when already in sticky `#reader .head` or merges cleanly; see §5.3). |
| **2. Host Action Strip** | `UDV2` | Optional host-specific operational bar: Syndication `doc_id` pill, published badge, `다른 테마로 보내기…`, `발행` / `발행 취소`; Workspace inline `#sharebox` and unconfirmed Heatmap Matrix banner. | **Workspace & Syndication** (omitted on Silvercord). |
| **3. `초록` & Auxiliary Notices** | `UDV3` | `초록` callout card (`doc-abstract-card`) with tinted left border (`--accent2`), optional compact counts (`연결 엔티티 N · 관계 M`), canonical `.doc-content` text + entity marks; followed by STT truncation banners and merged `extra_sources` list if present. | **All 3 hosts** (`DQ1` controls callout vs plain section). |
| **4. `정리본` Bar** | `UDV4` | Section label `정리본` + customizable `<select>` (`base-select`) listing local document renditions (plus same-server and remote renditions on Silvercord) + `+1` control (Silvercord) + `+ 정리본 추가` native `popover` (when writable) + provenance subline + live status region. | **All 3 hosts** when `renditions` data exists (`DQ2`, `DQ5`). |
| **5. Canonical Body & Heading Rail** | `UDV5` | `.doc-content` body (sanitized with `DOMPURIFY_OPTS`, `deferLongBody`, `<mark>` with `--mark-bg`/`--mark-fg`, KaTeX, CSS Custom Highlight `claire-entity` / `claire-entity-hover`) + right-edge elastic diamond `cb-heading-rail` synchronized with container or window scroll. | **All 3 hosts**. |
| **6. Document Footer** | `UDV6` | Clickable Entity/Tag chip bar (`doc-footer-entities`, `DQ4`), Entity Mark dotted-underline legend (`doc-mark-legend` when marks are active), and host footnote (`share.foot` on Silvercord). | **All 3 hosts** (chip bar visibility governed by `DQ4`). |

---

## 5. Technical Architecture & Module Boundaries

### 5.1 Shared CSS (`src/bible/static/css/doc_view.css`)

Create one stylesheet `src/bible/static/css/doc_view.css` bundled into `GRAPH_HTML`, `_SHARED_HTML`, and `SYNDICATION_HTML` in `src/bible/web/pages.py`:

1. **Variables & Container Scope**:
   - `.doc-stage`: sets `container-type: inline-size; container-name: doc-stage; --doc-fs: 16px;` and `.doc-stage.font-serif .doc-content { font-family: 'Noto Serif KR', 'Noto Serif Korean', Georgia, 'Times New Roman', serif; }`.
   - `.doc-shell`: `max-width: 780px; margin: 0 auto; padding: 20px 42px 64px 24px;` (collapsing cleanly inside `@container doc-stage (max-width: 560px)` to `padding: 14px 34px 40px 14px`).
2. **Canonical `.doc-content` Rules (moved from `reader.css` & `workspace.css`)**:
   - Move `.doc-content` typography, `.doc-content mark { background: var(--mark-bg); color: var(--mark-fg); padding: 0 .15em; border-radius: 2px; }`, AsciiDoc blocks (`.admonitionblock`, `.quoteblock`, `.colist`, `.imageblock`, `.mathblock`, `a.xref`, `.lead`), `::highlight(claire-entity)`, `::highlight(claire-entity-hover)`, `.docmeta` / badges, `.stt-trunc-banner`, `.cb-heading-rail`, and `#sttmodal` into `doc_view.css`.
   - Replace `.doc-content > p` with `:is(.doc-content, .doc-content > .sc-body-part) > p { text-align: justify; text-align-last: start; text-justify: auto; text-indent: 1em; }` and `:is(.doc-content, .doc-content > .sc-body-part) > p:has(> img:only-child), :is(.doc-content, .doc-content > .sc-body-part) > p:has(> a:only-child > img:only-child) { text-indent: 0; }`.
   - Keep `reader.css` containing only Workspace layout rules (`#reader`, `#presentationwrap`, `#matrixwrap`, `#streamwrap`, `.center-head-bar`) so `tests/test_graphview.py` assertions on `GRAPH_HTML` and `_SHARED_HTML` continue to pass unchanged.
   - Add `.doc-content` to `<article class="cb-document-content doc-content">` in `src/claire/api/usercontent.py:626` and link `doc_view.css` so sandboxed remote/static document frames share identical typography.

### 5.2 Shared Controller (`src/bible/static/js/doc_view.js`)

Create `src/bible/static/js/doc_view.js` exposing `window.ClaireDocView` (with CommonJS export for unit tests) built on `ClaireDocContent` (`doc_content.js`):

- **Reading Preferences (`getReadingPrefs`, `setReadFS`, `toggleReadFont`)**:
  - Persists `claireReadFS` (`12–28`, default `16`) and `claireReadFont` (`"sans"` | `"serif"`, default `"sans"`) in `localStorage` and applies `--doc-fs` + `.font-serif` to `.doc-stage`.
  - When Syndication changes `A−`/`A+` or `고딕`/`명조`, both `claireReadFS`/`claireReadFont` and `claire_synd_prefs_v2:*` update together.
- **Unified Renderers**:
  - `renderDocMetaHtml(dc, opts)`: single source of truth for origin link, raw file link, STT link, Presentation PDF link, parser/encoding/scanned/bundle/STT/CC/VLM badges, `source-badge` (`원문 보존`), and `model-badge`.
  - `renderAbstractHtml(dc, opts)`: renders `초록` callout (or plain section per `DQ1`), missing-summary regeneration prompt when writable, and compact entity/relation counts.
  - `renderRenditionBar(config)`: renders customizable `<select>` (`base-select`), `+1` slot, `+ 정리본 추가` native `popover`, and provenance line. Accepts callbacks (`onSelectLocal`, `onSelectRemote`, `onAddRendition`, `onPlusOne`) so Workspace switches in-memory, Silvercord navigates/swaps remote iframe, and Syndication switches in-memory or fetches missing renditions.
  - `renderDocumentBody(container, dc, opts)`: sanitizes `detail_html` with `DOMPURIFY_OPTS` (preserving `<mark>` and MathML), runs `deferLongBody`, and runs `applyMathRendering`.
- **Shared Behaviors**:
  - `attachHeadingRail(opts)`: supports both `scrollMode: "container"` (Workspace `#rbody` and Syndication `.tt-reader-pane`) and `scrollMode: "window"` (Silvercord `#srail`), reusing one position calculation and drag-scrub state machine.
  - `attachEntityMarks(opts)`: extracts and unifies `collectCandidates`, `findMarkableTextNodes`, `markAtPoint`, `CSS.highlights` (`claire-entity`, `claire-entity-hover`), and hover/click callbacks (`onHoverEntity`, `onClickEntity`).
  - `openSttModal(dc)`: shared STT transcript viewer, search, and timestamp copy controller.

### 5.3 Host Adapters & Backend Payload Alignment

1. **User Home / Workspace (`reader.js`, `app.js`, `index.html`)**:
   - Remove the `renderReader` monkey-patch and `#ws-rendition-bar` injection from `app.js:7729-7939`.
   - Move `고딕`/`명조` toggle next to `A−`/`A+` in `#reader .head .rtools`, and mount `ClaireDocView` inside `#rbody` so `초록`, `정리본`, body, heading rail, and footer entity chips render through the unified pipeline.
   - Preserve `id="rbody"`, `id="rrail"`, `id="rlegend"`, and `#reader .head` DOM contracts expected by `e2e/workspace.spec.js`.
2. **Silvercord (`share.html`, `silvercord.js`)**:
   - Remove the inline copies of `docMetaHtml`, `deferLongBody`, `bindRenditionBar`, `updateSharedRail`, and `openSttReader` from `share.html` (~700 lines) and remove duplicate entity-mark logic from `silvercord.js:313-565`.
   - Render via `ClaireDocView` inside `#wrap` (`scrollMode: "window"`), adding `A−`/`A+` and `고딕`/`명조` controls to the document header row (preserving `.sc-bar` simplicity and mobile bottom bar).
   - Keep `SD2` privacy intact: initial `#docdata` still has zero `nodes`; `silvercord.js` calls `docView.setEntities(data.ring1)` only after `/silvercord/{token}/graph` is fetched.
3. **Syndication (`syndication.html`, `syndication_live.js`, `pages.py`)**:
   - Add KaTeX CSS/JS, `doc_content.js`, `doc_view.css`, and `doc_view.js` to `syndication.html` and `_build_standalone_syndication_html()` in `src/bible/web/pages.py`.
   - Remove custom `.doc-content` overrides (`syndication.css:368-388`) and strip-heavy `sanitizeContentHtml` (`syndication_live.js:240-260`).
   - In `hydrateLiveDocument()` (`syndication_live.js:1219-1241`), store full `kb.document` metadata (`docMeta` flags, `extraction_model`, `renditions`, `missing_renditions`, `can_add_renditions`, `extra_sources`, `is_stt`, `transcript_segments`) on the cached `doc` object so `ClaireDocView` renders the full provenance badges, `정리본` bar, STT modal, and heading rail inside `.tt-reader-pane`.
   - In 2-pane mode (`data-layout="two-panel"`), keep `.tt-article-card` / `.doc-shell` centered at `780px` instead of expanding `max-width: none` (`syndication.css:79`).

### 5.4 Compatibility & Privacy Constraints

- **CSS Contract Tests (`tests/test_graphview.py`)**: Tests checking `.doc-content pre code`, `.doc-content table`, `.doc-content pre`, and `text-align: justify` in `GRAPH_HTML` and `_SHARED_HTML` continue to pass because `pages.py` inlines `doc_view.css` into both bundles. Update selector assertions only if a selector intentionally changes to `:is(.doc-content, .doc-content > .sc-body-part) > p`.
- **Zero-Emoji Rule (`tests/test_ui_line_icons.py`)**: All controls in `doc_view.js` use `ClaireIcons.svg(...)` inline SVG line icons only.
- **Silvercord Privacy (`SD2`)**: Never auto-fetch `/silvercord/{token}/graph` on page load solely for entity marks; keep graph fetch strictly on user panel open.

---

## 6. Implementation Phases & Verification Plan

| Phase | Scope | Key deliverables |
| :--- | :--- | :--- |
| **U1** (Shared Core) | Extract shared CSS & JS renderer | `src/bible/static/css/doc_view.css`, `src/bible/static/js/doc_view.js`; bundle into `src/bible/web/pages.py` for `GRAPH_HTML`, `_SHARED_HTML`, `SYNDICATION_HTML`; align `usercontent.py` class name. |
| **U2** (Workspace) | Migrate Workspace reader | Update `reader.js`, `index.html`, and remove rendition monkey-patch from `app.js`; add `고딕`/`명조` toggle; retire legacy `상세` body heading. |
| **U3** (Silvercord) | Migrate Silvercord page | Refactor `share.html` and `silvercord.js` to call `ClaireDocView`; remove duplicated inline JS; verify `.sc-body-part` paragraph indent/justify, `--mark-bg` `<mark>` styling, and `SD2` graph isolation. |
| **U4** (Syndication) | Migrate Syndication reader | Update `syndication.html`, `syndication.css`, `syndication_live.js` to mount `ClaireDocView` with KaTeX, provenance badges, heading rail, entity marks, and `정리본` picker; remove redundant `doc_id` prefix from `초록`. |

**Planned verification after U1–U4:**
- **Unit tests**: Verify `GRAPH_HTML`, `_SHARED_HTML`, and `SYNDICATION_HTML` all embed `doc_view.css` and `doc_view.js` (`tests/test_graphview.py`, `tests/test_syndication_route.py`); test `ClaireDocView` module contracts (XSS sanitization preserving `<mark>` and MathML, `docMetaHtml` badge parity, `claireReadFS`/`claireReadFont` persistence); run `tests/test_ui_line_icons.py`, `tests/test_silvercord_rendering.py`, and `tests/test_permalinks.py`.
- **E2E tests (Playwright)**: Cross-view consistency spec verifying identical computed `font-size`, `line-height`, `text-indent`, `<mark>` colors, KaTeX rendering, `docMetaHtml` badges, `정리본` switching, and `cb-heading-rail` navigation across Workspace, Silvercord (including `.sc-body-part` and `SD2` privacy), and Syndication (3-pane & 2-pane), plus existing `e2e/workspace.spec.js`, `e2e/silvercord_rendering.spec.js`, and `e2e/renditions.spec.js`.

---

## 7. Owner Decisions (`DQ1`–`DQ5`) — Confirmed

Confirmed owner decisions (2026-12-03):
- **`DQ1=A`**: `초록` rendered as a tinted left-accent callout card (`.doc-abstract-card`, `border-left: 4px solid var(--accent2)`) with canonical `.doc-content` typography and entity marks (no raw `doc_...` ID prefix).
- **`DQ2=A`**: Unified `정리본` bar placed inline between `초록` and the body on all 3 views; legacy `상세` body heading retired.
- **`DQ3=A`**: Centered `max-width: 780px` reading column via `@container doc-stage` in wide containers, fluid in narrow panes.
- **`DQ4=B`**: Bottom Entity & Tag chip bar (`doc-footer-entities`) shown in Syndication only.
- **`DQ5=A`**: Syndication supports reading, switching templates, and adding local renditions (`+ 정리본 추가`).

| ID | Topic | Confirmed Choice | Summary |
| :--- | :--- | :--- | :--- |
| **DQ1** | **Visual framing of `초록`** | **A** | Tinted left-accent callout card (`.doc-abstract-card`, `--accent2`) with canonical `.doc-content` typography and entity marks (without raw `doc_...` ID prefix). |
| **DQ2** | **Placement of the `정리본` bar** | **A** | Inline between `초록` and body on all 3 views; legacy `상세` body heading retired. |
| **DQ3** | **Reading width in wide containers** | **A** | Centered `max-width: 780px` column via `@container doc-stage`, fluid in narrow panes. |
| **DQ4** | **Bottom Entity & Tag chip bar (`doc-footer-entities`)** | **B** | Shown in Syndication only. |
| **DQ5** | **Syndication `정리본` capabilities** | **A** | Read, switch templates, and add local renditions (`+ 정리본 추가`) directly in `/syndication`. |
