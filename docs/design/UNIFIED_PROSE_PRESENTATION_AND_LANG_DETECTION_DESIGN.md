# Unified Prose Presentation, Content `lang` Propagation, and Deterministic Language Auto-Detection

- **Status**: Proposed (Design & Swarm Handoff; unimplemented)
- **Date**: 2026-12-23
- **Related**: [`AGENTS.md`](../../AGENTS.md), [`../PRINCIPLES.md`](../PRINCIPLES.md), [`DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md`](DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md), [`SILVERCORD_RENDERING_DESIGN.md`](SILVERCORD_RENDERING_DESIGN.md), [`USER_HOME_ACTIVITYPUB_DESIGN.md`](USER_HOME_ACTIVITYPUB_DESIGN.md), [`USER_HOME_THREADS_DESIGN.md`](USER_HOME_THREADS_DESIGN.md), [`FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md`](FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md), [`FEDERATION_REMOTE_READING_DESIGN.md`](FEDERATION_REMOTE_READING_DESIGN.md), [`I18N_DESIGN.md`](I18N_DESIGN.md), [`../implementation/DOCUMENT_FORMAT.md`](../implementation/DOCUMENT_FORMAT.md), [`../implementation/WEBUI.md`](../implementation/WEBUI.md), [`../implementation/FEDERATION.md`](../implementation/FEDERATION.md), [`../implementation/I18N.md`](../implementation/I18N.md), [`../implementation/SCHEMA_VERSIONING.md`](../implementation/SCHEMA_VERSIONING.md), [`../implementation/API_AND_MCP_GUIDE.md`](../implementation/API_AND_MCP_GUIDE.md), [`../implementation/API_HTTP_CONTRACT.md`](../implementation/API_HTTP_CONTRACT.md), [`../implementation/EXTRACTION.md`](../implementation/EXTRACTION.md), [`../implementation/PERMALINKS.md`](../implementation/PERMALINKS.md)

---

## 1. Overview & Architectural Decisions (`D1`–`D4`)

Claire Bible renders prose across seven distinct host surfaces: Workspace (document reader, abstract, entity-panel source summary, document list snippet), Silvercord (document permalink, abstract, local/remote renditions, opinions), Syndication (client timeline, thread focus, feed reader, link reader modal, KB card snippets, publish previews), User Home / Profile (SSR and client-rendered timeline, replies, articles), Standalone Note Permalink, Local Document Iframe (`usercontent.py::render_doc_route`), and Sandboxed Remote Post Iframe (`usercontent.py::remote_item_response`). Currently, typography and language attributes diverge across these surfaces: `doc_view.css` hardcodes `word-break: keep-all` and Korean `text-indent: 1em` regardless of language, preview cards and notes mix `overflow-wrap: anywhere`, `text-justify: inter-character`, `text-wrap: pretty`, and `word-break: keep-all`, several renderers omit `lang` or omit `lang=""` so `<html lang="ko">` leaks into unlabelled foreign/indeterminate content, and note creation falls back to author preferred languages instead of detecting actual text language.

This specification defines four coordinated architectural decisions (`D1`–`D4`) and provides an actionable Swarm implementation handoff (`M1`–`M4`):

- **`D1` — Unified Pure-CSS `.cb-prose` (Card B HWP-Style Typography; No JS Layout Engine)**:
  - Consolidate all prose layout behind a single stylesheet (`src/bible/static/css/prose.css`) using `.cb-prose` and CSS custom properties (`--cb-prose-indent`, `--cb-prose-hyphens`, `--cb-prose-justify`).
  - Adopt Card B HWP-style justification and line breaking (`word-break: normal; overflow-wrap: break-word; line-break: strict; text-align: justify; text-align-last: start; text-justify: inter-word;`) plus progressive-enhancement CSS Text Level 4 `text-autospace: normal`.
  - Reject any JavaScript Canvas or Knuth-Plass custom line-breaking engine; browser-native CSS avoids DOM measurement jitter, accessibility regressions, selection/entity-mark breakage, and CSP/bundle complexity.
  - Keep UI chrome (`html, body` in `src/bible/static/css/theme.css`, navigation bars, buttons, badges, headings, and status placeholders) on `word-break: keep-all` so non-prose UI chrome does not break mid-word.

- **`D2` — `line-clamp` Preview Surfaces & Short 1–2 Line `<p>` Normalization**:
  - Multi-line preview surfaces using `-webkit-box` / `line-clamp` (`.synd-post-text`, `.uh-article-summary`, `#panel .srcsum`, `.docitem p`, `.tt-card-snippet`, `.cl-post-text.clamp-{2,3,5}`, `.uh-rp-parent`, `.uh-rp-mini-body`, `.synd-reply-parent`, `.cl-link-desc`) receive `.cb-prose.cb-prose-clamp`: they share Card B justification, line breaking, and per-language hyphenation while forcing `text-indent: 0`.
  - Preview containers keep single-block inline text directly inside the `-webkit-box` host because nested `<p>` children break WebKit/Blink line clamping.
  - Full-body containers (`.doc-content`, `.uh-post-body`, `.synd-th-body`, `.ni-body`, `.op-post-body`, `.synd-link-reader-body`, `.synd-pv-abstract`, `.synd-pv-page-abstract`, remote iframe `body`) always normalize plain/unstructured text and 1–2 line notes into `<p>...</p>` paragraphs so `.cb-prose p` applies uniformly, while `text-align-last: start` prevents short single-line or final-line notes from stretching across the full column width.
  - Exclude UI-chrome placeholder elements (`.srcsum.srcnone` `"초록 없음"`, `.uh-rp-parent.is-gone`, `.synd-post-cw`, and dispatch-error `.tt-card-snippet`) from `.cb-prose` and `lang=""` isolation so they continue inheriting the UI locale.

- **`D3` — Content `lang` Precedence, Explicit `lang=""` Isolation, Complete Propagation, & Deterministic Zero-LLM Auto-Detection**:
  - **Highest precedence**: Content `lang` always overrides host `<html lang="...">` (UI locale) and user preferred-language settings.
  - **Empty/unknown isolation**: When content language is empty or unknown, every dynamic prose container MUST emit an explicit `lang=""` attribute (never omit `lang`) to block HTML/CSS `:lang()` inheritance from ancestor `<html lang>`, while `.cb-prose [lang]` resets custom properties on nested elements carrying unlisted or empty language tags.
  - **Complete propagation**: Close every omission across DB schema (`documents.summary_lang`, `documents.detail_lang`, `document_renditions.language`, `feed_items.language`), store queries, API v1 `SealedModel` schemas, MCP tools, RSS/Atom feed parsing/storage, `reply_to` excerpts, SSR routes, `usercontent.py` routes, AsciiDoc AOT sanitization, and client JS renderers (including rendition switches and note edit clearing).
  - **Deterministic zero-LLM mechanical auto-detection**: Introduce `src/claire/translation/detect.py` backed by `py3langid>=0.4.0` (universal wheel, embedded quantized model, zero network calls, zero LLM calls) combined with Unicode script/token-mass heuristics and Simplified/Traditional Han disambiguation. Run mechanically as the default on creation and update of notes, documents, summaries, renditions, and feed items (and inbound AP objects lacking a language tag).
  - **Zero backfill**: Existing stored documents, renditions, notes, timeline items, opinions, and feed items with `NULL`/empty `lang` MUST NOT be backfilled by migrations or read queries; they stay `None` (`lang=""`) and receive universal neutral rules.

- **`D4` — Language Profiles & Baseline Widely Available Selectors**:
  - **Korean (`ko`) & Japanese (`ja`)**: `text-indent: 1em`, `hyphens: none` on all paragraphs (HWP & W3C JLREQ).
  - **Chinese (`zh`, `zh-Hans`, `zh-Hant`)**: `text-indent: 2em`, `hyphens: none` on all paragraphs (W3C CLREQ).
  - **Latin print/book style (`en`, `fr`, `de`, `es`, `pt`, `it`, `nl`, `ca`, `gl`, `da`, `sv`, `nb`, `nn`, `no`, `fi`, `is`, `ga`, `cy`, `eu`, `pl`, `ro`, `hu`, `cs`, `tr`, `id`, `vi`)**: first paragraph `text-indent: 0`, continuation `p + p` `text-indent: 1.5em` with zero inter-paragraph vertical margin (`margin-block-end: 0` / `margin-block-start: 0`), restoring first-paragraph indent after an image-only paragraph. European Latin languages (all above except `id`, `vi`) enable `hyphens: auto`.
  - **Universal neutral fallback (`lang=""` or unlisted language)**: `text-indent: 0`, `--cb-prose-cont-indent: 0`, `hyphens: none`, `text-justify: inter-word`, `text-align: justify`, `text-align-last: start`, `word-break: normal`, `overflow-wrap: break-word`, `line-break: strict`, `text-autospace: normal`.
  - **Bare URL link wrapping**: `.cb-prose a[href]` sets `overflow-wrap: anywhere` and render-time-tagged `.cb-prose a.cb-prose-url` sets `word-break: break-all; hyphens: none;` (skipping `@mention`, `#hashtag`, and `xref` links) so long bare URLs break cleanly instead of creating wide justification rivers on the preceding line.
  - **Baseline Widely Available (`G2`)**: Use `:is(:lang(a), :lang(b))` (Baseline Widely Available since 2021) instead of Selectors Level 4 multi-argument `:lang(a, b)` (Newly Available, Chromium 122+), and verify against `biome.json` (`noUnknownProperty: "error"`, `noUnknownPseudoClass: "error"`, `Biome 2.6.9`). `text-autospace: normal` passes `Biome 2.6.9` cleanly and acts as non-breaking progressive enhancement on older engines.

---

## 2. Unified `.cb-prose` CSS Architecture

### 2.1 Stylesheet Delivery & Load Order Across All 7 Host Surfaces

Create `src/bible/static/css/prose.css` and load it immediately after base theme/appbar tokens (`theme.css`, `shared_ui.css`, `appbar.css`) and **before** surface-specific stylesheets (`workspace.css`, `reader.css`, `doc_view.css`, `user_home.css`, `silvercord.css`, `syndication.css`).

| Host Surface | Template / Route | Exact Load Position |
| :--- | :--- | :--- |
| **Workspace** | `src/bible/templates/index.html` + `src/bible/web/pages.py` (`render_workspace_page`; wrapped by `src/claire_bible/web/pages.py::render_workspace_html`) | `<link rel=stylesheet href=/static/css/prose.css/>` (and inline bundle list) immediately after `theme.css` / `shared_ui.css`, before `workspace.css`, `reader.css`, `doc_view.css`, `user_home.css` |
| **Silvercord** | `src/bible/templates/share.html` + `src/bible/web/pages.py` (`_SHARED_HTML`, `render_shared_page`) | Immediately after `theme.css`, before `reader.css`, `doc_view.css`, `silvercord.css` |
| **Syndication** | `src/bible/templates/syndication.html` + `src/bible/web/pages.py` (`render_syndication_page`) | Immediately after `theme.css` / `appbar.css`, before `syndication.css`, `doc_view.css` |
| **User Home / Profile** | `src/claire/api/templates/private_profile.html` | Immediately after `theme.css` / `shared_ui.css`, before `user_home.css` |
| **Note Permalink** | `src/claire/api/templates/note_item.html` | Immediately after `theme.css`, before the page's inline `<style>` block |
| **Local Doc Iframe** | `src/claire/api/usercontent.py::render_doc_route` | Add `<link rel="stylesheet" href="/static/css/theme.css">` and `<link rel="stylesheet" href="/static/css/prose.css">` before `/static/css/reader.css` and `/static/css/doc_view.css` |
| **Sandboxed Remote Iframe** | `src/claire/api/usercontent.py::remote_item_response` & `_REMOTE_STYLE` | Cannot load `/static/css/*` because CSP sets `style-src 'unsafe-inline'` under `sandbox allow-popups` opaque origin; `_load_prose_css()` reads `src/bible/static/css/prose.css` verbatim as the single source of truth inside `_REMOTE_STYLE`, and renders `<body class="cb-prose" lang="{lang}">` |

### 2.2 Canonical Ruleset (`src/bible/static/css/prose.css`)

```css
/* Unified prose presentation (D1, D2, D4; Card B HWP-style). */
/* Reset --cb-prose-* on .cb-prose AND any nested [lang] descendant BEFORE language profiles so outer ko/en rules cannot leak into nested lang="ru", lang="und", or lang="" blocks. */
.cb-prose,
.cb-prose [lang] {
  --cb-prose-indent: 0;
  --cb-prose-cont-indent: 0;
  --cb-prose-hyphens: none;
  --cb-prose-justify: inter-word;
}

.cb-prose {
  word-break: normal;
  overflow-wrap: break-word;
  line-break: strict;
  text-autospace: normal;
}

/* Container query scope only on block prose wrappers (never on <p class="cb-prose cb-prose-clamp">). */
:is(.doc-content, .uh-post-body, .synd-th-body, .op-post-body, .ni-body, body).cb-prose {
  container-type: inline-size;
  container-name: cb-prose;
}

/* Baseline Widely Available language profiles (:is(:lang(...)) avoids Selectors L4 multi-arg :lang(a, b)). */
.cb-prose:is(:lang(ko), :lang(ja)),
.cb-prose :is(:lang(ko), :lang(ja)) {
  --cb-prose-indent: 1em;
  --cb-prose-cont-indent: 1em;
  --cb-prose-hyphens: none;
  hanging-punctuation: allow-end;
}

.cb-prose:is(:lang(zh), :lang(zh-Hans), :lang(zh-Hant)),
.cb-prose :is(:lang(zh), :lang(zh-Hans), :lang(zh-Hant)) {
  --cb-prose-indent: 2em;
  --cb-prose-cont-indent: 2em;
  --cb-prose-hyphens: none;
  hanging-punctuation: allow-end;
}

.cb-prose:is(:lang(en), :lang(fr), :lang(de), :lang(es), :lang(pt), :lang(it), :lang(nl), :lang(ca), :lang(gl), :lang(da), :lang(sv), :lang(nb), :lang(nn), :lang(no), :lang(fi), :lang(is), :lang(ga), :lang(cy), :lang(eu), :lang(pl), :lang(ro), :lang(hu), :lang(cs), :lang(tr), :lang(id), :lang(vi)),
.cb-prose :is(:lang(en), :lang(fr), :lang(de), :lang(es), :lang(pt), :lang(it), :lang(nl), :lang(ca), :lang(gl), :lang(da), :lang(sv), :lang(nb), :lang(nn), :lang(no), :lang(fi), :lang(is), :lang(ga), :lang(cy), :lang(eu), :lang(pl), :lang(ro), :lang(hu), :lang(cs), :lang(tr), :lang(id), :lang(vi)) {
  --cb-prose-indent: 0;
  --cb-prose-cont-indent: 1.5em;
}

.cb-prose:is(:lang(en), :lang(fr), :lang(de), :lang(es), :lang(pt), :lang(it), :lang(nl), :lang(ca), :lang(gl), :lang(da), :lang(sv), :lang(nb), :lang(nn), :lang(no), :lang(fi), :lang(is), :lang(ga), :lang(cy), :lang(eu), :lang(pl), :lang(ro), :lang(hu), :lang(cs), :lang(tr)),
.cb-prose :is(:lang(en), :lang(fr), :lang(de), :lang(es), :lang(pt), :lang(it), :lang(nl), :lang(ca), :lang(gl), :lang(da), :lang(sv), :lang(nb), :lang(nn), :lang(no), :lang(fi), :lang(is), :lang(ga), :lang(cy), :lang(eu), :lang(pl), :lang(ro), :lang(hu), :lang(cs), :lang(tr)) {
  --cb-prose-hyphens: auto;
}

/* Explicit empty lang on .cb-prose itself neutralizes any inherited custom properties. */
.cb-prose[lang=""] {
  --cb-prose-indent: 0;
  --cb-prose-cont-indent: 0;
  --cb-prose-hyphens: none;
  --cb-prose-justify: inter-word;
}

/* Full-body paragraph layout (covers direct <p> and Silvercord .sc-body-part > p). */
.cb-prose p {
  text-align: justify;
  text-align-last: start;
  text-justify: var(--cb-prose-justify);
  text-indent: var(--cb-prose-indent);
  hyphens: var(--cb-prose-hyphens);
}

.cb-prose p + p {
  text-indent: var(--cb-prose-cont-indent);
}

.cb-prose p:has(> :is(img, video, audio, picture, iframe, svg):only-child) + p,
.cb-prose p:has(> a:only-child > :is(img, picture, svg):only-child) + p {
  text-indent: var(--cb-prose-indent);
}

:is(.cb-prose, .cb-prose > .sc-body-part, .cb-prose > article) > p:not(:has(> :is(img, video, audio, picture, iframe, svg):only-child)):not(:has(> a:only-child > :is(img, picture, svg):only-child)):is(:lang(en), :lang(fr), :lang(de), :lang(es), :lang(pt), :lang(it), :lang(nl), :lang(ca), :lang(gl), :lang(da), :lang(sv), :lang(nb), :lang(nn), :lang(no), :lang(fi), :lang(is), :lang(ga), :lang(cy), :lang(eu), :lang(pl), :lang(ro), :lang(hu), :lang(cs), :lang(tr), :lang(id), :lang(vi)):has(+ p) {
  margin-block-end: 0;
}

:is(.cb-prose, .cb-prose > .sc-body-part, .cb-prose > article) > p:not(:has(> :is(img, video, audio, picture, iframe, svg):only-child)):not(:has(> a:only-child > :is(img, picture, svg):only-child)) + p:not(:has(> :is(img, video, audio, picture, iframe, svg):only-child)):not(:has(> a:only-child > :is(img, picture, svg):only-child)):is(:lang(en), :lang(fr), :lang(de), :lang(es), :lang(pt), :lang(it), :lang(nl), :lang(ca), :lang(gl), :lang(da), :lang(sv), :lang(nb), :lang(nn), :lang(no), :lang(fi), :lang(is), :lang(ga), :lang(cy), :lang(eu), :lang(pl), :lang(ro), :lang(hu), :lang(cs), :lang(tr), :lang(id), :lang(vi)) {
  margin-block-start: 0;
}

/* Narrow-column safety fallback: switch justified paragraphs to start alignment below 20em. */
@container cb-prose (max-inline-size: 20em) {
  .cb-prose p {
    text-align: start;
  }
}

/* Clamp / preview modifier: same Card B justification & line breaking, zero first-line indent. */
.cb-prose.cb-prose-clamp,
.cb-prose.cb-prose-clamp p {
  --cb-prose-indent: 0;
  --cb-prose-cont-indent: 0;
  text-align: justify;
  text-align-last: start;
  text-justify: var(--cb-prose-justify);
  text-indent: 0;
  hyphens: var(--cb-prose-hyphens);
}

/* Structural exclusions inside .cb-prose: code, math, tables, headings, lists, quotes, admonitions, media-only lines, and status banners. */
.cb-prose :is(h1, h2, h3, h4, h5, h6, .title, pre, code, kbd, samp, blockquote, ul, ol, li, dt, dd, table, th, td, caption, figcaption, summary),
.cb-prose :is(.listingblock, .literalblock, .mathblock, .stemblock, .quoteblock, .admonitionblock, .verseblock, .colist, .katex-display, .stt-trunc-banner),
.cb-prose :is(.listingblock, .literalblock, .mathblock, .stemblock, .quoteblock, .admonitionblock, .verseblock, .colist, .stt-trunc-banner) p,
.cb-prose :is(blockquote, li, td, th, figcaption, dd) p,
.cb-prose p:has(> :is(img, video, audio, picture, iframe, svg):only-child),
.cb-prose p:has(> a:only-child > :is(img, picture, svg):only-child),
.cb-prose.stt-trunc-banner p {
  text-indent: 0;
  hyphens: none;
}

.cb-prose :is(h1, h2, h3, h4, h5, h6, .title, pre, code, kbd, samp, blockquote, .quoteblock, th, figcaption, summary, .stt-trunc-banner),
.cb-prose :is(blockquote, .quoteblock, pre, code, kbd, samp, .listingblock, .literalblock, .mathblock, .stemblock, .katex-display) p,
.cb-prose p:has(> :is(img, video, audio, picture, iframe, svg):only-child),
.cb-prose p:has(> a:only-child > :is(img, picture, svg):only-child) {
  text-align: start;
}

.cb-prose :is(h1, h2, h3, h4, h5, h6, .title, th, caption, figcaption, summary, .stt-trunc-banner) {
  word-break: keep-all;
  overflow-wrap: break-word;
}

.cb-prose :is(h1, h2, h3, h4, h5, h6, .title, caption, figcaption) {
  text-wrap: balance;
}

.cb-prose :is(code, kbd, samp) {
  line-break: auto;
  overflow-wrap: anywhere;
}

.cb-prose :is(pre, .listingblock pre, .literalblock pre),
.cb-prose pre :is(code, kbd, samp) {
  line-break: auto;
  overflow-wrap: normal;
}

.cb-prose a[href] {
  overflow-wrap: anywhere;
}

.cb-prose a.cb-prose-url {
  word-break: break-all;
  hyphens: none;
}
```

### 2.3 Specificity, Inheritance, and `lang=""` Isolation Proof

The HTML living standard resolves `:lang(X)` against the nearest ancestor element (including the element itself) whose `lang` attribute is non-empty **or explicitly empty (`lang=""`)**. When `lang=""` is present on an element, its language is the empty string ("unknown") and `:lang(...)` stops walking upward to `<html lang="ko">`. Conversely, omitting `lang` completely causes `:lang(ko)` on `<html lang="ko">` to match the unlabelled prose container.

1. **Top-level unlabelled content inside `<html lang="ko">`**:
   - Rendered element: `<div class="uh-post-body cb-prose" lang="">...</div>`.
   - `:lang(ko)` does **not** match `.cb-prose` or its `<p>` children because `lang=""` blocks `<html lang="ko">` inheritance.
   - `.cb-prose` and `.cb-prose[lang=""]` resolve `--cb-prose-indent: 0; --cb-prose-hyphens: none; --cb-prose-justify: inter-word;`.
2. **Top-level omitted `lang` vs mandatory `lang=""` invariant**:
   - Every dynamic prose renderer (server SSR, `usercontent.py`, and client JS) is required to emit `lang="{valid_bcp47}"` when known and `lang=""` when unknown/empty. Even if a static template forgets `lang`, `.cb-prose` itself keeps `--cb-prose-indent: 0` unless an ancestor matches `:lang(...)`, which is why explicit `lang=""` on every prose container is mandatory.
3. **Nested foreign or unlabelled `[lang]` inside `<div class="cb-prose" lang="ko">`**:
   - `.cb-prose [lang]` has specificity `(0, 2, 0)` and precedes `.cb-prose :is(:lang(...))` (also `(0, 2, 0)`).
   - A nested `<blockquote lang="ru">`, `<div lang="und">`, or `<div lang="">` matches `.cb-prose [lang]` (setting `--cb-prose-indent: 0; --cb-prose-hyphens: none;`) and matches **none** of the `:is(:lang(...))` rules, preventing `--cb-prose-indent: 1em` from leaking downward from the `lang="ko"` parent.
   - A nested `<div lang="en">` matches `.cb-prose [lang]` first and then `.cb-prose :is(:lang(en), ...)` later in source order, winning cleanly with `--cb-prose-indent: 0; --cb-prose-hyphens: auto;`.
4. **Structural exclusions inside `.cb-prose`**:
   - Note that `.cb-prose :is(blockquote, li, td, th, figcaption, dd) p` has specificity `(0, 2, 1)` (`> (0, 1, 1)` of `.cb-prose p`), guaranteeing `text-indent: 0; hyphens: none;` inside quotes, list items, table cells, captions, and definition descriptions across all languages.
5. **W3C KLREQ + HWP refinements**:
   - Headings and short structural labels (`h1`–`h6`, `.title`, `th`, `caption`, `figcaption`, `summary`, `.stt-trunc-banner`) restore `word-break: keep-all; overflow-wrap: break-word;` so Korean headings do not break mid-syllable. Headings and captions (`h1`–`h6`, `.title`, `caption`, `figcaption`) also apply `text-wrap: balance;`.
   - Block prose wrappers (`:is(.doc-content, .uh-post-body, .synd-th-body, .op-post-body, .ni-body, body).cb-prose`) declare `container-type: inline-size; container-name: cb-prose;`. `@container cb-prose (max-inline-size: 20em)` switches `.cb-prose p` to `text-align: start;` when measure drops below 20em (proportional to container font size, protecting `A+` scaling and narrow panes without affecting `<p class="cb-prose cb-prose-clamp">`).
   - Inline `code`, `kbd`, and `samp` use `line-break: auto; overflow-wrap: anywhere;` to avoid overflow and preceding-line justification rivers, while `pre`, `.listingblock pre`, `.literalblock pre`, and `pre :is(code, kbd, samp)` preserve `overflow-wrap: normal;`.
   - Standalone media `<p>` exclusions cover `:is(img, video, audio, picture, iframe, svg):only-child` and `a:only-child > :is(img, picture, svg):only-child` (no nested `:has()`) with `text-indent: 0; hyphens: none; text-align: start;` and post-media first-paragraph indent restoration.
   - `blockquote`, `.quoteblock`, `blockquote p`, and `.quoteblock p` use `text-align: start;` to prevent rivers inside narrower indented quote columns.
   - CJK profiles (`ko`, `ja`, `zh`, `zh-Hans`, `zh-Hant`) add `hanging-punctuation: allow-end;` as progressive enhancement for trailing punctuation protrusion on supporting engines.
   - `src/claire/api/usercontent.py::_REMOTE_STYLE` loads `src/bible/static/css/prose.css` verbatim via `_load_prose_css()` as its single source of truth. Unified note/document rules (`D1`/`D4`) and per-surface CJK vertical margins stay unchanged.

### 2.4 Downstream CSS Conflict Removal & `min-width: 0` Preservation

Because `prose.css` loads **before** surface CSS files, equal-specificity declarations in downstream files would silently override `.cb-prose` unless cleaned up. Every prose selector below MUST remove `overflow-wrap: anywhere`, `word-break: keep-all`, `text-justify: inter-character`, `text-wrap: pretty`, and duplicate indent rules, while preserving font sizes, line heights, margins, `-webkit-line-clamp` clamping, and `min-width: 0` on flex/grid containers (`.uh-post`, `.synd-post`, `.synd-th-main`, `.uh-th-main`, `.srcbody`, `.op-post`) so unbroken URLs wrap cleanly via `overflow-wrap: break-word`.

| File & Location | Legacy Declaration to Remove / Replace | Keep Intact |
| :--- | :--- | :--- |
| `src/bible/static/css/theme.css:96` | *(No prose change)* | Keep `html,body{...word-break:keep-all;overflow-wrap:break-word}` for UI chrome (`tests/test_cjk_fonts.py`) |
| `src/bible/static/css/doc_view.css:107-118` | Remove `word-break:keep-all` on `.doc-content`; remove `.doc-content > p`, `.doc-content > .sc-body-part > p` (`text-align:justify;text-align-last:start;text-justify:auto;text-indent:1em`) and their `:has(> img:only-child)` rules (now unified in `prose.css`) | Keep `line-height:1.75`, `font-size`, `overflow-wrap:break-word`, `.doc-content p{margin:.6em 0}`, and heading/table/blockquote/admonition/code/math rules |
| `src/bible/static/css/workspace.css:320` | Replace `#panel .srcsum{...text-justify:inter-character;word-break:normal;overflow-wrap:anywhere...}` with margin/line-height only (`.cb-prose.cb-prose-clamp` provides `text-justify: inter-word; overflow-wrap: break-word; line-break: strict; text-indent: 0`) | Keep `#panel .srcsum` `margin:.35em 0 .2em; line-height:1.6` and `.srcsum.srcnone` UI placeholder styling; keep `.docitem p` clamping |
| `src/bible/static/css/user_home.css:1147, 1152, 1201, 1458, 1507` | Remove `overflow-wrap: anywhere` on `.uh-post-body` (`1147`), `.uh-rp-parent` (`1458`), `.uh-rp-mini-body p` (`1507`), and `text-wrap: pretty` on `.uh-post-body` (`1152`) and `.uh-article-summary` (`1201`) | Keep `font-size`, `line-height`, `p` margins, `-webkit-line-clamp` properties (`.uh-rp-mini-body p` hosts `-webkit-line-clamp: 2`), and `min-width: 0` |
| `src/bible/static/css/syndication.css:277, 714, 727, 764, 882` | Remove `word-break: keep-all; overflow-wrap: anywhere;` on `.cl-post-text` (`277`; CSS-only selector in `syndication.css`), and `overflow-wrap: anywhere` on `.synd-post-text` (`714`), `.synd-reply-parent` (`727`), `.synd-th-body` (`764`), `.synd-link-reader-body p` (`882`) | Keep `font-size`, `line-height`, `p` margins, `-webkit-line-clamp` properties, and `.tt-card-snippet` layout |
| `src/bible/static/css/silvercord.css:173` | Remove `overflow-wrap: anywhere` on `.op-post-body` | Keep `font-size: 13.5px; line-height: 1.6` |
| `src/claire/api/templates/note_item.html:28` | Remove `overflow-wrap: anywhere` on `.ni-body` | Keep `font-size: 1.05rem` and `<link rel="stylesheet" href="/static/css/prose.css"/>` |

### 2.5 Surface Classification, `<p>` Normalization, & UI-Chrome Exclusions

1. **Full-Body Prose Containers (`.cb-prose`, `<p>` wrapping mandatory)**:
   - `.doc-content.cb-prose` (Workspace reader/abstract, Silvercord main/abstract/renditions, Syndication reader/abstract, `usercontent.py::render_doc_route`)
   - `.uh-post-body.cb-prose` (User Home SSR `_render_private_profile_page` and `user_home_ap.js` `segmentsHtml`, `postBodyHtml`, `postItemHtml`)
   - `.synd-th-body.cb-prose` and unclamped `.cl-post-text.cb-prose` (Syndication thread focus, ancestors, replies, client timeline full mode)
   - `.ni-body.cb-prose` (`note_item.html` `#ni-body`)
   - `.op-post-body.cb-prose` (`silvercord_opinions.js` `bodyNode`)
   - `.synd-link-reader-body.cb-prose`, `.synd-pv-abstract.cb-prose`, `.synd-pv-page-abstract.cb-prose` (Syndication link reader & publish preview)
   - `body.cb-prose` inside `usercontent.py::remote_item_response`
   - **1–2 line short note rule**: Plain-text or fallback paths (including `syndication_client.js:921` `segmentsHtml` fallback, `silvercord_opinions.js`, and `user_home_ap.js` `sanitizeHtml` fallback) MUST wrap text in `<p>...</p>` (blank-line `\n\n` split, single `\n` -> `<br>`) so `.cb-prose p` applies Card B justification and language `text-indent`, while `text-align-last: start` ensures short 1-line notes stay left/start-aligned.
2. **`line-clamp` Preview Surfaces (`.cb-prose.cb-prose-clamp`, `text-indent: 0`, single inline text block)**:
   - `.synd-post-text.cb-prose.cb-prose-clamp` (`syndication_client.js:555`, `syndication_feeds.js:217`, `syndication_live.js:1729`)
   - `.cl-post-text.clamp-{2,3,5}.cb-prose.cb-prose-clamp` (`.cl-post-text` and `.cl-link-desc` are CSS-only selectors in `syndication.css` applied wherever rendered)
   - `.uh-article-summary.cb-prose.cb-prose-clamp` (`user_home_ap.js:1047, 1267`)
   - `#panel .srcsum.cb-prose.cb-prose-clamp` (`app.js:2445`, ONLY when `dc.summary` is non-empty)
   - `.docitem p.cb-prose.cb-prose-clamp` (`app.js:3998`)
   - `.tt-card-snippet.cb-prose.cb-prose-clamp` and `.tt-card-snippet.is-full.cb-prose` (`syndication_live.js:1374-1376`)
   - `.uh-rp-parent.cb-prose.cb-prose-clamp`, `.uh-rp-mini-body p.cb-prose.cb-prose-clamp` (note: in `user_home.css:1500-1508` and `user_home_ap.js:1098-1105`, `-webkit-line-clamp: 2` is on `.uh-rp-mini-body p` after `<b>author</b> <span>@handle · time</span>`, so attach `.cb-prose.cb-prose-clamp` and `lang` to the `<p>` child when `!r.sensitive`, NOT the outer `div.uh-rp-mini-body`), `.synd-reply-parent.cb-prose.cb-prose-clamp`, `.cl-link-desc.cb-prose.cb-prose-clamp`
   - Keep single-block inline text inside `-webkit-box` containers rather than inserting `<p>` elements inside them, because nested `<p>` blocks disrupt WebKit/Blink `-webkit-line-clamp` ellipsis truncation.
3. **Explicit UI-Chrome Placeholder Exclusions (NO `.cb-prose`, NO `lang=""` override)**:
   - `#panel .srcsum.srcnone` (`"초록 없음"` in `app.js:2445`)
   - `.uh-rp-parent.is-gone` (`parent_unavailable` UI message in `user_home_ap.js:1084`)
   - `.synd-post-cw` (content-warning summary toggle row in `syndication_client.js:554`)
   - Dispatch-error `<p class="tt-card-snippet">` in `syndication_live.js:1322` (`renderDispatchesStream`)
   - `.doc-content.stt-trunc-banner` warning banners (keep `doc-content` margins/icon styling, excluded from justification/indent via `.cb-prose.stt-trunc-banner p` and `.cb-prose :is(..., .stt-trunc-banner)`).

---

## 3. Content `lang` Propagation & Schema Contracts

### 3.1 Language Normalization, Read Precedence, & Strict No-Backfill Rule

1. **Normalization**: All language tags stored or rendered into DOM `lang="..."` pass a shared BCP-47 normalizer (e.g., `src/claire/federation/notes.py::normalize_language` / client `LANG_RE = /^[A-Za-z]{2,3}(?:-[A-Za-z0-9]{1,8})*$/`) that lowercases primary subtags (`KO` -> `ko`), title-cases 4-letter script subtags (`zh-hans` -> `zh-Hans`, `zh-hant` -> `zh-Hant`), rejects `"und"`/`"mul"`/`"zxx"` as `None`, and maps `None` to `lang=""` at render time.
2. **Document Source vs Summary vs Rendition Language Separation**:
   - A document ingested from an English source (`documents.lang = "en"`) commonly has a Korean summary (`documents.summary_lang = "ko"`) and Korean primary rendition (`documents.detail_lang = "ko"`), plus optional additional renditions (`document_renditions.language`).
   - **Read-time resolution for `document_detail`, `documents_list`, `theme_documents_list`, and `node_detail`**:
     - `lang`: `doc.lang` (nullable, as stored).
     - `summary_language`: `doc.summary_lang` -> verified `meta["lang"]` (only if `translation.scripts.can_be(summary, meta["lang"]) is not False`) -> `doc.lang` (only when `doc.lang` is already non-empty AND `can_be(summary, doc.lang) is not False`) -> `None` (`lang=""`).
     - `content_language`: `doc.detail_lang` -> verified `meta["lang"]` (script-compatible with `detail`) -> `doc.lang` (only when `doc.lang` is already non-empty AND script-compatible with `detail`) -> `None` (`lang=""`).
     - `rendition.language`: `rendition.language` -> `content_language` -> `None` (`lang=""`).
3. **Strict No-Backfill Guarantee (`R4`, `D3`)**:
   - Existing rows in `documents`, `document_renditions`, `federation_notes`, `federation_timeline_items`, `federation_opinions`, and `feed_items` whose stored language column is `NULL` or `""` MUST remain `NULL`/`""`.
   - Read queries, SSR templates, and API serializers MUST NEVER invoke `detect_language()` or guess a fallback language (`"ko"`, `"en"`, author `preferred_languages`) at read time. Existing `tests/test_translation.py:323` explicitly relies on unlabelled DB-inserted Latin notes keeping `language=None`.

### 3.2 Database Schema Additions & Version Bumps (`A3`)

1. **`src/claire/store/db.py`** (`SCHEMA_VERSION`: `98` -> `99`):
   - Idempotent migration adding nullable columns (no `UPDATE` backfill of existing rows):
     - `ALTER TABLE documents ADD COLUMN summary_lang TEXT`
     - `ALTER TABLE documents ADD COLUMN detail_lang TEXT`
     - `ALTER TABLE document_renditions ADD COLUMN language TEXT`
   - Update `insert_document()`, `update_document_content()`, `set_document_detail()`, and document update helpers to persist `lang`, `summary_lang`, and `detail_lang` when supplied.
2. **`src/claire/store/client_db.py`** (`CLIENT_SCHEMA_VERSION`: `27` -> `28`):
   - Idempotent migration adding nullable column (no backfill):
     - `ALTER TABLE feed_items ADD COLUMN language TEXT`
3. Synchronize `docs/implementation/SCHEMA_VERSIONING.md` (`SCHEMA_VERSION = 99`, `CLIENT_SCHEMA_VERSION = 28`).

### 3.3 Complete Inventory of `lang` Propagation Omissions & Required Fixes

| Layer | Verified Files & Symbols | Current Omission / Defect | Required Fix |
| :--- | :--- | :--- | :--- |
| **Store Queries & Renditions** | `src/claire/store/queries.py` (`document_detail`, `documents_list`, `theme_documents_list`, `node_detail`); `src/claire/store/document_renditions.py` (`Rendition`, `_COLUMNS`, `_row`, `_upsert`, `store_additional`) | Omit `lang`, `summary_language`, and `content_language` in document/node queries; `Rendition` omits `language` column and field. | Select `lang, summary_lang, detail_lang, meta` and return `lang`, `summary_language`, `content_language` in `document_detail`, `documents_list`, `theme_documents_list`, and `node_detail` (`documents` items, both `docs_brief=True` and `False`). Add `language: str | None = None` to `Rendition`, `_COLUMNS`, `_row`, `_upsert`, and `store_additional`. |
| **API v1, Graph, OpenAPI & MCP** | `src/claire/api/v1/schemas.py` (`DocumentListItem`, `DocumentDetailResponse`, `ThemeDocumentItem`, `DocumentRenditionItem`, `UpdateDocumentRequest`, `UpdateDocumentResponse`, `EntitySourceDocument`, `FeedItemSummary`); `src/claire/api/v1/documents.py` (`update_document`), `kbs.py`, `graph.py`, `federation.py`, `openapi.py`; `src/claire/api/mcp_tools.py` | Language fields omitted; `EntitySourceDocument` and `FeedItemSummary` inherit `SealedModel` (`extra="forbid"`), so adding fields to store dicts without schema updates raises Pydantic `ValidationError`; `update_document` (`documents.py:609-656`) has no `lang` field or validation. | Add optional `lang: str | None = None`, `summary_language: str | None = None`, `content_language: str | None = None` to `DocumentListItem`, `DocumentDetailResponse`, `ThemeDocumentItem`, and `EntitySourceDocument`; add `language: str | None = None` to `DocumentRenditionItem` and `FeedItemSummary`; add optional `lang: str | None = None` to `UpdateDocumentRequest` and `UpdateDocumentResponse`. In `update_document`, include `lang` in the `model_fields_set` empty-body check/error message, normalize valid BCP-47 tags (mapping `""`/`None` to `None`, rejecting invalid tags with `400 invalid_lang`), persist via `dbm`, and return `lang` in `UpdateDocumentResponse`. Update `graph.py` entity document builder, `federation.py` feed item builder, `mcp_tools.py` (`doc_get` / `doc_list` / `entity_get` outputs), `openapi.py`, `docs/implementation/openapi.yaml`, `API_AND_MCP_GUIDE.md`, and `API_HTTP_CONTRACT.md` (`B5`). |
| **RSS / Atom / JSON Feed Pipeline** | `src/claire/feeds/parse.py` (`FeedItem`), `src/claire/store/feeds.py` (`ITEM_COLUMNS`, `_item_dict`, `store_items`), `src/claire/api/usercontent.py` (`load_feed_item`), `src/claire/api/accounts_routes/feeds.py` (`_item_view`) | `FeedItem` omits feed/item `<language>` / `xml:lang`; `ITEM_COLUMNS` (`feeds.py:31`) and `store_items` omit `language`; `load_feed_item` hardcodes `"language": None`; `_item_view` strips `language` via explicit key whitelist. | Parse optional explicit feed/item language in `feeds/parse.py`; add `"language"` to `ITEM_COLUMNS` in `store/feeds.py`, resolve/store `language` in `store_items`, and return it in `_item_dict`; select `i.language` in `load_feed_item`; include `"language"` in `_item_view`. |
| **Reply-To Parent Excerpt Payloads** | `src/claire/accounts/user_home.py` (`_build_reply_to`), `src/claire/api/accounts_routes/federation.py` (`_reply_to_view`) | `reply_to` dict omits `"language"`, so `.uh-rp-parent` and `.synd-reply-parent` cannot isolate or profile the parent excerpt's language. | Include `"language": entry.get("language")` / `parent.language` on `reply_to` dict payloads. |
| **Federation, Collection & Opinions Backend** | `src/claire/api/federation_routes.py` (`_verified_text_language`, `published_text_languages`), `src/claire/api/federation_collection_routes.py` (line `238`), `src/claire/api/federation_opinion_routes.py` | `_verified_text_language` appends `+ ["ko"]` even when `doc_lang` is `None`, causing unlabelled stored Korean documents (`lang=NULL, summary_lang=NULL, detail_lang=NULL`) to receive `"ko"` at read time (`R4` violation); `published_text_languages` and `federation_collection_routes.py:238` ignore `summary_lang`/`detail_lang`/`rendition.language`; inbound AP/opinion ingestion leaves omitted AP language untagged on new items. | In `published_text_languages` and `federation_collection_routes.py:238`, check stored `summary_lang` / `detail_lang` / `rendition.language` first; when absent, if `doc_lang` is `None`/empty, `_verified_text_language` MUST return `None` (NEVER append `["ko"]` when `doc_lang` is empty, so unlabelled rows stay `None` -> `lang=""`); keep `[doc_lang, "ko"]` script-mismatch check ONLY when `doc_lang` is already non-empty (preserving pre-v99 non-null cross-lingual fixtures like `tests/test_user_home_threads.py:899-902` and `tests/test_federation_routes.py:1134-1139`). On inbound AP/opinion storage, run `detect_language` only when the AP object omits `@language`/`contentMap` completely (`None` if indeterminate). |
| **SSR User Home, Note Permalink & Silvercord/Doc Detail Routes** | `src/claire/api/server.py` (`_render_private_profile_page`, `_note_item_page`, `document_detail_route`, `_document_permalink_page`, `permalink_remote_rendition_route`) | 1) `_render_private_profile_page` emits `<div class="uh-post-body">` with no `lang`;<br>2) `_note_item_page` omits `lang` on `#ni-body` when `note.language` is empty;<br>3) `document_detail_route` and `_document_permalink_page::_renditions` omit `language` on each rendition dict;<br>4) `_document_permalink_page` omits `summary_language`;<br>5) `_document_permalink_page` (`server.py:8664-8671`) calls `_verified_text_language(plain_for_lang, doc_lang)` (appending `+ ["ko"]`), leaking `"ko"`/`1em` indent onto unlabelled Korean documents on Silvercord, and `permalink_remote_rendition_route` guesses `"ko"` via `can_be(plain, "ko")` when `rendition.language` is empty. | 1) Emit `<div class="uh-post-body cb-prose" lang="{esc(item.get('language') or '')}">`;<br>2) Always emit `class="ni-body cb-prose" lang="{esc(note.language or '')}"`;<br>3) Include `"language"` on every rendition dict in `document_detail_route` and `_document_permalink_page::_renditions`;<br>4) Populate `doc_for_page["summary_language"]` via the §3.1 read-precedence chain;<br>5) Remove `_verified_text_language` from `_document_permalink_page` (`server.py:8664-8671`) and resolve `content_language` via exact read precedence (`selected.language` -> `doc.detail_lang` -> verified `meta["lang"]` -> script-compatible non-null `doc.lang` -> `None` -> `lang=""`); also remove the `"ko"` guess in `permalink_remote_rendition_route` (`None` -> `lang=""`). |
| **Usercontent Sandbox Routes** | `src/claire/api/usercontent.py` (`sanitize_usercontent_html`, `remote_item_response`, `load_public_remote_rendition`, `render_doc_route`, `render_feed_route`, `render_remote_rendition_route`) | 1) `sanitize_usercontent_html` omits `"lang"` from `custom_attrs["*"]`;<br>2) `render_doc_route` hardcodes `<html lang="ko">` and lacks `theme.css` / `prose.css`;<br>3) `load_public_remote_rendition` (`usercontent.py:520`) selects only `iri, domain, template, body_html` (omitting `language`) and `render_remote_rendition_route` guesses `"ko"` when empty;<br>4) `render_feed_route` passes `language=None`;<br>5) `remote_item_response` omits `.cb-prose` and `_REMOTE_STYLE` Card B rules. | 1) Add `"lang"` to `sanitize_usercontent_html` `custom_attrs["*"]`;<br>2) Resolve document/rendition language (`lang` or `""`), emit `<html lang="{esc(lang)}">`, link `theme.css` + `prose.css`, and render `<article class="cb-document-content doc-content cb-prose" lang="{esc(lang)}">`;<br>3) Add `language` to `load_public_remote_rendition` SQL `SELECT` and returned dict (`{"body_html": ..., "language": ...}`), and remove `"ko"` guess in `render_remote_rendition_route` (preserving `tests/test_fep22cd_translations.py:495`);<br>4) Pass `item["language"]` in `render_feed_route`;<br>5) Render `<body class="cb-prose" lang="{esc(lang)}">` with Card B / `[lang]` / `:is(:lang(...))` rules in `_REMOTE_STYLE`. |
| **AsciiDoc AOT Renderer** | `src/bible/adoc/aot.py` (`_RENDERED_ATTRIBUTES`) | `_RENDERED_ATTRIBUTES["*"] = {"class", "id"}` strips inline `lang` attributes during `nh3` sanitization. | Add `"lang"` to `_RENDERED_ATTRIBUTES["*"]`. |
| **Client JS: Document & Silvercord Views** | `src/bible/static/js/doc_view.js` (`renderAbstractHtml`, `renderBodyHtml`), `src/bible/static/js/reader.js`, `src/bible/static/js/silvercord.js`, `src/bible/static/js/syndication_live.js` (`buildFullDocPayload`, `mountUnifiedReader`, `renderStreamAndReader`, `previewOtherHtml`, `previewClaireHtml`, `previewPublicHtml`) | `renderAbstractHtml` omits `lang` completely; `renderBodyHtml` omits `lang` when empty; `reader.js` (`onSelectLocal`) and `syndication_live.js` (`buildFullDocPayload`, `onSelectLocal`) do not update `content_language` from selected `entry.language` on rendition switch; `syndication_live.js` previews and `.tt-card-snippet` omit `.cb-prose` and `lang`. | Always emit `.cb-prose` + `lang="{validTag || ''}"` in `renderAbstractHtml` (`summary_language || lang`) and `renderBodyHtml` (`content_language || lang`); update `content_language` from `entry.language` on rendition switches (`reader.js`, `syndication_live.js`, `silvercord.js`); add `.cb-prose` / `.cb-prose-clamp` + `lang` to `syndication_live.js` summaries/snippets/previews while excluding dispatch-error `.tt-card-snippet` in `renderDispatchesStream`. |
| **Client JS: Workspace Panel & Doc List** | `src/bible/static/js/app.js` (`.srcsum`, `.docitem p`) | Neither attaches `.cb-prose.cb-prose-clamp` nor emits `lang` / `lang=""`. | For non-empty `dc.summary`, emit `<p class="srcsum cb-prose cb-prose-clamp" lang="{summary_language || lang || ''}">` (leave `.srcsum.srcnone` `"초록 없음"` untouched without `.cb-prose` or `lang=""`). Add `class="cb-prose cb-prose-clamp" lang="{summary_language || lang || ''}"` on `.docitem p`. |
| **Client JS: User Home** | `src/bible/static/js/user_home_ap.js` (`segmentsHtml`, `postBodyHtml`, `postItemHtml`, reply context, `.uh-rp-mini-body p`, federated items) | `segmentsHtml` omits `lang=""` when empty; `postBodyHtml` (`lines 302, 306`) omits `lang` and `.cb-prose`; `Article` summary sets `lang` only on translation; `Note` and federated items omit `item.language`; `.uh-rp-parent` and `.uh-rp-mini-body p` (`lines 1098-1105`) omit `lang`. | Pass `lang` into `postBodyHtml(safeHtml, lang)`; attach `.cb-prose` / `.cb-prose-clamp` and ALWAYS emit `lang="{validTag || ''}"` on `.uh-post-body`, `.uh-article-summary`, `.uh-rp-parent` (excluding `.is-gone` UI message), and `.uh-rp-mini-body p` (when `!r.sensitive`). |
| **Client JS: Syndication Client, Feeds & Compose** | `src/bible/static/js/syndication_client.js` (`replyLineHtml` at `476`, `rowContentHtml`, `segmentsHtml`), `src/bible/static/js/syndication_feeds.js`, `src/bible/static/js/syndication_compose.js` | `rowContentHtml` sets `lang` only when translated; `segmentsHtml` 1-line fallback `<p>` omits `lang` and `.cb-prose`; `.synd-reply-parent` (`replyLineHtml`) and feed `.synd-post-text` omit `lang`; `syndication_compose.js` edit mode skips `body.language` when cleared to `""` (`if (language) body.language = language;`). | Always emit `.cb-prose` / `.cb-prose-clamp` + `lang="{validTag || ''}"` on `.synd-post-text` (excluding `.synd-post-cw`), `.cl-post-text`, `.synd-th-body` (wrapping fallback in `<p>`), `.synd-reply-parent` (`replyLineHtml`), and feed rows; in `syndication_compose.js` edit mode, send `body.language = language || null`. |
| **Client JS: Silvercord Opinions & Note Page** | `src/bible/static/js/silvercord_opinions.js` (`bodyNode`, `bootNoteTranslation`) | `bodyNode` omits `lang=""` when `opinion.language` is empty; `bootNoteTranslation` calls `body.removeAttribute("lang")` when restoring an unlabelled original note. | Add `.cb-prose` to `.op-post-body`; always call `setAttribute("lang", validTag || "")` (never `removeAttribute("lang")`). |

---

## 4. Deterministic Non-LLM Mechanical Language Auto-Detection

### 4.1 Library Choice & Python 3.15 Compatibility

- **Locked Dependency**: **`py3langid>=0.4.0`** (BSD-3-Clause) added to `pyproject.toml` `dependencies` and locked in `uv.lock`.
  - Ships a pure-Python universal wheel (`py3-none-any.whl`) with an embedded quantized Naive Bayes character n-gram model (no runtime network download, no Rust/C compiler needed in `Dockerfile` `python:3.15.2-slim`), depending only on `numpy>=2.0.0` (`numpy 2.5.5` with `cp315` wheels is already locked in `uv.lock`).
  - *Rejected alternatives*: `lingua-language-detector 2.2.0` ships prebuilt wheels only up to `cp314` without `abi3` (requiring `rustc`/`cargo` absent in `Dockerfile`); `langdetect` relies on non-deterministic random n-gram sampling with mutable global `DetectorFactory.seed`.
- **Thread-Safe Immutable Initialization API (`py3langid>=0.4.0`)**:
  - `py3langid`'s `LanguageIdentifier` stores its subset mask (`set_languages(...)`) as mutable state on the identifier instance. Calling `langid.classify()` globally across threads is NOT safe when narrowing candidate sets.
  - Initialize immutable, module-level, script-scoped identifiers at import time using the verified `py3langid 0.4.0` file-loader API:
    ```python
    from py3langid.langid import LanguageIdentifier, MODEL_FILE

    def _build_identifier(langs: tuple[str, ...]) -> LanguageIdentifier:
        ident = LanguageIdentifier.from_model_file(MODEL_FILE, norm_probs=True)
        known = set(ident.labels)
        valid = [code for code in langs if code in known]
        assert len(valid) == len(langs), f"Unsupported py3langid labels: {set(langs) - known}"
        ident.set_languages(valid)
        return ident
    ```
  - **Norwegian ISO code in `py3langid 0.4.0`**: `py3langid` uses `"no"` (`nb` was merged into `no` in the model label set). Exclude `"nb"` from `set_languages(...)` and validate every restricted code tuple against `ident.labels` at initialization time, while CSS in `prose.css` retains `:is(..., :lang(nb), :lang(nn), :lang(no), ...)` so both stored `"nb"`/`"nn"`/`"no"` tags render with `hyphens: auto`.
  - Instantiate immutable per-script identifiers (`_LATIN_IDENT`, `_CYRILLIC_IDENT`, `_ARABIC_IDENT`, `_DEVANAGARI_IDENT`) once; subsequent `.rank(cleaned_text)` calls read immutable numpy arrays and are lock-free and 100% deterministic across threads.

### 4.2 Module Contract: `src/claire/translation/detect.py`

Expose three pure, deterministic, zero-I/O, zero-LLM functions:

1. `strip_for_language_detection(text: str, *, format: str = "plain") -> str`
   - Normalizes input (`unicodedata.normalize("NFC", text or "")`) and strips non-linguistic markup/tokens before counting letters or invoking `py3langid`:
     - **`format="html"`**: remove `<pre>...</pre>`, `<code>...</code>`, `<math>...</math>`, `<script>...</script>`, `<style>...</style>` blocks completely, strip remaining `<...>` tags, and unescape HTML entities (`html.unescape`).
     - **`format="adoc"`**: remove fenced source/listing/literal/stem/latexmath blocks (`----\n...\n----`, `++++\n...\n++++`, `....\n...\n....`), AsciiDoc attribute lines (`^:[A-Za-z0-9_-]+:.*$`), comment lines (`^//.*$`), block option lines (`^\[(?:source|stem|latexmath|listing|literal)[^\]]*\]$`), inline macros (`stem:[...]`, `latexmath:[...]`, `pass:[...]`, `image::...[...]`, `xref:...[...]`), inline code spans (`` `...` ``), and leading heading markers (`^=+\s+`).
     - **Common social/web noise**: strip `https?://\S+`, email addresses, `@user@domain` / `@user` mentions, `#hashtags` (when ASCII/numeric or tag-only), and collapse repeated whitespace.
2. `detect_language(text: str, *, format: str = "plain") -> str | None`
   - **Step 1 — Empty / Non-Letter Gate**: After `strip_for_language_detection`, count Unicode letters (`unicodedata.category(ch).startswith("L")`). If letter count is `0` (pure numbers, emoji, punctuation, URLs, code/math blocks), return `None` (`lang=""`).
   - **Step 2 — Script Census & Token Mass**: Count characters and whitespace-delimited alphabetic tokens across Unicode script families: `Hangul`, `Kana` (Hiragana + Katakana), `Han` (CJK Unified/Compatibility Ideographs), `Latin`, `Cyrillic`, `Arabic`, `Greek`, `Thai`, `Hebrew`, `Armenian`, `Georgian`, `Devanagari`.
   - **Step 3 — Mixed-Script Technical Prose Rule (CJK + Latin)**:
     - Compute `tok_ko` (fraction of alphabetic tokens containing >= 1 `Hangul` character), `tok_ja` (fraction containing `Kana`), and `tok_han` (fraction containing `Han`).
     - **Korean (`"ko"`)**: If `Hangul >= 2` AND `Hangul >= Kana` AND (`tok_ko >= 0.30` OR `Hangul * 2.5 >= Latin`): return `"ko"`.
     - **Japanese (`"ja"`)**: If `Kana >= 2` AND (`tok_ja >= 0.25` OR `(Kana + Han) * 2.5 >= Latin`): return `"ja"`.
     - **Chinese (`"zh-Hans"` / `"zh-Hant"` / `"zh"`)**: If `Han >= 2`, `Hangul == 0`, `Kana == 0`, and (`Han * 2.5 >= Latin` or `tok_han >= 0.30`):
       - Disambiguate Simplified vs Traditional Han using deterministic disjoint Simplified-only vs Traditional-only Unihan character sets:
         - `simp_hits >= 2 and simp_hits > trad_hits * 2` -> `"zh-Hans"`
         - `trad_hits >= 2 and trad_hits > simp_hits * 2` -> `"zh-Hant"`
         - Otherwise -> `"zh"` (matches CSS `:is(:lang(zh), :lang(zh-Hans), :lang(zh-Hant))` -> `2em` indent).
     - Note how this preserves quoted foreign tokens: `"The Korean greeting 안녕하세요 is formal"` has `Hangul=5, Latin=26, tok_ko=1/6=0.167` (`5*2.5=12.5 < 26`), so it does **not** misclassify as Korean and proceeds to Step 5 (`"en"`). Conversely, `"TypeScript의 Discriminated Union과 Exhaustiveness Check를 쓰는 이유"` has `Hangul=11, tok_ko=5/8=0.625`, cleanly returning `"ko"`.
   - **Step 4 — Single-Language Unambiguous Scripts**:
     - If `Greek` (`"el"`), `Thai` (`"th"`), `Hebrew` (`"he"`), `Armenian` (`"hy"`), or `Georgian` (`"ka"`) has `>= 3` letters and `>= 0.70` of total letters, return that tag directly.
   - **Step 5 — Same-Script Statistical Disambiguation (`py3langid` with `norm_probs=True`)**:
     - Require `>= 12` dominant-script letters AND `>= 3` alphabetic words; shorter snippets such as `"OK"`, `"README"`, `"Test API"`, `"Bonjour"` (single word) return `None` (`lang=""`) rather than guessing on insufficient evidence (`C1`).
     - Select the script-scoped immutable identifier (`_LATIN_IDENT` restricted to `("en", "fr", "de", "es", "pt", "it", "nl", "ca", "gl", "da", "sv", "no", "fi", "is", "ga", "cy", "eu", "pl", "ro", "hu", "cs", "tr", "id", "vi")`, `_CYRILLIC_IDENT` restricted to `("ru", "uk", "bg", "sr")`, `_ARABIC_IDENT` restricted to `("ar", "fa", "ur")`, `_DEVANAGARI_IDENT` for `("hi", "mr", "ne")`).
     - Evaluate `ranked = ident.rank(cleaned_text)` (`norm_probs=True` yields calibrated `[0.0, 1.0]` posteriors):
       - Short band (`12 <= dominant_letters < 25`): require `p1 >= 0.90` and `(p1 - p2) >= 0.45`.
       - Standard band (`dominant_letters >= 25`): require `p1 >= 0.75` and `(p1 - p2) >= 0.25`.
       - Below threshold or tie -> **indeterminate -> return `None`** (`lang=""`).
3. `resolve_content_language(explicit: str | None, text: str, *, format: str = "plain") -> str | None`
   - If `explicit` is non-empty and valid via `normalize_language(explicit)`, return the normalized explicit tag verbatim.
   - Otherwise return `detect_language(text, format=format)`.

### 4.3 Creation & Update Call-Site Matrix (Zero Backfill)

| Entity & Entry Point | Explicit Input Behavior | On Create (Omitted / Empty) | On Update (Edit / Re-extract / Regenerate) | Zero-Backfill & Safety Rules |
| :--- | :--- | :--- | :--- | :--- |
| **Own Notes** (`src/claire/api/accounts_routes/federation_notes.py`: `notes_post`, `notes_patch`) | Validated `"language"` from request body (`normalize_language`) is stored verbatim. | Replace `_new_note_language(content, preferred_candidates)` with `detect_language(_language_text(content), format="plain")` (falling back to `summary` + `content` if `content` has no letters). | If `"language"` key is present and non-empty -> explicit tag; if `"language"` key is present and `None` or `""` -> explicitly clear to `None` (`lang=""`); if `"language"` key is omitted on edit -> re-run `detect_language` on new `content` when `content` changed, else preserve `current.language`. | Never falls back to `account.languages` or `account.locale` when indeterminate (`None` -> `lang=""`). |
| **Document Stage / Ingest (`documents.lang`)** | Explicit stage/ingest `lang` kept if valid. | In `src/claire/ingest/pipeline.py` (before `insert_document` / `update_document_content`) and `src/claire/ingest/client_extraction.py` (`stage_source`): `doc.lang = resolve_content_language(doc.lang, f"{doc.title or ''}\n{doc.raw_text or ''}", format="plain")`. | On `force=True` re-ingest or `update_document_content`, refresh `doc.lang`; on `PATCH /api/v1/kbs/{kb}/documents/{doc_id}` with explicit `lang`, normalize or clear. | Never modifies existing rows on DB open, migration, or `GET`. |
| **Summary & Primary Detail (`summary_lang`, `detail_lang`)** | `ClientExtractionPayload.lang` (`meta["lang"]`) is used **only as a tie-breaker if `detect_language` returns `None`** (never overrides definite mechanical detection). | In `src/claire/ingest/pipeline.py` (`_complete_server_extraction`, `ensure_document_detail`), `src/claire/store/db.py::set_document_detail`, `src/claire/ingest/client_extraction.py::submit_client_extraction`, and `src/claire/ingest/service.py::IngestService.regenerate_components`: set `summary_lang = detect_language(summary, format="plain") or _compatible_meta_lang(summary, meta_lang)` and `detail_lang = detect_language(detail, format="adoc") or _compatible_meta_lang(detail, meta_lang)`. | Recompute `summary_lang` / `detail_lang` whenever `summary` or `detail` is rewritten. | Preserves cross-lingual extraction fidelity (English source + Korean summary/detail -> `lang="en"`, `summary_lang="ko"`, `detail_lang="ko"`). |
| **Additional Renditions (`document_renditions.language`)** | None | In `src/claire/store/document_renditions.py::store_additional` and `IngestService.add_renditions`: set `language = detect_language(body, format="adoc")`. | Recompute on rendition overwrite/regeneration. | Synchronized to `federation_objects` via `_sync_objects`. |
| **RSS / Atom / JSON Feed Items (`feed_items.language`)** | Feed/item `<language>`, `xml:lang`, or JSON Feed `language` parsed in `src/claire/feeds/parse.py`. | In `src/claire/store/feeds.py::store_items`: `resolve_content_language(item.language, f"{item.title}\n{item.summary or item.content}", format="html")`. | Updated on upsert when item content changes. | Propagates to `load_feed_item`, `_item_view`, `FeedItemSummary`, and `syndication_feeds.js`. |
| **Inbound ActivityPub (`timeline_items`, `opinions`)** | `contentMap` / `summaryMap` / `@language` parsed by `sidecar/fedify/src/timeline.ts`. | Keep inbound AP tag when present (`!= "und"`); only if AP object omits language (`None`), run `detect_language(content_html, format="html")` during storage in `federation_routes.py` / `federation_opinion_routes.py`. | Same on `Update` activity. | Existing stored `NULL` rows stay `NULL` (`lang=""`). |

---

## 5. Verification & Test Impact Matrix

### 5.1 Existing Tests Requiring Updates (Verified Against Repository)

1. **`tests/test_graphview.py`**:
   - Line `655` (`test_rendered_document_uses_format_neutral_class_and_justifies_top_level_paragraphs`): currently asserts legacy `.doc-content > p{text-align:justify;text-align-last:start;text-justify:auto;text-indent:1em}` and `.doc-content > p:has(> img:only-child)...{text-indent:0}`. Update to verify `.cb-prose` rules in `prose.css` (bundled into `render_workspace_html()` and `_SHARED_HTML`), `lang=""` isolation, and per-language `--cb-prose-indent` profiles.
   - Line `1228` (`test_node_detail_panel_markup_has_closed_source_rows_and_no_observation_section`): currently asserts `#panel .srcsum{margin:.35em 0 .2em;text-align:justify;text-align-last:start;text-justify:inter-character;word-break:normal;overflow-wrap:anywhere;line-height:1.6}`. Update to assert the updated `#panel .srcsum` CSS plus `.cb-prose.cb-prose-clamp` rules (`text-justify: inter-word`, `overflow-wrap: break-word`, `line-break: strict`, `text-indent: 0`).
   - Lines `1242-1243` (`test_node_detail_docs_brief_omits_detail_text`): asserts exact `set(full["documents"][0])` and `set(brief["documents"][0])` key sets. Update expected key sets to include `"lang"`, `"summary_language"`, and `"content_language"`.
2. **`tests/test_cjk_fonts.py`**:
   - Lines `121` & `155`: assert `"word-break:keep-all"` and `"overflow-wrap:break-word"` in `WORKSPACE_HTML` and `_SHARED_HTML`. Keep `word-break: keep-all` on `theme.css` `html,body` UI chrome so these checks remain valid, and verify `prose.css` overrides `word-break: normal` on `.cb-prose`.
3. **`tests/test_unified_doc_view.py`**:
   - Line `77`: currently asserts `'<article class="cb-document-content doc-content">'` in `usercontent.py::render_doc_route`. Update to assert `<link rel="stylesheet" href="/static/css/prose.css">`, `class="cb-document-content doc-content cb-prose"`, and dynamic `lang="..."` (or `lang=""`).
   - Lines `156` & `239`: Node test expects `'<div class="doc-content">'` and `'<div class="doc-content"><p>요약 문장</p></div>'`. Update to expect `class="doc-content cb-prose" lang=""` when unlabelled plus explicit `lang="ko"` / `lang="en"` / `lang="zh"` assertions.
4. **`e2e/unified_doc_view.spec.js`**:
   - Lines `124-137`, `155-167`, and `191-215` (step 1 starts at line `191`; `parseFloat(wsMetricsLight.textIndent) >= 15` assertion at line `215`): intercepts `/document` and `/silvercord/{token}` with Korean sample text and asserts `textIndent >= 15`. Seed `content_language: 'ko'` and `summary_language: 'ko'` on `doc-1` in the mock/patch, AND add a check that `content_language: ''` renders `lang=""` with `textIndent === '0px'` inside `<html lang="ko">`.
5. **`e2e/workspace.spec.js`**:
   - Lines `1996-2030` cover `.srcsum` (`getComputedStyle(first.locator('.srcsum')).textAlign === 'justify'`, `wordBreak === 'normal'`, and `second.locator('.srcsum')` showing `'초록 없음'` placeholder via `.srcsum.srcnone`). Verify Card B `.cb-prose.cb-prose-clamp` preserves `'justify'` and `'normal'` on `first.locator('.srcsum')` while `.srcsum.srcnone` stays excluded from `.cb-prose`.
   - Lines `2644-2850` cover `#rbody` / `.doc-content` entity-marks tests (keeping `#rbody .doc-content` selector and inline `<div class="doc-content">` mark injection passing cleanly).
6. **`tests/test_tbox_api_mcp_queries.py`** *(owned & updated in `M1`)*:
   - Line `115` (`assert set(detail["documents"][0]) == {...}`): immediately breaks when `M1` adds `"lang"`, `"summary_language"`, and `"content_language"` to `node_detail()`. Update expected key set in `M1` so `M1` and `M2` gates pass without waiting for `M4`.
7. **`tests/test_e2e_federation_client.py`** *(owned & updated in `M2`)*:
   - Lines `162`, `164`, `179` (`reply["reply_to"]` exact dict equality without `"language"`): update expected dicts in `M2` to include `"language"` alongside `_reply_to_view`.
8. **`tests/test_e2e_federation_outbound.py`** *(owned & updated in `M2`)*:
   - Lines `206-236` (`test_e2e_new_note_without_a_language_gets_the_first_preferred_language_that_its_text_can_have`): currently asserts legacy `_new_note_language` preferred-language fallback (`"きょうはいいてんきです"` -> `None`, `"2026 !!"` -> `"ko"`, `PATCH` omitting `"language"` keeping `None`/`"ko"`). Update in `M2` alongside `_new_note_language` removal to verify mechanical detection (`"きょうはいいてんきです"` -> `"ja"`, `"2026 !!"` -> `None`, `PATCH` omitting `"language"` with changed English content re-detecting `"en"`).
9. **Guarded Exact-Dict / Legacy Suites (Must Keep Passing / Update Atomically With Implementation)**:
   - `tests/test_silvercord_rendering.py:843` (`opinions_view` exact dict equality)
   - `tests/test_user_home_threads.py:692, 887, 899-902` (`actions["note"]`, `card["language"]`, `parent["language"]`, and `doc_lang="en"` cross-lingual `extractions` fixture)
   - `tests/test_federation_routes.py:1115-1139` (`(None, None)` on invalid/missing `doc_lang`, `("en", "ko")` on non-null `doc_lang="en"` cross-lingual summary)
   - `tests/test_translation.py:323, 357` (depends on unlabelled DB-inserted Latin notes staying `language=None` — directly enforces zero backfill)
   - `tests/test_federation_note_routes.py`, `tests/test_federation_note_html.py`, `tests/test_federation_compose.py`, `tests/test_local_federation.py`
   - `tests/test_usercontent_security.py`, `tests/test_fep22cd_translations.py`
   - `tests/test_extraction_path_parity.py`, `tests/test_cross_layer_api_mcp.py`, `tests/test_worldview_api_mcp.py`
   - `tests/test_frontend_api_contract.py`, `tests/test_biome_lint.py`, `tests/test_ui_line_icons.py`, `tests/test_docs_consistency.py`

### 5.2 New Tests Required

1. **Unit — `tests/test_language_detect.py`**:
   - Primary languages: `ko`, `en`, `ja` (Kanji+Kana), `zh-Hans`, `zh-Hant`, `zh` (neutral Han), plus Western European Latin (`fr`, `de`, `es`, `pt`, `it`, `nl`, `no`).
   - Mixed-script technical prose (`"TypeScript의 Discriminated Union과 Exhaustiveness Check를 쓰는 이유"` -> `"ko"`) vs foreign quoted token in dominant prose (`"The Korean greeting 안녕하세요 is formal"` -> `"en"`).
   - AsciiDoc/HTML/URL/@mention/#hashtag stripping (e.g., Korean prose wrapped around an English code block still detects `"ko"`; pure code/math/URL/emoji returns `None`).
   - Short/indeterminate gate (`"OK"`, `"README"`, `"Test API"`, `""` -> `None`), `py3langid` label validation (`"no"` accepted, `"nb"` excluded from `set_languages`), and multi-thread deterministic execution under `concurrent.futures.ThreadPoolExecutor`.
2. **Integration — `tests/test_lang_propagation_and_no_backfill.py`**:
   - Note `POST` auto-detection, explicit `language` override, `PATCH` with `language: null` / `""` clearing to `None`, `PATCH` omitting `language` on content change re-detecting, and indeterminate note returning `language=None` (never falling back to author `preferred_languages`).
   - Document ingest (API + Agent Client `submit_client_extraction`), `regenerate_components`, `add_renditions`, `feed_items`, `reply_to` excerpts, API v1 `EntitySourceDocument` / `FeedItemSummary` / `DocumentDetailResponse`, and `usercontent.py` routes (`render_doc_route`, `render_remote_rendition_route`, `render_feed_route`, `remote_item_response`).
   - Zero-backfill verification: open a pre-change SQLite DB fixture containing `NULL` language rows across `documents`, `document_renditions`, `federation_notes`, `federation_timeline_items`, `federation_opinions`, and `feed_items`; migrate to `SCHEMA_VERSION = 99` / `CLIENT_SCHEMA_VERSION = 28`; assert every pre-existing row remains `NULL` (`None` in API, `lang=""` in SSR/HTML).
3. **Playwright E2E — `e2e/prose_typography_and_lang.spec.js`**:
   - Under `<html lang="ko">`, verify computed styles on `.cb-prose` containers across `lang="ko"` (`textIndent` `16px` / `1em`, `hyphens: none`), `lang="ja"` (`1em`, `hyphens: none`), `lang="zh"` / `lang="zh-Hans"` / `lang="zh-Hant"` (`2em`, `hyphens: none`), `lang="en"` / `lang="fr"` (first `<p>` `0px`, continuation `p + p` `24px` / `1.5em` with zero inter-paragraph margin, `hyphens: auto`), nested `[lang="ru"]` and `[lang=""]` inside `lang="ko"` (`0px`, `hyphens: none`), and top-level `lang=""` (`0px`, `hyphens: none` — proving `<html lang="ko">` isolation).
   - Verify Card B properties (`wordBreak: normal`, `overflowWrap: break-word`, `lineBreak: strict`, `textAlign: justify`, `textAlignLast: start`), 1-line note `<p>` layout, `line-clamp` preview surfaces (`.synd-post-text`, `.uh-article-summary`, `#panel .srcsum`), `.srcsum.srcnone` UI exclusion, `<pre>` / `.mathblock` / `<table>` / `<blockquote>` exclusions (`textIndent: 0px`, `hyphens: none`), and bare URL link wrapping (`a.cb-prose-url` `wordBreak: break-all; hyphens: none;` vs normal prose link `a[href]` `overflowWrap: anywhere; wordBreak: normal;`).

---

## 6. Swarm Implementation Handoff (Milestones `M1`–`M4`)

### 6.1 Dependency DAG

```text
  [M1: Mechanical Detector + DB Schema/Queries + Feed/Rendition Store]
                 |                                      |
                 v                                      v
  [M2: Backend, API v1, Feeds & Usercontent]   [M3: Unified .cb-prose CSS, Templates & Client JS]
                 \                                      /
                  v                                    v
     [M4: OpenAPI/Schema Docs Sync + Test Updates + E2E & CI Verification]
```

`M2` and `M3` execute in parallel once `M1` establishes the frozen schema, query return keys (`lang`, `summary_language`, `content_language`, `rendition.language`, `feed_item.language`), and `src/claire/translation/detect.py` interface.

### 6.2 Disjoint Exclusive File Ownership & Milestone Contracts

| Milestone | Exclusive Owned Files | Implementation Deliverables & Interface Contract | Acceptance Gate |
| :--- | :--- | :--- | :--- |
| **`M1` — Detector, Schema, Queries & Ingest Stores** | • `pyproject.toml`, `uv.lock`<br>• `src/claire/translation/detect.py` *(new)*<br>• `src/claire/store/db.py`, `src/claire/store/client_db.py`<br>• `src/claire/store/queries.py`, `src/claire/store/document_renditions.py`, `src/claire/store/feeds.py`, `src/claire/feeds/parse.py`<br>• `src/claire/ingest/pipeline.py`, `src/claire/ingest/client_extraction.py`, `src/claire/ingest/service.py`<br>• `tests/test_language_detect.py` *(new)*<br>• `tests/test_tbox_api_mcp_queries.py` | • Lock `py3langid>=0.4.0` using `LanguageIdentifier.from_model_file(MODEL_FILE, norm_probs=True)` and validated label subsets (`"no"` instead of `"nb"`).<br>• Implement `strip_for_language_detection`, `detect_language`, `resolve_content_language` (§4.2).<br>• Bump `SCHEMA_VERSION = 99` and `CLIENT_SCHEMA_VERSION = 28` with nullable columns only (zero backfill).<br>• Add `"language"` to `ITEM_COLUMNS` in `store/feeds.py` so `_item_dict` reads/returns it, and persist/return `lang`, `summary_language`, `content_language`, `Rendition.language`, and `feed_items.language` across ingest, regeneration, rendition storage, feed storage, and query dicts.<br>• Update `tests/test_tbox_api_mcp_queries.py:115` expected `node_detail()["documents"][0]` key set. | • `uv lock --check`<br>• `.venv/bin/pytest tests/test_language_detect.py tests/test_tbox_api_mcp_queries.py tests/test_extraction_path_parity.py tests/test_migrate.py` |
| **`M2` — Backend, API v1, Federation, Replies & Usercontent** | • `src/claire/api/accounts_routes/federation_notes.py`, `src/claire/api/accounts_routes/federation.py`, `src/claire/api/accounts_routes/feeds.py`<br>• `src/claire/accounts/user_home.py`<br>• `src/claire/api/federation_routes.py`, `src/claire/api/federation_collection_routes.py`, `src/claire/api/federation_opinion_routes.py`<br>• `src/claire/api/server.py`, `src/claire/api/usercontent.py`<br>• `src/claire/api/v1/schemas.py`, `src/claire/api/v1/documents.py`, `src/claire/api/v1/kbs.py`, `src/claire/api/v1/graph.py`, `src/claire/api/v1/federation.py`, `src/claire/api/v1/openapi.py`, `src/claire/api/mcp_tools.py`<br>• `src/bible/adoc/aot.py`<br>• `tests/test_e2e_federation_client.py`, `tests/test_e2e_federation_outbound.py` | • Replace `_new_note_language` with `detect_language`; support explicit `null`/`""` clearing and content-change re-detection on `PATCH`.<br>• Propagate `language` through `_build_reply_to`, `_reply_to_view`, `load_feed_item`, `_item_view`, `FeedItemSummary`, `EntitySourceDocument`, v1 document/rendition schemas, `update_document` (`documents.py:609-656` empty-body check, `lang` normalize/clear/`400 invalid_lang`), and MCP tools (`B5`).<br>• Fix `published_text_languages` (`federation_routes.py:1349-1365`) and `federation_collection_routes.py:238` to read `summary_lang`/`detail_lang`/`rendition.language` first and NEVER guess `"ko"` when `doc_lang` is empty.<br>• Fix SSR routes (`_render_private_profile_page`, `_note_item_page`, `document_detail_route`, `_document_permalink_page`), remove `_verified_text_language` from `_document_permalink_page` (`server.py:8664-8671`) and `"ko"` guesses in `permalink_remote_rendition_route` & `render_remote_rendition_route`, update `usercontent.py` (`sanitize_usercontent_html`, `load_public_remote_rendition` SQL `SELECT language`, `render_doc_route`, `render_feed_route`, `remote_item_response` + `_REMOTE_STYLE`), and allow `"lang"` in `aot.py`.<br>• Update `tests/test_e2e_federation_client.py:162,164,179` (`reply_to` `"language"`) and `tests/test_e2e_federation_outbound.py:206-236`. | • `.venv/bin/pytest tests/test_tbox_api_mcp_queries.py tests/test_cross_layer_api_mcp.py tests/test_worldview_api_mcp.py tests/test_fep22cd_translations.py tests/test_user_home_threads.py tests/test_federation_routes.py tests/test_silvercord_rendering.py tests/test_translation.py tests/test_federation_note_routes.py tests/test_federation_note_html.py tests/test_federation_compose.py tests/test_local_federation.py tests/test_e2e_federation_client.py tests/test_e2e_federation_outbound.py tests/test_usercontent_security.py tests/test_frontend_api_contract.py` |
| **`M3` — Unified `.cb-prose` CSS, Templates & Client JS** | • `src/bible/static/css/prose.css` *(new)*<br>• `src/bible/static/css/doc_view.css`, `workspace.css`, `user_home.css`, `syndication.css`, `silvercord.css`<br>• `src/bible/web/pages.py`<br>• `src/bible/templates/index.html`, `share.html`, `syndication.html`<br>• `src/claire/api/templates/private_profile.html`, `note_item.html`<br>• `src/bible/static/js/doc_view.js`, `reader.js`, `app.js`, `silvercord.js`, `silvercord_opinions.js`, `user_home_ap.js`, `syndication_client.js`, `syndication_live.js`, `syndication_feeds.js`, `syndication_compose.js` | • Author `prose.css` (§2.2) and register across all 5 HTML templates + `pages.py` bundles before surface CSS.<br>• Remove conflicting `overflow-wrap: anywhere`, `word-break: keep-all`, `text-justify: inter-character`, `text-wrap: pretty`, and duplicate indent rules (preserving `theme.css` UI chrome).<br>• Update all JS renderers to attach `.cb-prose` / `.cb-prose-clamp` (excluding UI placeholders), wrap short full-body notes in `<p>`, update `content_language` on rendition switches, send `language \|\| null` on note edit (`syndication_compose.js`), and always set `lang="{bcp47}"` or `lang=""` (never `removeAttribute("lang")`). | • `./.tools/biome lint --max-diagnostics=none src/bible/static/css src/bible/static/js`<br>• `.venv/bin/pytest tests/test_biome_lint.py tests/test_cjk_fonts.py tests/test_ui_line_icons.py` |
| **`M4` — Parity Docs, Test Updates & Full E2E Gate** | • `docs/implementation/openapi.yaml`, `API_AND_MCP_GUIDE.md`, `API_HTTP_CONTRACT.md`, `SCHEMA_VERSIONING.md`<br>• `tests/test_graphview.py`, `tests/test_unified_doc_view.py`, `tests/test_lang_propagation_and_no_backfill.py` *(new)*<br>• `e2e/unified_doc_view.spec.js`, `e2e/workspace.spec.js`, `e2e/prose_typography_and_lang.spec.js` *(new)* | • Regenerate `docs/implementation/openapi.yaml` and synchronize `API_AND_MCP_GUIDE.md`, `API_HTTP_CONTRACT.md`, and `SCHEMA_VERSIONING.md` (`AGENTS.md`, `PRINCIPLES.md` `B5` & `A3`).<br>• Update superseded assertions in `test_graphview.py`, `test_unified_doc_view.py`, `e2e/unified_doc_view.spec.js`, and verify `e2e/workspace.spec.js` (`1996-2030` `.srcsum` & `2644-2850` `#rbody`).<br>• Implement and run `test_lang_propagation_and_no_backfill.py` + `e2e/prose_typography_and_lang.spec.js`. | • `.venv/bin/pytest tests/test_docs_consistency.py`<br>• `scripts/ci.sh`<br>• `npx playwright test e2e/unified_doc_view.spec.js e2e/workspace.spec.js e2e/prose_typography_and_lang.spec.js` |
