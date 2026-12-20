# Web UI: Workspace, Home Overview, Context Panel, Reader, and Search

Basis: commit d15ae8e0 (2026-11-16) · Evidence tags: [`PRINCIPLES.md`](../PRINCIPLES.md) F1 ([code], [measured], [decision], [unverified])

This document tells how the web workspace works now. The design principles are in [`HOME_OVERVIEW_AND_CONTEXT_PANEL_DESIGN.md`](../design/HOME_OVERVIEW_AND_CONTEXT_PANEL_DESIGN.md). Other current documents:

- Code positions and known limits of the list pane, the home view, and the context panel: [`IMPLEMENTATION_STATUS.md`](IMPLEMENTATION_STATUS.md) §1. This document does not repeat them.
- Graph engine (layout, renderer, input, camera): [`GRAPH_ENGINE.md`](GRAPH_ENGINE.md).
- Interface language and catalogs: [`I18N.md`](I18N.md).
- Routes and fields: [`API_HTTP_CONTRACT.md`](API_HTTP_CONTRACT.md), [`openapi.yaml`](openapi.yaml).
- Platform and tooling decisions (Biome v2, Baseline policy, `ClaireApi`, no `dompurify`/`input-switch-polyfill`): [`DECISIONS.md`](DECISIONS.md).
- Terms (목록, 문맥 패널, and others): [`GLOSSARY.md`](GLOSSARY.md).

---

## 1. Files

| File | Content |
| :--- | :--- |
| `src/bible/web/chrome.py` | Single-source builder for the shared application bar (`render_appbar_html()`), command palette (`render_cmdpalette_html()`), and ingestion modals (`render_ingest_modals_html()`). Future routes (`themes`, `kb`, etc.) must use this module through `WebUIRendererPort` instead of duplicating chrome HTML. |
| `src/bible/templates/partials/common_appbar.html` | Shared `<header class="appbar">` partial rendered across the workspace, `/syndication`, and the console (`/account/*`, `/settings/*`, `/admin/*`). |
| `src/bible/templates/partials/common_cmdpalette.html` | Shared `<dialog id="cmdpalette" closedby="any">` markup rendered on every page. |
| `src/bible/templates/partials/common_ingest_modals.html` | Shared centered modal dialogs `#modal-ingest`, `#modal-reingest`, and `#modal-regen`. |
| `src/bible/templates/index.html` | Markup of the workspace: expandable common chrome markers, list pane, center views, context panel, `#modal-purge`, bottom bar. |
| `src/bible/static/css/theme.css` | Shared design tokens (`--bg`, `--fg`, `--danger`, etc.), `color-scheme` declarations (`light dark`, `light`, `dark`), and `@media (forced-colors: active)` border/focus fallbacks. |
| `src/bible/static/css/appbar.css` | Shared rules of the application bar, popover menus (`#pop-ingest-menu`, `#pop-hamburger-menu`), command palette dialog, and `.claire-dialog` modals. |
| `src/bible/static/css/workspace.css` | Grid, list pane, context panel, home view, ingest cockpit, narrow screens. |
| `src/bible/static/css/reader.css` | Reader text and the entity mark highlight. |
| `src/bible/static/css/local_graph.css` | Shared styles for the inline radial local graph SVG (`.ctx-local-graph`) and hover dimming/highlighting across Workspace and Silvercord. |
| `src/bible/static/css/silvercord.css` | Styles for the unified Silvercord document shell: sticky top bar, mobile bottom bar, `hidden="until-found"` tab panels, anchor-positioned tab underline, desktop `360px` graph column, mobile modal `<dialog>` bottom sheet, and Opinions prototype. |
| `src/bible/static/js/appbar.js` | Shared `ClaireAppBar`: theme toggle, `closedBy` backdrop close fallback, native popover & fallback toggle controller, `#palettetrigger` binder. |
| `src/bible/static/js/api_endpoints.js` | Classic IIFE `window.ClaireApi` endpoint registry (`ENDPOINTS`, `KB_PATHS`, `url()`, `priorityOf()`, `buildSignal()`, `request()`), loaded right after `i18n.js` and before `shared_ui.js`. |
| `src/bible/static/js/shared_ui.js` | Shared `ClaireUi` primitives (`request()` with `priority`/`signal`/`timeoutMs` and `"timeout"` vs `"aborted"` mapping, `yieldToMain()`, and `role="switch"` fallback for `input[type="checkbox"][switch]`). |
| `src/bible/static/js/ingest_dialogs.js` | Shared `ClaireIngestDialogs`: dropdown dispatcher for `[data-ingest-cmd]` (`ingest`, `reingest`, `regen`) and unified modal controllers. |
| `src/bible/static/js/local_graph.js` | Shared `ClaireLocalGraph`: `renderSvg()`, `bindInteractions()`, `setEntityHoverHighlight()`, and `clearEntityHoverHighlight()` used by both Workspace (`app.js`) and Silvercord (`silvercord.js`). |
| `src/bible/static/js/silvercord.js` | Unified Silvercord shell controller: `본문`/`의견` switching with scroll preservation and `#srail` sync, lazy `GET /silvercord/{token}/graph` fetch, desktop/mobile pull-out graph panel, CSS Custom Highlight API body entity marks, Entity Detail drill-down, and ActivityPub `의견` visual prototype. |
| `src/bible/static/js/app.js` | Workspace state, home entry, lists, context panel, home cards, local graph, workspace dialog adapters (`openIngest`, `openReingest`, `openRegen`, `openPurge`), palette configuration. |
| `src/bible/static/js/reader.js` | `setCenterView()`, the reader, `docMetaHtml()`, entity marks. |
| `src/bible/static/js/command_palette.js` | `ClaireCommandPalette`, shared by the workspace, `/syndication`, and the console. |
| `src/bible/static/js/icons.js` | `ClaireIcons`: line icons (Section 9). |
| `src/bible/static/css/console_ui.css` | Canonical Console UI stylesheet for `/account/*`, `/settings/*`, and `/admin/*`, plus `.console-shell` / `body[data-active-area]` scoped overrides for `.claire-*` classes (Section 11). |
| `src/bible/static/css/pipeline_flow.css` | Styles for the shared Proposal 4 (Gemini Neon) 5-stage optical pipeline component and `/about` public overview layout. |
| `src/bible/static/js/pipeline_flow.js` | Shared `ClairePipelineFlow` (`mount`, `mountAll`) interactive 5-stage pipeline controller mounted on `[data-pipeline-mount]` across `/about` and `/support/pipeline`. |
| `src/bible/static/js/console_ui.js` | `ClaireConsoleUI`: client HTML builder helpers for console sections (Section 11). |
| `src/bible/static/js/console_layers.js` | Cross-layer theme subscriptions, bridge suggestion review queue, and manual bridge manager mounted inside `#settings-kb-layers-host` (`/settings/kb`) and `#settings-kb-manage-layers-host` (`/syndication?stage=contribute&tab=kb_manage&kb={number}#layers`). |
| `src/claire/api/accounts_routes/console_ui.py` | Typed Python HTML builders for server-rendered console sections (Section 11). |
| `src/claire/api/accounts_routes/pipeline.py` | Shared Gemini Neon JSON serializer (`build_pipeline_view_data`, `render_pipeline_mount_html`) and `/support/pipeline` section builder (`support_pipeline_body`). |
| `src/claire/api/templates/console_shell.html` | Shared shell template for `/account/*`, `/settings/*`, and `/admin/*` (Section 11). |
| `src/claire/api/templates/public_about.html` | Public `/about` page template hosting the shared Gemini Neon pipeline mount, KPI grid, philosophy cards, and supported sources table. |
| `src/bible/web/pages.py` | Builds the workspace, `/syndication`, and Silvercord standalone bundles (`src/bible/web/pages.py::_build_standalone_graph_html`, `src/bible/web/pages.py::_build_standalone_shared_html`, `src/bible/web/pages.py::_build_standalone_syndication_html`, bundling `api_endpoints.js` right after `i18n.js` before `shared_ui.js`) with `src/bible/web/chrome.py` and pure slot-filling helpers (`src/bible/web/pages.py::localize_page`, `src/bible/web/pages.py::render_graph_page`, `src/bible/web/pages.py::render_syndication_page`, `src/bible/web/pages.py::render_shared_page`). |
| `src/bible/templates/share.html` | Markup of the unified Silvercord document page (`/silvercord/{token}`): header bar, `본문` and `의견` panels, mobile bottom bar, `#sc-desktop-aside`, `#sc-mobile-dialog`, `#sc-graph-panel-template`, `#srail`, and `#sttmodal`. |
| `src/claire_bible/web/pages.py` | Loads settings, themes, and locale data ([`I18N.md`](I18N.md) §4) into `render_graph_html`, `render_syndication_html`, and `shared_html`. |

---

## 2. Application Bar

**[code]** Every main page (workspace `/@{username}/`, `/syndication`, public `/`, `/themes`, `/directory`, `/about`, `/kb/*`, and console `/account/*`, `/settings/*`, `/admin/*`) renders one unified header from `src/bible/web/chrome.py` (`src/bible/templates/partials/common_appbar.html`) styled solely by `src/bible/static/css/appbar.css` (without cross-stylesheet overrides) and controlled by `src/bible/static/js/appbar.js`. It has three parts:

1. Start (`.bar-brand-group`): brand link (`#appbar-brand`, `Claire Bible`, always linking to `/` across all surfaces without workspace-home hijack) and the 3-link primary navigation (`.pub-appbar-nav`: `/themes`, `/directory`, `/about` — omitting `/`).
2. Center (`.appbar-center`): always includes the unified command palette trigger button (`#palettetrigger`, keyboard shortcut Ctrl+K) inside `.appbar-palette-slot`, followed by the unified 4-tab switcher (`#centertabs` inside `#centertab-group`: `#centertab-home`, `#centertab-reader`, `#centertab-graph`, `#centertab-syndication` with `data-icon="rss"`), followed by the knowledge base selector (`.theme-picker-wrap`: `select[data-appbar-kb-nav]` on public/console navigation pages, `#theme-select` inside the workspace, `#theme-selector` on `/syndication`, or `#console-theme-select` on KB-scoped console pages, styled to match `.palette-trigger` and `#centertab-group` at 34px height). Inside the workspace (including `/kb/{number}/` Common Workspace Home and `/themes/{number}/read|graph` Theme Workspaces), the first three tabs switch workspace views locally while `#centertab-syndication` links to `/syndication`; outside the workspace (`src/claire/api/public_kb_routes.py::public_appbar_html` and `src/claire/api/public_kb_routes.py::render_public_kb_page`), `#centertabs` scopes `workspace_href` to `/themes/{number}/` on `theme_detail` (pointing Reader/Graph to `/themes/{number}/read` and `/themes/{number}/graph`, with `#centertab-home` marked `aria-current="page"` and `#centertab-syndication` hidden unless `can_write`, while keeping anonymous `/`, `/themes`, `/directory`, and `/about` without `#centertabs`), and on signed-in general public, syndication, and console pages links to the user's personal workspace (`/@{username}/`, `/@{username}/read`, `/@{username}/graph`) and `/syndication` (marked `aria-current="page"` on `/syndication`). The bar has no text `<input>`.
3. End (`.appbar-end`): `#addbtn` ingest dropdown on writable signed-in surfaces (workspace, `/syndication`, console, and signed-in public pages via standalone fallback in `ingest_dialogs.js`), page actions (`#btn-note-new` on `/syndication`; no context panel button, see §3.3), and the shared controls ordered strictly from left to right:
   - Notification bell (`#notifybtn`, hidden until the list request of an owner session succeeds) with the count `#notify-count` and the list `#pop-notify` (`popover="auto"`): the last 20 notifications, "Mark all as read", and a link to `/account/notifications`. An item opens its entry address and becomes read ([NOTIFICATIONS.md](NOTIFICATIONS.md) §6).
   - Ingest Queue quick panel trigger (`#queuebtn`, `data-icon="layers"`, directly right of `#notifybtn`, hidden until `GET /api/me/ingest-queue` succeeds for an owner session) with `#queue-count`, `#queue-live-dot`, and `#pop-queue` (`popover="auto"`)
   - Hamburger menu button (`#hamburger-btn`, rightmost edge) opening `#pop-hamburger-menu` (`popover="auto"`, `focusgroup="menu nomemory"`), which hosts `#menuaboutlink`, the shared Light/Dark theme switch (`#themebtn`, directly before the account items so it is available on every public and signed-in page), and the account menu items (`#menusyndlink`, `#consolelinkbtn`, `#menu-logout-form`)

- **Ingest Queue quick panel (`#pop-queue`)**:
  - Data source and polling: for owner sessions (`logoutShown()` or `setLogoutVisible(true)`), `appbar.js` polls `GET /api/me/ingest-queue` (4s while `#pop-queue` is open or jobs are running or queued, 20s when idle, paused when `document.hidden`; `401`/`403`/`404` hides `#queuebtn` and stops polling). `ClaireIngestDialogs` (`ingest_dialogs.js`) calls `window.ClaireAppBar.refreshIngestQueue()` after successful ingest, re-ingest, or regenerate submissions. Failed items (`can_retry`) post to `POST /api/me/ingest-queue/{inbox_id}/retry` (`202` queued).
  - Unified header, width, and view switcher: `.queue-pop` uses a unified `480px` width (`min(480px, calc(100vw - 16px))`) across both views. `.queue-head` shows the `layers` title, the unified 4-cell slot meter (`#queue-slot-meter`, `Slots {busy}/{max}` with 4 `.slot-cell` bars), `#queue-view-toggle` (directly left of `#queue-close-btn`, persisted in `localStorage` key `claireQueueViewMode`), and `#queue-close-btn`. Both views keep `#queue-slot-meter` identical and link the footer to `/support/pipeline` with the active/waiting count summary.
  - Option A (`data-queue-view="ledger"`, default): `focusgroup="tablist nomemory"` 5-tab bar (`All`, `Active`, `Agent`, `Errors`, `Done` / `전체`, `진행·대기`, `에이전트`, `오류`, `완료`; `Errors` uses `.q-tab-cnt.is-error` when `counts.error > 0`), 5 grouped ordered lists (`.qa-row`) with 3px left semantic rails, `#1` queued ordinal pills, native `<progress max="5">` + 5-step stage pills (`Fetch`, `Extract`, `Resolve`, `Detail`, `Save`), retry action, cancel/purge actions (`.qa-actions`), `.q-chip.is-cancelling` (`취소 대기 중` / `Cancel queued`) for `cancel_queued` items, and document link (`doc_url`).
  - Option C (`data-queue-view="compact"`): inline filter chips (`.qc-chip-btn`, `.is-error` on unselected error chip when `counts.error > 0`) and dense expandable rows (`.qc-row-btn[aria-expanded]`) that keep collapsed rows free of destructive buttons while showing `.q-chip.is-cancelling` badges (`중단 예약됨`, `에이전트 추출 중`, `취소 대기 중`) in `.qc-title-row`, and open inline details (`.qc-detail`) with the status message, ID, mode, and `.qc-detail-actions`.
  - Accident-controlled Cancel & Purge modal (`#modal-queue-cancel`): lazily mounted on `document.body` (outside `<header class="appbar">` so the header keeps zero `<input>` elements) as `<dialog id="modal-queue-cancel" closedby="any">`. Row actions cover `running` (`cancel-running` -> `POST /api/me/ingest-queue/jobs/{job_id}/cancel` or `.q-chip.is-cancelling` when `cancel_requested`), `queued` / `error` (`cancel-inbox` -> `POST /api/me/ingest-queue/{inbox_id}/cancel`), `staged` (`.q-chip.is-cancelling` badge when `claimed_active`, requiring `#queue-cancel-force` before confirm), and `done` (`purge-done` when `can_purge` is true). On open for inbox/staged/done items, the dialog sends `{dry_run: true}` to show live `#queue-cancel-impact` counts (`purged_count`, `orphan_entities_count`, `shared_entities_count`, `orphan_relations_count`, `disk_files_count`), federation retraction warnings, and `#queue-cancel-info` when `will_queue === true` (active ingest job running, so confirm returns `202 action="cancel_queued"` instead of purging synchronously); `#queue-cancel-tombstone` is checked by default for `done` purges and unchecked by default for cancel actions (hidden when `!purge_allowed`). The dialog explains the Cancel-or-Compensate protocol for `running` jobs, handles `409` (`staged_claim_active`, `job_already_finished`, `item_currently_running`, `cancel_already_queued`) and `403` inline errors, announces outcomes via `#queue-live-region`, and refreshes the queue. Spec: `e2e/ingest_queue_panel.spec.js`. [code]

- **Top bar omissions and Hamburger contents**: `#authstate`, `#listtoggle`, `#homelinkbtn`, `#syndlink`, `#moderationlinkbtn`, and a top-level sign-out button are removed from `.appbar`. Inside `#pop-hamburger-menu`, `src/bible/templates/partials/common_appbar.html` includes `#menuaboutlink` (`→ /about`, `nav.about`) above `#menu-account-sep` / `__HAMBURGER_ACCOUNT_HTML__`, and every page renders the three-item common bottom menu in fixed top-to-bottom order (`#menusyndlink` → `/syndication`, `#consolelinkbtn` → `/admin` with `wrench` or `/account` with `settings`, and `#menu-logout-form` → `POST /logout`; hidden on anonymous/non-owner scopes). Every signed-in and public page renders `.pub-appbar-nav` with the 3 links `/themes`, `/directory`, and `/about` in the start group.
- **Ingest dropdown and unified modal popups**: `#addbtn` toggles `#pop-ingest-menu` (`popover="auto"`) with three actions (`ingest`, `reingest`, `regen`). Selecting any option (or `#purgebtn` in workspace's `#pop-hamburger-menu`) opens centered `<dialog closedby="any">` popups (`#modal-ingest`, `#modal-reingest`, `#modal-regen`, plus `#modal-purge` on workspace) instead of rendering forms inside `#detailpane`. The legacy `#dedupbtn` and `#modal-dedup` workspace dialog were removed with the retirement of near-duplicate merge. Inside `#modal-ingest`, the renditions fieldset renders `.ingest-rendition-policy` (`ws.ingest.renditions_policy.summary`, `.standard`, `.concise`, `.academic`) explaining the 3 rendition templates (`[decision]`, relocated from `/about`). On pages without custom ingest callbacks (`/syndication`, console, signed-in public pages), `ClaireIngestDialogs.initStandaloneFallback()` attaches standard `/ingest` dialog handlers automatically.
- **Extraction choice of an ingest**: `#modal-ingest` (workspace and `/syndication`) and the item dialog `#modal-item-ingest` (feed and timeline items) have the fieldset "추출 방법" (`.ingest-choice-grid.extraction`). `ClaireIngestDialogs` renders it from `extraction_modes` of `GET stats`: with an API, `provider` ("API로 바로 적재") first and checked, then `client` ("에이전트 클라이언트 대기"); without an API, only `client` and the hint `#ingest-extraction-hint`. Each new dialog checks the first choice again. The choice `client` sets `disabled` on the fieldsets `[data-api-only]` (amount and effort). The request sends `extraction_mode`. A staged result shows `#ingest-staged` ("에이전트 클라이언트 대기 중") in `#panel`. The re-ingest and regenerate dialogs have no choice: they extract with the API. Spec: `e2e/ingest_extraction_mode.spec.js`. [code]
- **Console area and Stage 3 moderation hub**: `/account/*`, `/settings/*`, and `/admin/*` ("Settings & Admin Console") render only the workspace, AI, KB, syndication, and admin sidebar groups. Legacy `/moderation/*` routes, legacy `/settings/{account,keys,invites,telegram,notifications,bundles,backups,federation,mcp,webmcp,themes,kb/manage,kb/{number}}`, `/admin/{kb,themes}`, `/syndication/preferences`, `/accounts`, `/me`, `/p?s=`, and `/?doc=`/`?node=`/`?theme=` redirects are removed (returning 404); KB management and admin oversight/themes mount directly in `/syndication?stage=contribute&tab={kb_manage,oversight,themes}` (Section 11.6).
- **Header bar parity guardrails**: `tests/test_appbar_contract.py` enforces identical HTML structure (brand link `/` without `onclick`, 3-link `.pub-appbar-nav`, `#centertabs` with `#centertab-syndication`, `.appbar-end` control order, absence of `#homelinkbtn`/`#syndlink`/`#netsearch`) and CSS isolation in `appbar.css` across public, workspace, syndication, and console surfaces in both single and network modes. `e2e/app_bar.spec.js` and `e2e/public_home.spec.js` verify cross-surface computed-style/geometry parity and responsive overflow.
- Popovers use native `commandfor` / `command="toggle-popover"` and CSS anchor positioning (`position-area: block-end span-inline-start`) where supported, with `appbar.js` providing a click/viewport-clamped positioning fallback on older browsers. The light and dark switch writes `localStorage` key `claireTheme` on every page.

---

## 3. Grid, List Pane, and Context Panel

### 3.1 Grid

**[code]** `#wrap` is a CSS grid. Breakpoints in `app.js`: `mobileMQ` is `(max-width:720px)`, `compactMQ` is `(max-width:1100px)`.

| Width | Columns | Context panel |
| :--- | :--- | :--- |
| 1101px and more | `var(--list-col,280px) minmax(420px,1fr) var(--ctx-col,var(--detail-width,360px))` in `문서` mode; `엔티티` mode expands `#entity-dock` to `clamp(440px, 38vw, 680px)` (`680px` wide, `0px` closed). `body.list-closed` sets the list column to 0; `body.ctx-closed` sets the context column to 0. | `#detailpane` (360px, exclusive to `문서`) or `#entity-dock` (`440–680px`, exclusive to `엔티티`). |
| 721px to 1100px | `280px minmax(0,1fr)` (list column 0 when closed) | A drawer above the center pane. |
| 720px and less | One column | A sheet from the bottom. The list pane is a drawer from the left side. |

The grid columns have a 0.2s transition. It stops with `prefers-reduced-motion`.

### 3.2 List Pane

**[code]** `aside#docs` has one list at a time: documents (`#doclist`) or entities (`#entlist`).

- `listMode()` strictly follows `centerView`: entities in the `graph` (`엔티티`) view and documents in all other views. The legacy `#listswitch` toggle and `setListOverride()` are retired.
- The filter field `#q` (in `#listfilter`) filters the list that shows. Documents: `onDocqInput()` calls `renderDocs()`, which requests the first page of `GET /documents` with the text when the typing stops for 300ms (`DOC_FILTER_DELAY`). Entities: `onSearchInput()` highlights the matching entities in the graph after 550ms. A change of the list clears the field (`resetListFilter()`). Escape clears it.
- In `엔티티` mode, `#enttools` provides a 3-way sort (`연결 많은 순` / `문서 많은 순` / `이름순`) with dynamic `#entsort-hint`. Entity rows display an explicit unit pill (`연결 N · 문서 M`) with a breakdown tooltip for direct/inferred/neighbor counts, and the inline `#entbody` accordion is retired; clicking an entity opens its detail canvas in `#entity-workspace`.
- Enter in the document filter calls `doDocServerSearch()`: `POST /search` with `limit: 20`, `mode: 'hybrid'` for a signed-in scope and `'fts'` for an anonymous visitor, and `summarize` only for the owner. AI-backed actions (`doResearch()`, `synthesizeTrail()`, `judgeDocWorldview()`, and AI search summary) are gated via `hasApiProvider()` + `claire:api-provider-change` (`disabled`, `aria-disabled="true"`, `data-api-disabled="1"`).
- A document row (`docItemHtml()`) has the star, the watch and unread marks, the title, the source type, and the summary. It has no contribution function: no row menu "contribute" or "never contribute" and no contribution badge (contribution is a function of `/syndication` and `/settings/kb`, not of the profile page). `GET /documents` does not send `theme_match` or `never_contribute`. The E2E test `e2e/kb_workspace.spec.js` ("no contribution functions") checks it in multi-theme mode.
- `toggleListPane()` opens and closes the pane. The state is in the account-scoped `localStorage` key `claireListOpen` (`getAccountStorage()` prefixes each key with the account key).
- Worldview marks and curation ([`KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md`](../design/KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md) Section 16, [`WORLDVIEW_INTEGRITY_AND_CURATION_UX_DESIGN.md`](../design/WORLDVIEW_INTEGRITY_AND_CURATION_UX_DESIGN.md)): General workspace surfaces (`entItemHtml()`, `entBodyHtml()`, `renderPanel()`, `renderDocEntitiesTab()`, knowledge map cards, command palette entity rows), Silvercord (`/silvercord/{token}`), and standalone entity permalinks (`/entity/{token}`, `_entity_link_page()` in `src/claire/api/server.py`) do not display worldview pills, statement marks, or inline toggles. `normalizeGraphPayload()` keeps `worldview` and `mixed` of `GET /graph` as `unitWorldview` and `mixed` for client routing/export checks, and `real` entities with `wikidata_qid` expose the QuickStatements v1 export dialog (`GET /api/v1/kbs/{kb}/entities/{entity_id}/wikidata-export`) in `renderPanel()`, `entBodyHtml()`, and `silvercord.js` when `scope === "full"` and `can_edit_worldview` is true. Reality/fiction (`현실/허구 구분`) inspection and 1-click curation live in the Syndication Stage 3 Contribution/Mediation hub (`#panel-mediate`, Section 11.6). The document list rows have no statement counts.

### 3.3 Strict Mode Separation: `#detailpane` (Document) vs `#entity-workspace` + `#entity-dock` (Entity)

**[code]** Document mode (`문서`) and Entity mode (`엔티티`, also aliased at `/entities` and `/graph`) use separate right-hand panes:

- **`문서` mode (`aside#detailpane`, 360px)**: Exclusive to document reading context (Links, Entities, Source tabs). Graph-only overview cards are not shown in `#detailpane`.
- **`엔티티` mode (`#entity-workspace` + `aside#entity-dock`)**:
  - Center `#entity-workspace` (`minmax(460px, 1fr)`) hosts the ontology inspection and control workspace with a compact top bar (`개요 · 개체 상세`, `모순 · 오류 점검`, `연결 경로 비교`, `추천 연결 후보`), a collapsible filter drawer (relation chips, density, `추론 관계 포함` switch), and a flat hairline layout.
  - Entity Detail renders `consolidated_observations[]` and `consolidated_relations[]` with `×N회 언급 · 문서 M편` pills and inline disclosure.
  - Contradiction Audit consumes `GET /api/v1/kbs/{kb}/contradictions` and separates `논리 모순` (`conflict`) from pattern-grouped `타입 규칙 불일치` (`schema_mismatch`, with `resolution_hint` and minimal witness subgraph action).
  - Right `#entity-dock` (`clamp(440px, 38vw, 680px)`, width toggle `기본 폭`/`넓게`, close button, slide-over on `<=1100px`, sheet on mobile) holds `#netwrap` and tabs (`그래프` · `경로 비교` · `모순 근거` · `선택 목록`). Inside `그래프`, compact header controls switch `별자리 전체`/`단위 요약`, toggle `윤곽선` (`showUnitContours`, default off), and enter `중심 연결` (`focus` concentric view).
  - Floating `#trailbar`, `렌즈 바로가기`, duplicate `+ 작업 목록에 담기` buttons, and legacy terminology (`바구니`, `종합`) are retired.
  - Knowledge-base switching (`switchKnowledgeTheme()` and `select[data-appbar-kb-nav]`) preserves the active view suffix (`/read`, `/graph`, `/entities` alias to `/graph`) and `?dock=` / `?dockView=` parameters.

`hasContext()` is true when:

- a form or a result is pinned in the panel (`contextPinned`: ingest, regenerate, research, synthesis), or an entity is selected, in each view; or
- the view is not `home` and a document is open, or the view is `graph`.

`isContextOpen()` is `hasContext()` and the user state `contextUserOpen` (account-scoped key `claireContextOpen`). A `MutationObserver` on `#panel` calls `syncWorkspaceLayout()` when the panel content changes.

The panel has one close button at each width: `#detailclose` in its own head (`closeContextPanel()`). The header bar has no context button (only one close control is shown). The open buttons call `openContextPanel()` and never close:

- `#rctxbtn` in the head bar of the reader (`#reader .rtools`), in the place of the old close button of the reader (removed 2026-11-18: the reader is a center view, not a modal).
- `#gctxbtn` on the graph canvas, below the top bars of the graph view (in the zero-height row `#gctxrow`).
- `#botnav-context` in the bottom bar (720px and less). Its `aria-expanded` shows the open sheet; a click on it while the sheet is open does nothing.

`syncWorkspaceLayout()` hides `#rctxbtn` and `#gctxbtn` while the panel (the drawer on a narrow screen) is open or no context exists. When the panel opens from an open button, the focus goes to `#detailclose`; when the panel closes with the focus in it, the focus goes to the open button of the view (`contextOpenButton()`). Limit: above 720px, the presentation and matrix views have no open button (HD7: they stay as they are). In those views the panel opens with an entity selection or a pinned form, and the user state is the same for all views.

| Context | Content of `#panel` |
| :--- | :--- |
| Document open | Three tabs (Section 5) |
| Entity selected | `renderPanel()`: entity detail. A back link goes to the document context when a document is open. |
| Graph view without a selection | `renderGraphInsights()`: the three lists of the knowledge map card (Section 4.4) |

On a narrow screen an open drawer or sheet gets `role="dialog"` and `aria-modal="true"`, and `#centerwrap` gets `inert`. On a wide screen the same elements have no dialog role.

---

## 4. Home Entry and Home View

### 4.1 Center Views

**[code]** `setCenterView(mode, opts)` (`src/bible/static/js/reader.js`) knows `home`, `reader`, `graph`, `presentation`, and `matrix`. It writes `document.body.dataset.centerView` and syncs browser history via `pushAppHistory` / `replaceAppHistory` (`src/bible/static/js/app.js`). On User Home (`/@{username}/`, single-mode `/`), Shared KB workspaces (`/kb/{number}/`), and Theme Workspaces (`/themes/{number}/`), fixed clean paths replace `?view=` for Reader and Graph navigation (`{base}read`, `{base}read/{docId}`, `{base}graph`, `{base}graph/{entityId}`), while `presentation` uses `{base}?view=presentation`. On the server (`src/claire/api/server.py`), `/read`, `/read/{doc_id}`, and `/graph/{entity_id}` (`workspace_view_page_route`, `_namespaced("read", "read")`) serve `graph_ui(request)` (404 on non-HTML), and `/graph` (`graph_data`) serves `graph_ui(request)` with `Vary: Cookie, Authorization, Sec-Fetch-Dest, Accept` when `collections.wants_html(request)` is true while returning JSON for API requests on User Home and Shared KBs (and 404 on `/themes/{number}/graph`); `parseWorkspaceRoute()` restores the active view, document (`openReader`), or entity (`loadNode` + `focusOnNode`) on direct load/reload, and `popstate` restores documents, entities, center views, and modals cleanly across Browser Back/Forward (`e2e/user_home_navigation_history.spec.js`, `e2e/theme_and_shared_kb_workspace.spec.js`). On `/kb/{number}/` (`src/claire/api/server.py::create_app`), `Accept: application/json` returns `{"knowledge_base": ...}`, and bare HTML requests as well as `/kb/{number}/read`, `/kb/{number}/graph`, and `?view=presentation|home` render the Common Workspace Home (`src/bible/web/pages.py::GRAPH_HTML` `#homewrap`, via `render_graph_html` with the signed-in viewer's personal KB + shared KBs in `#kbselect`). The legacy `kb_detail` landing page and the header `kb.pub.open_reader`/`kb.pub.open_graph` buttons in `src/bible/static/js/public_kb.js` are retired. On `/themes/{number}/`, bare requests always render `theme_detail` (without the retired header `open_reader`/`open_graph` buttons), `/themes/{number}/documents` stays `404`, and fixed paths `/themes/{number}/read`, `/themes/{number}/read/{doc_id}`, `/themes/{number}/graph`, and `/themes/{number}/graph/{entity_id}` render the read-only aggregated Theme Workspace (`<meta name="claire-theme-workspace">`, `THEME_WORKSPACE` in `src/bible/static/js/app.js`, reading `GET /api/v1/themes/{theme_number}/documents` and `GET /api/v1/themes/{theme_number}/graph?layers=1` with member KB filtering via `loadThemeWorkspaceBar()` in `#shared-kb-bar` (`#theme-kb-filter` and `[data-theme-kb-chip]`), read-only source-KB links to `/kb/{kbNumber}/read/{docId}` and `/kb/{kbNumber}/graph/{entityId}`, hidden `#centertab-presentation`/`#purgebtn`/`#synthbtn`, auto-2.5D layer elevation (`#layer25d-btn`) on graph view when bridges exist (`?layers=1`/`?layers=0` override), and `enterHome()` navigating to `/themes/{number}/`). In Shared KB workspaces (`isSharedWorkspace()`), `app.js` populates `KB_CAPS` and `KB_ARCHIVED` from `whoami` (`kb_capabilities`, `kb_archived`) and gates curation, maintenance, and removal (`canReview`, `canCurate`, `canMaintain`, `canRemove`, `canDocumentMerge`, `canDirectIngest`) to give personal-KB-parity document management (pin, hide, title edit, renditions via `curate`, regenerate, presentation) while preserving `CT4`: direct ingest/reingest stay blocked (`kb_ingest_by_contribution`) and removal runs `openSharedDocRemove()` -> `ClaireKbDialogs.openRemoveContributionDialog()` (`kb_remove_by_contribution`). The legacy `stream` Decision Stream view (`#centertab-stream`, `#streamtabs`, `#streamwrap`) was retired from the workspace while the Decision Stream backend (`src/claire/extract/decision.py`, `/resolution/decisions`, `/resolution/rollback`) remains preserved and maintained. The Heatmap Matrix feature was removed in schema v95 (`_migrate_v95_strip_heatmap_matrix`); `matrix` is now only the volatile ingest cockpit, opened when entering an incomplete document (`extraction_status === "pending"` or an active running job) or starting an interactive ingest or reingest, and never auto-opened on Home, boot, or background polling (Section 8).

`initialCenterView()` selects the first view: explicit `/read` / `/graph` route takes precedence (`parseWorkspaceRoute()`), else `reader` on a narrow screen or in the installed application (`shouldDefaultToReader()`, which does not block the reader default when another job is active), else `home`. Boot never auto-opens `matrix` on Home.

### 4.2 Home Entry

**[code]** `enterHome({reason})` is the one function for the brand link, the Home button, the bottom bar, the palette command, and a theme switch:

1. It calls `resetWorkspaceState()` with `homeEntryActive` set, thus `closeReader()` does not change the view to the graph on the way.
2. It sets the `home` view, `document.title = HOME_TITLE` (catalog key `home.title`), and `history.replaceState({pane:'graph', modal:null, view:'home'}, …)`. The URL has no query: the path selects the knowledge base (CT23).
3. It reads `GET /stats` (`cache: 'no-store'`) and calls `resolveHomeView(stats, activeThemeId)`:
   - `'home+banner'`: an active job of a different theme. The home view and an information banner with a link to that theme.
   - `'home'`: all other cases, including an active job of the current theme and a failed `GET /stats`. `resolveHomeView` never returns `'job'` and does not open `matrix` on Home, boot, or background polling (Section 8).
4. For `home` it calls `initGraph()` (or `applyView()`), because the cards use the graph data. The graph pane is hidden, thus the engine does not draw.

`resetWorkspaceState()` clears the search, the selection, the path, the reader, the drawers, and the filters, and sets the minimum degree from the node count (0, 1, 2, or 5 at 80, 180, and 400 nodes). It does not clear the synthesis set. `resetHome()` is an alias of `enterHome({reason:'brand'})`.

### 4.3 Home Cards and Conditional Proposal B Layout

**[code]** `renderHome()` fills `#homewrap` and calls `ClaireUserHome.refreshWorkspaceHome(theme)` (`src/bible/static/js/user_home_ap.js`, styled by `src/bible/static/css/user_home.css`). The center pane is a size container (`container-type:inline-size`); container queries at `820px` switch between wide two-column Proposal B (`#home-ap-profile` full-width at top, `#home-ap-timeline` left column, KB cards right column, `#home-mobile-tabs` hidden) and narrow mobile-only tabs (`#home-mobile-tabs` visible with `Timeline` and `Knowledge Base` tabs). The selected tab follows the panel that the person used last (`focusin` or `click` in `.home-b-kb` or `.home-b-timeline`, also in the wide layout). Thus, when the open context panel makes the container narrow after a selection in the knowledge map, the knowledge base panel stays visible. When a post thread opens (`.home-b-scope[data-thread-open="1"]`), `#home-ap-thread` replaces the right KB column at `>= 820px` (while `#home-ap-timeline` stays on the left with `aria-current="true"` on the open post) or replaces the timeline and mobile tabs below `820px`, with `?post={id}` URL history sync. Similarly, when the profile counter buttons open `#home-ap-connections` (`.home-b-scope[data-connections-open="1"]`, mutually exclusive with `#home-ap-thread`), it replaces the right KB column at `>= 820px` or the timeline below `820px`, synchronizing path URLs `/@{username}/followers` and `/@{username}/following`. On Shared KBs (`/kb/{number}/` or `theme.is_personal === false`), `#home-ap-profile`, `#home-ap-timeline`, `#home-ap-thread`, `#home-ap-connections`, `#home-mobile-tabs`, and `#home-flow` stay hidden (`paintHomeFlow()`/`renderHomeFlow()` also skip feeds and federation requests on shared KBs and theme workspaces), while `#home-kb-summary`, `#home-shared-manage`, and `#home-shared-members` absorb the retired `kb_detail` content inside `#homewrap`. A card without data is hidden. No card shows a placeholder number.

| Element | Content | Source |
| :--- | :--- | :--- |
| `#home-ap-profile` (personal User Home only) | ActivityPub handle, display name, header banner (`.uh-profile-banner`), avatar image with CSP-safe error fallback to monogram, bio `summary`, `rel="me"` metadata fields (`dl.uh-profile-fields`), interactive follower/following/post counter buttons (with lock icon when `hide_collections` is active for visitors), owner inline Note compose/profile edit buttons (`#uh-inline-note-panel`) or visitor inline Follow panel (`#uh-inline-follow-panel`) | `GET /home-profile` |
| `#home-ap-timeline` (personal User Home only) | Concise `Timeline` (`타임라인`) feed with `All`/`Note`/`Article` filters, compact author avatar (`.uh-ava.xs`), and cursor pagination. Own replies show parent context (`reply_to`: `↳ 이어진 글` for own posts, `↩ {handle} 님에게 답글` + 2-line excerpt for other public posts, or unavailable notice). Posts with replies show up to 2 oldest top-level previews (`reply_preview`) and `답글 N개 모두 보기 →`. Each post card is clickable (`Enter` or click) to open `#home-ap-thread` and has the controls reply (with optional `replies` count), boost, like, quote, and bookmark of `ClaireApInteractions` (`src/bible/static/js/ap_interactions.js`; [`FEDERATION.md`](FEDERATION.md) Section 28) | `GET /home-timeline`, `POST /api/federation/posts/states` |
| `#home-ap-thread` (personal User Home only) | Interactive thread panel showing oldest-first ancestor chain, focused post, and depth-capped (max 3) DFS reply tree with actor avatars, plain-text segments, `lead_mentions`, optional sandboxed `<iframe class="uh-th-frame" sandbox="">` body toggle, `role="status"` live fetch polling without focus steal, owner/admin hide/unhide moderation, and `#uh-thread-title` focus management with origin restore on `← 타임라인`, `Esc`, or browser Back | `GET /posts/{post_id}/thread`, `GET /posts/{post_id}/thread/{key}`, `POST /api/federation/opinions/hide` |
| `#home-ap-connections` (personal User Home only) | Right-column (`>= 820px`) or full-slot (`< 820px`) panel with WAI-ARIA `tablist`/`tabpanel` (`posts`, `following`, `followers`), posts summary with timeline filter cells and accessible 12-month bar chart, actor avatars, canonical `@handle` and unknown-account fallback rendering, client-side search, 40-row pagination, `j`/`k` and `Esc` keyboard navigation, owner actions (`프로필` lookup link, async `맞팔로우하기` with bounded auto-accept polling, inline-confirmed `팔로워 제거`/`언팔로우`, visibility footer linking to `/account/federation#pref-federation-hide-collections`), bounded background refresh on `hydrating: true`, and visitor `hide_collections` notice | `GET /api/federation/followers`, `GET /api/federation/following`, `GET /home-followers`, `GET /home-following`, `POST /api/federation/following`, `DELETE /api/federation/followers`, `DELETE /api/federation/following/{id}` |
| `#home-facts` | Theme label, documents, entities, relations, and time of the last ingestion (`home.facts.last_ingest`) or last contribution on shared KBs (`home.facts.last_contribution`, `"마지막 기여 {time}"`) | `GET /stats`; `fetched_at` of the first document row |
| `#home-kb-summary` (shared KBs) | Shared KB tags (knowledge type, join policy, member role, archive state) and description | `GET /kb/{number}/` (`Accept: application/json`) |
| `#home-flow` (personal KB owner only) | Three links to `/syndication?stage=` with `collect`, `ingest`, or `mediate` (`#home-flow-mediate`), with live counts (`팔로잉` counts accepted follows only); hidden on shared KBs, theme workspaces, and non-owner scopes | `GET /api/feeds`, `GET /api/federation/following?limit=1&state=accepted`, `GET /api/federation/status`, `GET /api/federation/timeline?limit=1`, `GET /api/syndication/mediation`, `GET /stats`. A route that fails gives no count. |
| `#home-recent` | First five visible documents (`home.recent.title` on personal KBs; `home.recent.title_shared` `"최근 기여"` on shared KBs): source type, title, time, entity count | Document list; the entity count is the number of graph nodes whose `sources` has the document |
| `#home-shared-manage` (shared KBs) | Shared KB moderation/management (`home.shared.manage_title` `"중재자 및 관리"`) or participation (`home.shared.actions_title` `"공유 지식 베이스 참여"`), action buttons via `ClaireKbDialogs.kbActionsHtml`, Document Merge link when `canDocumentMerge()`, membership note, and `kb.pub.kb_ingest_blocked_desc` / `kb.pub.login_to_act` | `GET /kb/{number}/` (`Accept: application/json`), `ClaireKbDialogs` (`src/bible/static/js/kb_dialogs.js`) |
| `#home-shared-members` (shared KBs) | Member list (`kb.pub.kb_members_roles`) with `@username` links and `kb.role.<role>` / `kb.member_state.<state>` tags, or `home.shared.members_empty` (`"아직 구성원이 없습니다."`) when empty | `GET /kb/{number}/members` |
| `#home-map` | Knowledge map: mini map and three lists (Section 4.4) | `GET /graph` |
| `#home-maint` (owner only) | Rows for `missing_detail_docs` and `mismatched` above 0, each with the command `./cb-manuscript app format-migrate --apply` and a copy button | `format_status` of `GET /documents` |

The legacy `#home-decisions` card was removed with the retirement of the user-home and workspace Decision Stream UI (`src/claire/extract/decision.py`, `documents.meta["resolution_log"]`, `/resolution/decisions`, `/resolution/rollback`, and `review_decisions` in `src/claire/ops/graph_bundle_review.py` remain intact; the Heatmap Matrix feature was removed in schema v95).

A click on a document row opens the reader. A click on an entity row calls `loadNode()` and opens the context panel; the view does not change.

### 4.4 Knowledge Map

**[code]** `getGraphInsightLists()` gives three lists of five entities each:

- Hubs: highest `degree` first.
- Bridges: highest `sources.length` first, then `degree`. An entity without a document is not in the list.
- Added in the last 7 days: `created_at` (from `GET /graph`) in the last 7 days, newest first. The column is hidden when the list is empty.

The mini map (`drawHomeMiniMap()`) is one static drawing on a 2D canvas. `computeHomeMiniLayout()` runs the engine `Simulation` (`setTopology()`, `snapToHomes()`, `warmup()`) without a `Network` instance and caches the result for each theme, node count, and edge count. A click opens the graph view.

### 4.5 Graph View: Inferred Edges, Edge Proof Inspector, and 2.5D Layer Legend

- **[code]** **Edge metadata (`normalizeGraphPayload()` in `app.js`)**: Every primary edge keeps `inferred`, `origin`, `rule_id`, `valid_from`, `valid_to`, `contradiction_group_id`, and `sources` from `GET /graph` (`src/claire/api/server.py`) and `GET /api/v1/kbs/{kb}/graph`.
- **[code]** **Inferred-edge filter bar (`#inferred-filter-bar`)**: Mounted inside `#netwrap` below `#legendbar`. Provides the native switch `#inferred-edges-toggle` (`showInferredEdges`) and filter chips `[data-inferred-filter="all|asserted|symmetry|transitivity"]` (`inferredOriginFilter`). `applyView()` filters primary edges while keeping bridge and remote edges controlled by 2.5D layer visibility. Edges with `inferred === true` render with dashed strokes (`[6, 4]`), the `--proto` token color, and an inference badge in the hover `title`.
- **[code]** **Edge proof inspector (`openEdgeProofCard()`)**: Selecting a single non-bridge edge via `selectEdge` renders `.console-subcard.edge-proof-card` inside `#panel` with clickable source and target entity buttons (`[data-proof-node]`), predicate label, asserted/inferred pill, rule badge (`RULE_SYMMETRY`, `RULE_TRANSITIVE_2HOP`, `RULE_TRANSITIVE_3HOP`), `[valid_from, valid_to)` temporal bounds, `.pref-pill-contradiction` warning badge when `contradiction_group_id` is set, and `#edge-proof-sources-slot` listing clickable supporting documents (`.edge-proof-doc-open` and new-tab `.edge-proof-doc-newtab` links).
- **[code]** **2.5D layer legend (`renderLayerStackLegend()`)**: `#layerstack` renders inside `#gctxrow` so it does not overlap `#legendbar` or `#inferred-filter-bar`. Remote layer rows show human-readable new-tab links (`a.layerstack-link` to `/themes/{themeNumber}/` and `a.layerstack-kb-link` to `/kb/{kbNumber}/`), and personal owners or shared KB moderators/admins see `.layerstack-manage-link` linking to `/settings/kb#layers` or `/syndication?stage=contribute&tab=kb_manage&kb={kbNumber}&subtab=layers`.

---

## 5. Document Context

**[code]** `loadDocPanel()` calls `renderDocPanel()`, which renders the document context in three tabs (`DOC_CTX_TABS`: `links`, `entities`, `source`). The tabs are a `tablist`; a `keydown` handler on `#panel` moves the selection with the arrow keys (`switchDocCtxTab()`).

| Tab | Content |
| :--- | :--- |
| Links | Local graph (`renderLocalGraphHtml()`) and up to five documents that share entities with the open document (`computeSharedDocs()`), with the count |
| Entities | All entities of the document (`docNodes()`, highest degree first) with type, first observation, and degree |
| Source | Source text facts (URL, more sources, fetch time, source type, author, publication time, character counts, notices, raw file link), the provider and the model of the latest extraction, and the resolution entries for each stage class |

The document context panel does not render passive statement-count lines (`#ctx-doc-statements`) or inline worldview judgement buttons; personal document worldview judgement lives in Syndication Stage 3 (`#mediate-wv-unjudged-bar`, Section 11.6) and `/settings/kb`.

Local graph: an inline SVG. Center: the document. Ring 1: up to 24 entities of the document, highest degree first. Ring 2: up to 12 entities of other documents that have a relation with a ring 1 entity, from the edges of `GET /graph`. A text gives the number of entities that are not shown. Before `GET /graph` is loaded, the drawing has ring 1 only. A hover on an entity calls `setEntityHoverHighlight()`, which marks the same entity in the lists, the cards, and the reader marks.

Stage classes (`resolutionStageBadge()`): `exact_match`, `alias_match`, `acronym_match` give "rule" (solid); `high_confidence_vector` and `borderline_llm_judge` give the class with the score (dashed); `no_match` gives "new entity" (solid). Another stage shows its name as text.

---

## 6. Reader

### 6.1 Meta Line

**[code]** `docMetaHtml(dc, options)` (`reader.js`) makes the first line below the title (`p.docmeta`):

- Left part: links to the source. "Open the source" when `url` is a web URL; "open the raw file" (`/document/raw?id=`) when `has_raw_file` is true and the user can ingest or `can_access_raw` is true; "open the transcript" for an STT document; the presentation PDF link.
- Right part (`.docmeta-tags`): tags of the ingestion, all with the classes `prov det`: parser fallback, PDF encoding flaw, scanned PDF, bundle (CC×PDF or STT×PDF), STT, CC, image transcription, the source badge, and the model badge.
- Source badge: `data-source-badge="full"` when raw text is stored; `data-source-badge="partial"` with the two character counts when `raw_truncated` is true. The reason of the cut is the hover text and `data-trunc` (`references`, `appendix`, `appendix-references`, `stt`, `limit`).
- Model badge (`.model-badge`): `extraction_model` of `GET /document`, to the right of the source badge. Without a model, the badge shows `extraction_client` (the name of the agent client, `data-model-badge="client"`) for an agent client extraction and `extraction_provider` for a server provider. An agent client extraction without a model and without a client name shows no badge. The Source tab of the context panel shows the client name in the row `#ctx-src-client` for each agent client extraction.
- The meta line has no author and no publication date. The Source tab of the context panel shows them (Section 5).

The share page keeps its own truncation tag, because it has no source badge.

### 6.2 Entity Marks

**[code]** `applyEntityMarks()` (`reader.js`) marks the names of the entities of the open document in the reader text with the CSS Custom Highlight API (`CSS.highlights`, highlights `claire-entity` and `claire-entity-hover`, style `::highlight(claire-entity)` in `reader.css`). The document tree does not change.

- Candidates: names and aliases of `nodes` of `GET /document`. The identifier is not a candidate. A name of fewer than 2 characters is not a candidate. A name of 2 or 3 ASCII letters or digits must match with the same case; other names match after `toLowerCase()`.
- A candidate string that belongs to two entities gets no mark. Longest candidate first; an overlapping match is dropped. An ASCII letter or digit directly before or after a match blocks it.
- Text nodes: inside `p`, `li`, `td`, `th`; not inside headings, `code`, `pre`, `a`, `.katex`.
- Limits: no marks when the text has more than 400,000 characters or the document has more than 300 candidate names. `#rlegend` then says that the marks are off.
- No marks without `CSS.highlights`, on the share page, or when `localStorage` key `claireEntityMarks` is `'0'`.
- A click on a mark (position from `caretPositionFromPoint()` or `caretRangeFromPoint()`) selects the entity with `GET /node`. It starts no write.

---

## 7. Command Palette

**[code]** `<dialog id="cmdpalette" closedby="any">` opens with `showModal()`. Ctrl+K (or the Command key with K) opens it and closes it, also when the focus is in a text field; the `/` key is not bound. The key is bound when `command_palette.js` loads and the events of the dialog are bound when it opens, thus a page that does not call `ClaireCommandPalette.init()` (the public pages) has a palette that works. The hint in `#palettetrigger` is `Ctrl K`; `appbar.js` changes it to `⌘K` on an Apple device. `#palettetrigger` in the shared `.appbar-center` opens it on every page, and `#palettebtn` inside `#pop-hamburger-menu` also opens it on the workspace. A browser without `closedby` gets a click handler in `appbar.js` / `command_palette.js` that checks the dialog rectangle.

Rows of the workspace configuration (`ClaireCommandPalette.init()` in `app.js`):

- Commands: home, graph, ingest, light theme, dark theme, and purge (owner only, on a personal knowledge base).
- Documents: up to 10 from the loaded list, then up to 10 from `GET /documents` with `q` (the keywords `is:missing-detail` and `is:mismatched` set the `detail` filter).
- Entities: the graph nodes in the client.
- One row that runs `runFullTextSearch()` with the input text: it selects the document list, puts the text in `#q`, and calls `doDocServerSearch()`.

- Fediverse lookup (each page, first group "페디버스"): when the input is a handle (`@name@host`, `name@host`, `acct:name@host`) or an `http(s)` address and the visitor has an account (`viewerAccount` of the configuration, else one `GET /api/federation/status`), one row offers the lookup. Enter sends `POST /api/federation/lookup`; no request goes out for a key. The row then shows the actor or the post as plain text, or the refusal with a second try. Enter on the result calls `onLookupResult` of the configuration (`/syndication`) or opens `/syndication?stage=collect&lookup=<target>`. [`FEDERATION.md`](FEDERATION.md) Section 30.

Each row calls a function that exists. `/syndication` loads the same module with its own configuration.

---

## 8. Ingest Cockpit and Active Jobs

**[code]** Server: each ingest, re-ingest, and regenerate runs in `active_job()` (`src/claire/ingest/active.py`; kinds `ingest` in `ingest/pipeline.py`, `reingest` and `regenerate` in `ingest/service.py`). Each job has a file `data/active_jobs/<job_id>.json`; `active_ingest.json` is a copy of the primary job for older clients. Limits: 4 slots (`_MAX_EXPENSIVE_JOBS`), a job without an update for 600s is stale, a completed job stays for 30s for ephemeral status handoff. Active job records do not contain `heatmap_matrix`; they carry volatile `events` (up to 16 recent factual progress or `decision` events, cleared to `[]` when `active` becomes `false`) and volatile `counts` (`entities_created`, `entities_linked`, `relations_added`, not persisted to SQLite). `GET /stats` and `GET /ingest/active` give `active_jobs` and `active_ingest`: each job of the requester's account in full, and the other jobs of the selected knowledge base without `payload`, `account_id`, and `inbox_id` only to a requester who sees its hidden documents (`src/claire/ingest/active.py::jobs_for_requester`; `GET /api/v1/kbs/{kb}` uses the same rule). An anonymous requester gets no job. The status banner (`ClaireStatusBanner.show` in `app.js`) writes its message as text or as DOM nodes, never as an HTML string. `ClaireI18n.tNodes` and `ClaireI18n.tHtml` (`i18n.js`) interpolate parameters as text nodes or as escaped HTML.

**[code]** Regenerate: the dialog `#modal-regen` has one run button, `#btn-submit-regen` in the footer; the dry run result (`POST /regenerate` with `dry_run`) only shows the targets. A target with `error` in the result is a failure: when all targets failed, the job ends with stage `error` and the panel shows `ws.regen.failed_title` and the errors; when some failed, the job message counts them and the panel shows `ws.regen.partial_failed`. `/syndication` keeps the dialog open with the error.

**[code]** Client: the `matrix` view (`#matrixwrap`) is the volatile, factual ingest cockpit. It never auto-opens on Home, boot, or background polling while the user is on Home, Graph, or a completed document. It opens only when:
- the user enters an incomplete document (`openReader` detects `extraction_status === "pending"` or an active running job targeting that document, and calls `openCockpitForDoc`), or
- the user starts an interactive ingest or reingest (`initIngestCockpitView`).

It displays the status, theme, and kind badges, the target document title (`#matrix-target-doc`), the real 5-stage stepper (`fetch`, `extract`, `resolve`, `detail`, `done`; `#cockpit-desktop-stepper` and `#cockpit-mobile-stepper` below 768px) with stage counter (`#cockpit-stage-counter`, for example `1 / 5`), the real elapsed timer (`#cockpit-elapsed-time`), the telemetry bar (`#matrix-progress-banner`) with the worker spinner, current server message (`#matrix-progress-msg`), and factual metric pills (`#cockpit-telemetry-metrics`). Below the header, `#cockpit-process-view` shows:
- `#cockpit-activity-panel`: a chronological log of real server progress events (`#cockpit-activity-log`), or a factual staged/pending waiting notice (`#cockpit-staged-notice`) when a document awaits agent extraction; and
- `#cockpit-resolution-panel` (hidden until real `decision` events arrive): compact factual entity resolution counters and rows (`#cockpit-resolution-list`) from real `decision` events (created, merged, cross-linked, with optional score).

The heatmap table (`#matrix-table`), swatches, density bar, cell inspector, legend, and owner confirmation button (`#matrix-confirm-btn`) are removed. `startFastIngestPolling()` polls `GET /stats` every 1.5s while tracking a job. The cockpit is volatile and auto-disposes (`disposeCockpitView()`): on completion (job inactive or target document no longer `pending`), it clears all in-memory cockpit state with zero `doc_matrix_*` browser storage and no owner confirm/purge step, resumes the graph, refreshes documents and graph, and transitions directly to `#reader`. On error or cancellation without a document, it shows the error and exits the cockpit without confirmation. Leaving `matrix` for another center view also disposes the volatile state immediately. The progress messages come from the server and are not catalog text ([`I18N.md`](I18N.md) §6).

---

## 9. Line Icons

**[code]** All icons of the web UI are inline SVG line icons with `stroke: currentColor`. Markup uses an empty `<span data-icon="name">`; `ClaireIcons.hydrate()` fills it. Scripts use `ClaireIcons.svg(name)`; the console renderers use `icon_html(name)` (`src/claire/api/accounts_routes/common.py`). The view navigation and the bar buttons of `index.html` have inline `<svg class="lineicon">` elements. Exceptions and the test: [`PRINCIPLES.md`](../PRINCIPLES.md) G1 (`tests/test_ui_line_icons.py`).

---

## 10. Tests

| Kind | Test |
| :--- | :--- |
| End-to-end | `e2e/workspace.spec.js` (home view, document context, local graph, entity marks, palette, narrow screens), `e2e/silvercord_rendering.spec.js` (public KB parity, `/workspace` entry, desktop pull-out graph, mobile bottom bar & modal `<dialog>`, Opinions prototype, private `link_access=1` isolation), `e2e/app_bar.spec.js`, `e2e/ingest_queue_panel.spec.js` (Ingest Queue quick panel Option A/C, unified 4-cell slot meter, retry, theme & mobile parity), `e2e/line_icons.spec.js`, `e2e/workspace_i18n.spec.js`, `e2e/console_ui_consistency.spec.js` (unified console card/button/heading styles, switch controls, sticky TOC, and responsive layout across `/account/*`, `/settings/*`, and `/admin/*`), `e2e/frontend_platform_contracts.spec.js` (`<meta name="color-scheme">`, computed `colorScheme`, `window.ClaireApi`, `window.ClaireUi.yieldToMain`, and `role="switch"` on console switches), `e2e/account_area.spec.js` (account area paths, retired legacy paths, administrator WebMCP page) |
| Markers and runtime | `tests/test_graphview.py`, `tests/test_graphview_runtime.py`, `tests/test_silvercord_rendering.py` |
| Frontend static lint & platform contracts | `tests/test_biome_lint.py` (`biome.json` and `ops/lint/biome/` GritQL rules over `src/bible/static/js` and `src/bible/static/css`, invoked in `scripts/ci.sh` via `scripts/install_biome.sh`), `tests/test_frontend_api_contract.py` (`ClaireApi` route registry against `src/claire/api/server.py::create_app`, `ClaireUi.yieldToMain`, `timeoutMs`/`TimeoutError`, template and `src/bible/web/pages.py` bundle order) |
| Console UI contract | `tests/test_console_ui_contract.py` (Python builder unit tests, route-level shell and non-nested card contract checks, non-admin CL11 isolation, static JS and partial guardrails) |
| Active jobs | `tests/test_active_job_slots.py`, `tests/test_active_jobs_theme_isolation.py`, `tests/test_active_jobs_requester_scope.py`, `e2e/status_banner_text.spec.js` |

Tests that fail before a change: [`IMPLEMENTATION_STATUS.md`](IMPLEMENTATION_STATUS.md) §3.

### 10.1 Browser Policy & Frontend Platform Contracts

- **[code] [decision]** Following [`PRINCIPLES.md`](../PRINCIPLES.md) G2 and [`DECISIONS.md`](DECISIONS.md), the UI targets Baseline Widely Available features without external polyfills, bundlers, or `node_modules`:
  - **Color scheme & high contrast**: Templates declare `<meta name="color-scheme" content="light dark"/>` and `src/bible/static/css/theme.css` sets `color-scheme` on `:root`, `[data-theme="light"]`, and `[data-theme="dark"]` plus `@media (forced-colors: active)` border and `:focus-visible` fallbacks.
  - **Progressive enhancements**: `src/bible/static/js/shared_ui.js` adds `role="switch"` on `input[type="checkbox"][switch]` when `!("switch" in HTMLInputElement.prototype)`, provides `ClaireUi.yieldToMain()` (`scheduler.yield()` with `setTimeout(..., 0)` fallback), and supports `priority`, `signal`, and `timeoutMs` (`AbortSignal.timeout()` / `AbortSignal.any()` with `"timeout"` vs `"aborted"` mapping).
  - **Safe DOM & static hygiene**: Scripts avoid `innerHTML = ""` (prefer `replaceChildren()` / `textContent`), `eval()`, `document.write()`, deprecated `fetch` `importance`, legacy `var(--error)`, and `color-mix(in oklch, ...)`, enforced by `biome.json` and `ops/lint/biome/`.
  - **Canonical endpoint registry**: `src/bible/static/js/api_endpoints.js` (`window.ClaireApi`) is loaded after `i18n.js` and before `shared_ui.js` across templates (`console_shell.html`, `index.html`, `syndication.html`, `share.html`, `public_home.html`, `public_kb.html`, `src/claire/api/public_kb_routes.py::render_public_kb_page`) and `src/bible/web/pages.py` standalone bundles.

---

## 11. Console UI System

**[code]** All routes under `/account/*`, `/settings/*`, and `/admin/*` render inside `src/claire/api/templates/console_shell.html`. The shell loads `src/bible/static/css/console_ui.css`, `src/bible/static/js/console_shell.js`, and `src/bible/static/js/console_ui.js` in that order (with `console_ui.js` before `manage_panels.js`).

### 11.1 Stylesheet (`src/bible/static/css/console_ui.css`)

- **Shell and responsive navigation**: `.console-shell`, `.console-body`, `.console-sidebar`, `.console-main`, `.console-layout` (`.has-toc` when `#console-section-body` contains 3 or more visible `h2` headings), `.console-toc`, `.console-mob-bar`, and `.console-drawer`.
- **Unboxed host and cards**: `.console-host` provides a gap-spaced flex column without card borders. Top-level cards (`.console-subcard`, `.card`, `.pref-card`) share identical background, border, border-radius (`0.625rem`), padding (`1rem 1.125rem`), and heading typography (`0.9375rem`, weight `700`).
- **Controls and data blocks**: `.console-card-head`, `.is-split` (`.console-split-meta`, `.console-split-ctrl`), `.console-field`, `.console-form-row`, `.console-form-grid`, `.console-actions`, `.console-kv`, `.pref-input`, `.pref-select`, `.console-textarea`, `.pref-btn` (`.pref-btn-accent`, `.pref-btn-pri`, `.pref-btn-danger`, `.pref-btn-sm`), native checkbox switches (`input[type="checkbox"][switch]`), `.pref-table-wrap` / `.pref-table`, `.pref-notice`, `.result`, `.pref-stat-row` / `.pref-stat`, `.pref-pill`, and `.proto-badge`.
- **Console-scoped `.claire-*` overrides**: Rules prefixed with `.console-shell` (and `body[data-active-area] dialog.claire-dlg`) align `.claire-card`, `.claire-btn`, `.claire-input`, `.claire-select`, `.claire-textarea`, `.claire-note`, `.claire-tag`, `.claire-srow`, `.claire-kpis`, `.claire-tw`, and `.claire-table` with the console design system while keeping public pages and workspace pages unchanged. Error states use `var(--danger)` and never `var(--error)`.

### 11.2 Python Builders (`src/claire/api/accounts_routes/console_ui.py`)

`console_ui.py` exports 13 typed HTML builder functions that escape untrusted text and validate card tags (`section`, `div`, `form`, `article`) and attribute names:

| Function | Output |
| :--- | :--- |
| `console_card` | `<section class="console-subcard">` (or `div`, `form`, `article`) with optional icon, badge, hint, and `.console-card-head` actions |
| `console_form_card` | `<form class="console-subcard">` wrapper around `console_card` with `action` and `method` attributes |
| `console_host` | Unboxed `<div class="console-host">` container with optional `outer_id` and `data-*-panel-host` / `data-console-host` attributes |
| `console_field` | `<label class="console-field">` with escaped label text, control HTML, and optional `.console-field-hint` |
| `console_toggle_row` | `.pref-row` row with `<input type="checkbox" switch>` |
| `console_table` | `<div class="pref-table-wrap"><table class="pref-table">` with escaped header cells |
| `console_notice` | `<div class="pref-notice" data-tone="...">` notice banner |
| `console_kv` | `<dl class="console-kv">` key-value list supporting plain tuples or row mappings |
| `console_result` | `<p class="result" role="status" aria-live="polite">` feedback line |
| `console_stat_row` | `<div class="pref-stat-row">` KPI grid container |
| `console_actions` | `<div class="console-actions">` button and link row |
| `console_pill` | `<span class="pref-pill" data-tone="...">` status pill |
| `time_html` | `<time datetime="<TR1>" data-claire-time="<kind>"><TR1></time>`: a time for a person (kinds `dateTime`, `date`, `clock`, `relative`). `ClaireTime.upgrade` replaces the text; a reader without scripts sees the TR1 text. `common.format_ts_html` gives it or `-` |

### 11.3 Client Builders (`src/bible/static/js/console_ui.js`)

`window.ClaireConsoleUI` exposes client-side equivalents for dynamic panels (`manage_panels.js`, `console_admin.js`, `console_kb.js`, and sibling console scripts):

- `esc(v)` and `icon(name)`
- `card(opts)`, `field(opts)`, `toggleRow(opts)`, `notice(html, tone, extraClass, attrs)`, `pill(text, tone, extraClass, attrs)`, `table(opts)`, `statRow(items, attrs)`, `kv(rows, attrs)`, `result(id, attrs)`, `btn(label, opts)`, and `actions(html, extraClass)`

`window.ClaireConsoleShell` (`console_shell.js`) runs `enhance(targetRoot)` on load, on tab changes (`[role="tab"]` clicks and `claire:tabchange`), and on DOM mutations inside `#console-section-body` to enhance split cards, inject `td[data-label]`, update `#console-toc`, and hydrate line icons.

### 11.3a Times for people (`src/bible/static/js/time.js`)

**[code]** ([TIME_AND_LOG_UNIFICATION_DESIGN.md](../design/TIME_AND_LOG_UNIFICATION_DESIGN.md) Section 3.6, unit TL5.) `window.ClaireTime` is the one place that formats a time for a person in the browser. Language: `document.documentElement.lang`. Zone: `data-time-zone` of the root element (the zone that the person selected), else the browser zone.

- `dateTime(seconds)` (`dateStyle: "medium"`, `timeStyle: "short"`), `date(seconds)`, `clock(seconds)` (`timeStyle: "medium"`), `relative(seconds)` (`Intl.RelativeTimeFormat`; more than 30 days gives `date`), `dayKey(seconds)` (`YYYY-MM-DD` in the zone, for grouping), `zone()`, `offsetText()` (`UTC+09:00`), `zoneText()` (`Asia/Seoul (UTC+09:00)`), `utcText(seconds)` (TR1), `element(seconds, kind)` and `html(seconds, kind)` (a `<time>` with the TR1 `datetime`, the text of the kind, and a title with the full date, time, and zone name), `upgrade(root)` (fills each `<time data-claire-time>`), `instant(inputValue)` (Unix seconds of a date or datetime-local value in the zone, TR7).
- At the start `time.js` calls `upgrade(document)` and, on a page of a signed-in person (`data-time-zone-seen` on the root element), reports the browser zone (ACCOUNTS.md, time zone of an account).
- `console_shell.html`, the public templates with scripts, and the bundles of the workspace, syndication, and shared pages (`bible/web/pages.py`) load `time.js` before the other scripts. The browser date places (`app.js`, `appbar.js`, the console scripts, `manage_panels.js`, `silvercord_opinions.js`, the syndication scripts, `user_home_ap.js`, `share.html`) use `ClaireTime` and keep no own date format. Number formats (`toLocaleString` on numbers) do not change.
- The day and month limits on `/account/profile` (`data-usage-stat="tokens"` and `"ingests"`) show the next reset instant (`data-usage-reset`, `time_html`): the stored day stays the UTC day (U9).

### 11.4 Shared Pipeline View (`/support/pipeline`)

- **[code] [decision]** `/support/pipeline` (`SUPPORT_PIPELINE_SPEC` in `src/claire/api/accounts_routes/console.py`) renders inside `console_shell.html`, loading `/static/css/pipeline_flow.css` via `$extra_styles_html` and `/static/js/pipeline_flow.js` via `$extra_scripts_html`. `support_pipeline_body` in `src/claire/api/accounts_routes/pipeline.py` keeps `data-toc-tabs="1"` across `flow`, `media`, and admin-only `records` tabs.
- **[code] [decision]** In the `flow` tab (`Q4`), a single top-level `.console-subcard#pipeline-graph` replaces the legacy prose cards (`_api_flow_card`, `_client_flow_card`, `_other_ai_card`) and hosts `render_pipeline_mount_html(build_pipeline_view_data(...))`: `.claire-pipeline-mount[data-pipeline-mount][data-pipeline-json-id="claire-pipeline-data"]` plus `<script id="claire-pipeline-data" type="application/json">` with `<`, `>`, and `&` Unicode-escaped.
- **[code] [decision]** `ClairePipelineFlow` (`src/bible/static/js/pipeline_flow.js`) renders the Proposal 4 (Gemini Neon) 5-stage optical prism shared with `/about`: `[data-p4-mode="provider"|"client"]` extraction fork toggle, `#p4-motion-btn` motion Pause/Resume toggle, 5 clickable `.p4-node[data-p4-stage]` beats (`ArrowLeft`/`ArrowRight`/`ArrowUp`/`ArrowDown`/`Home`/`End` and `[data-p4-step]`), Beat 03 rendition switcher vs AED9 nonce shield, Beat 04 interactive 5-Gate optical meter (`showSimulators: True` for logged-in members scoped to their own BYOK/account models, `Q5`), Beat 05 SVG constellation, `details.p4-acc` accordions, and strict `showJev: True` gating to `viewer="admin"` only (`jev-latest`, `gemini-decision-1`, `#pipeline-recent`, `#pipeline-fallbacks`, and `/admin/*` links remain hidden from `member` and `public` viewers).
- **[code]** The `media` tab retains `#pipeline-stt-order`, `#pipeline-vlm`, and `#pipeline-fixed`; the `records` tab retains admin-only `#pipeline-recent` and `#pipeline-fallbacks`. Tests: `tests/test_support_pipeline.py`, `e2e/support_pipeline.spec.js`.

### 11.5 Document Merge Console UI

- **[code]** Document Merge and Split replaces the retired legacy `/dedup/*` near-duplicate merge UI across the console (`console_shell.html`, `.console-host`, `ClaireConsoleUI`, `AGENTS.md` Console UI rules):
  - **Shared KB (`/syndication?stage=contribute&tab=kb_manage&kb={n}&subtab=merge`)**: Dedicated `merge` ("문서 병합") tab visible only when the caller has the `document_merge` capability (moderators and server administrator; excluded for collaborators). Supports `?proposal={id}` and `?merge={id}` query deep links from notifications (`NOTIFICATIONS.md` §4).
  - **Personal KB (`/settings/kb?tab=personal`)**: Document Merge panel for the personal knowledge base owner, with the same `?proposal={id}` and `?merge={id}` deep links.
  - **Admin Graph Maintenance (`/admin/graph`, `src/claire/api/accounts_routes/graph_maintenance.py::admin_graph_body`, `src/bible/static/js/console_graph.js`)**: Replaces the legacy `/dedup/*` card with Document Merge settings (`GET`/`PUT /api/admin/graph/document-merge/settings`), on-demand sweep execution (`POST /api/admin/graph/document-merge/sweep`), label precision report and per-KB counts (`GET /api/admin/graph/document-merge/report`, showing counts only for other accounts' personal KBs), and proposal inspection (`GET /api/admin/graph/document-merge/proposals`).
- **Proposal and Merge Cards (`DOCUMENT_MERGE_AND_SPLIT_DESIGN.md` §11)**: Proposal cards show kind, members, compilation order and proposed title, deterministic signals, LLM relation/confidence/rationale/verified quotes, and predicted `apply` effects, with person-only verdict buttons (`apply` `.pref-btn-accent`, `reject` `.pref-btn` + optional note, `unsure` `.pref-btn`) and no member-selection or representative-selection checkboxes (`R1`). Merge cards show members, kind, applied metadata, proposal link, successor chain, and `.pref-btn-danger` split control (with reason, no step-up required).

### 11.6 Layer Subscriptions, Canonical Theme KBs, and Admin TBox Graph UI

- **[code]** **Layer and bridge tab (`src/bible/static/js/console_kb.js`, `src/bible/static/js/console_layers.js`)**: `/settings/kb` and Stage 3 `공유 KB 관리` (`/syndication?stage=contribute&tab=kb_manage`) render `#settings-kb-layers-host` and `#settings-kb-manage-layers-host` (`src/claire/api/accounts_routes/console.py::_layers_bridges_host` and `src/bible/templates/syndication.html`), mounted into the `layers` tab (`#layers` URL hash supported) with three top-level `.console-subcard` sections:
  - `#layers-subscriptions-card`: lists active subscriptions (`GET /api/v1/kbs/{kb}/layers`) for both direct KBs (`target_kind = "kb"`, `available_kbs`) and themes (`target_kind = "theme"`, `available_themes`) with `KB 직접`/`테마` pills, theme/KB new-tab links, `preferred_kb_number` selector + open link, `auto_ground_ingest` native switch (`PATCH`), stale-vs-purge unsubscribe modal (`DELETE ?purge_bridges=...`), and inline subscription creation (`#layers-subscribe-form`).
  - `#layers-suggestions-card`: filterable review queue (`GET /api/v1/kbs/{kb}/bridge-suggestions`) with `pending`/`accepted`/`dismissed`/`all` filters, `#layers-sugg-subscribe` option, and Accept/Dismiss actions.
  - `#layers-bridges-card`: filterable cross-layer bridge table (`GET /api/v1/kbs/{kb}/bridges`) with reject (`?reject=true`) and delete controls plus inline manual bridge form (`#layers-manual-bridge-form`) supporting direct KB or theme targets and surfacing `422` worldview/homonym guards cleanly.
- **[code]** **3-Stage Syndication Workbench & Unified Mediation Hub (`src/bible/templates/syndication.html`, `src/bible/static/js/syndication_client.js`, `src/bible/static/js/syndication_feeds.js`, `src/bible/static/js/syndication_live.js`, `src/bible/static/js/syndication_mediation.js`)**:
  - **3 stages**: `collect` (`1. 교류`), `ingest` (`2. 적재/발행`, merging the published filter/count into Stage 2; `?stage=publish` opens Stage 2 with the published filter active), and `mediate` (`3. 기여/중재`, with `?stage=contribute` accepted as a first-class alias; `#panel-mediate` backed by `GET /api/syndication/mediation`).
  - **Stage 1 In-App Link Reader (`#modal-link-reader`)**: renders extracted external links (`item.links`) as clickable chips calling `POST /api/syndication/link-preview` and rendering plain text paragraphs via `textContent` (zero untrusted HTML). Clicking `「적재하기」` switches to Stage 2 and fills `#synd-onestop-url`.
  - **Stage 2 One-Stop Ingest & Direct KB Layers (`#panel-kb`)**: top `#synd-onestop-bar` (`#synd-onestop-url`, `#synd-onestop-target`) calls `POST /api/v1/kbs/personal/ingest` with optional `target_kb_number`; a `contribution_error` of `worldview_unjudged` shows `[data-onestop-judge-retry="1"]`, which judges the document and contributes it again; the success text has the kept and dropped statement counts; left tree includes published/unrouted streams, `#tree-route-kbs` drag-and-drop shared KB targets (a refusal of the projection shows the `#synd-route-guardrail` guardrail banner with `[data-guardrail-judge-route="1"]` and the note about provider tokens; the success text has the kept and dropped statement counts), and `#tree-ref-layers` with `#btn-layer-connect` -> `#modal-layer-connect` for direct KB or theme layer subscriptions. Stage 2 reader and stream cards do not display passive worldview statement-count chips.
  - **Stage 3 Unified Contribution/Mediation Hub (`#panel-mediate`)**: organized around a single-row Workflow Graph tablist (`.synd-mediate-workflow`, `role="tablist"`, keyboard `ArrowLeft`/`ArrowRight`/`Home`/`End`, URL-synced via `history.pushState`/`popstate`) backed by `GET /api/syndication/mediation` (`contributions`, `bridges`, `counts` with `total = contributions + bridges + unjudged_documents`, `routable_kbs`, `curatable_kbs`, `personal_worldview_summary`):
    - **Workflow nodes**: `worldview` (`현실/허구 구분`), `queue` (`기여/브리지 대기열`, default view), `kb_manage` (`공유 KB 관리`), and—injected only when `is_admin_viewer` is true (`<!-- __SYNDICATION_ADMIN_PANELS__ -->` and `<!-- __SYNDICATION_ADMIN_SCRIPTS__ -->` in `src/bible/web/pages.py` / `src/claire_bible/web/pages.py`, with `console.js.admin.*` catalog keys and `console_admin.js` stripped for non-admins)—`oversight` (`공유 KB 감독`, `#mediate-oversight-panel` -> `#admin-kb-host`) and `themes` (`테마 심사`, `#mediate-themes-panel` -> `#admin-themes-host`).
    - **`queue` (`기여/브리지 대기열`)**: exposes sub-filters `all`, `contributions`, `bridges`, `unjudged` (listing unjudged personal documents from `personal_worldview_summary.documents` with 1-click `[data-wv-judge-doc]`, batch judge, and jump-to-workbench actions), and `worldview` (synced to the `worldview` workflow node). Provides inline review for pending shared KB contributions (`PATCH /kb/{number}/contributions/{contrib}`; each row shows the knowledge type of the target and `source_statement_counts` in `[data-mediate-statements]`) and side-by-side bridge suggestions (`POST /api/v1/kbs/{kb}/bridge-suggestions/{id}/accept|dismiss`; the source entity carries its worldview tag) with zero page hops.
    - **`kb_manage` (`공유 KB 관리`)**: `#mediate-kb-manage-panel.synd-embedded-console.console-shell` lazily mounts `window.ClaireConsoleKb.mountManage()` into `#settings-kb-manage-host` (with parked `#settings-kb-manage-alias-host`, `#settings-kb-manage-doc-merge-host`, `#settings-kb-manage-layers-host`) and supports `?stage=contribute&tab=kb_manage&kb={n}&subtab={tab}&merge={id}` without page hops.
    - **`현실/허구 구분` (`worldview`) workbench**: `#mediate-wv-controls` lets the caller switch target KB (`#mediate-wv-kb` from `curatable_kbs`), filter by classification (`#mediate-wv-filter`: `all`, `mixed`, `fictional`, `real`, `unjudged`, `curated`), search entities (`#mediate-wv-search`), and—when `personal` has unjudged documents—judge them in `#mediate-wv-unjudged-bar` via batch `#mediate-wv-judge-all-btn` (`POST /api/v1/kbs/personal/worldview-judgement`) or per-document `[data-wv-judge-doc]` (`POST /api/v1/kbs/personal/documents/{docId}/worldview-judgement`). Selecting an entity from `GET /api/v1/kbs/{kb}/graph?include_inferred=false` loads `GET /api/v1/kbs/{kb}/entities/{id}?docs=brief` into `#mediate-detail` with calm rectangular `ClaireUi.worldviewBadge()`, `ClaireUi.fictionMark()`, `ClaireUi.worldviewDisputedMark()`, `ClaireUi.worldviewSourceHint()`, and (when `can_edit_worldview` is true) `ClaireUi.worldviewSegmentedHtml()` 1-click curation buttons calling `PATCH /api/v1/kbs/{kb}/entities/{id}/worldview` or `PATCH /api/v1/kbs/{kb}/propositions/{id}/worldview`.
  - **Direct contribution dialog (`ClaireKbDialogs.openNoThemePicker()`, `src/bible/static/js/kb_dialogs.js`)**: each document row (`label.claire-srow[data-doc-row]`) has the statement counts of `GET /documents`. With one target, the row also has the preview of the projection (`contributionPreview()`, `[data-contrib-preview]` with `data-preview-state="go|refused"`): to a real shared KB the real statements go in and the fictional statements stay out (showing `[data-projection-notice]` with a link to inspect the document first when `dropped > 0`), and a document with statements that are not judged or with no real statement is refused; to a fictional shared KB all statements go in. The toast after `POST /kb/{number}/contributions` has `kept_statements` and `dropped_statements`. `syndication_live.js` also shows mixed-projection notices on `#synd-batch-bar` (`[data-synd-projection-preview]`) and one-stop status results. A refusal `worldview_unjudged` adds `[data-judge-worldview-retry="1"]` with the note about provider tokens: it judges the refused documents (`POST /api/v1/kbs/personal/documents/{id}/worldview-judgement`) and contributes them again. The dry run of the automatic contribution shows `[data-dry-run-counts]` for each document.
  - **Shared KB moderation queue (`src/bible/static/js/console_kb.js`)**: pending contributions copied via real-KB projection display `[data-projection-warning="1"]` and `[data-queue-projection-notice="1"]` with kept/dropped counts and a `.pref-btn` link to inspect units (`[data-q-inspect-units="1"]`), contributors with prior `wrong_knowledge_type` rejections surface `[data-worldview-rejections]`, and reviewers have a 1-click `.pref-btn-danger` action (`[data-q-reject-worldview]`) to reject with `reason: "wrong_knowledge_type"`.
  - **Worldview judgement of all documents (`/settings/kb`, personal tab, `console_kb.js`)**: `#kb-judge-all-btn` sends `POST /api/v1/kbs/personal/worldview-judgement` and writes the result in `#kb-judge-all-msg` and a toast. The job view names the job kind `worldview_judgement`.
  - **Shared KB Workspace One-Stop Ingest (`src/bible/static/js/app.js`, `src/bible/static/js/ingest_dialogs.js`)**: active shared KBs where `KB_CAPS.has("contribute_direct")` open the ingest dialog with `#ingest-shared-onestop-notice` and submit `target_kb_number` to `POST /api/v1/kbs/personal/ingest`.
- **[code]** **Canonical shared KB on Stage 3 `테마 심사` (`/syndication?stage=contribute&tab=themes`, `src/bible/static/js/console_admin.js`)**: `initAdminThemesV2` renders human-readable theme and KB new-tab links without raw ID clutter, highlights the pinned canonical shared KB with `[data-theme-canonical-pill]`, and exposes `th_canonical_set` / `th_canonical_clear` row menu actions calling `PATCH /api/admin/themes/{number}`.
- **[code]** **Admin Graph Phase 2 (`src/bible/static/js/console_graph.js`, `src/claire/api/accounts_routes/graph_maintenance.py::admin_graph_body`)**:
  - `overviewCard()` and KB selectors use human-readable KB names and new-tab links (`open_kb`) without raw ID clutter.
  - `tboxReconcileCard()` (`#admin-graph-tbox-reconcile`) executes `POST /api/admin/graph/tbox/reconcile` in Dry-Run or Apply mode (`max_hops` 2 or 3) and renders `CUI.statRow` KPIs (`[data-tbox-kpi]`).
  - `contradictionsCard()` (`#admin-graph-contradictions`) shows KB/document new-tab links, proposition `origin`/`rule_id`/`confidence`, evidence quotes, inline `valid_from`/`valid_to` inputs (`[data-prop-save]` -> `PATCH /api/admin/graph/propositions/{prop_id}` `update_temporal`), and confirm-gated non-destructive retract (`[data-prop-retract]`).
  - `tboxSchemaCard()` (`#admin-graph-tbox-schema`) fetches `GET /api/admin/graph/tbox/schema` and switches between the 19-class inheritance/disjoint hierarchy (`#admin-graph-tbox-classes`) and searchable 14-relation axiom table (`#admin-graph-tbox-rel-tbody`). Tests: `tests/test_phase2_3_web_ui_api.py`, `e2e/phase2_3_web_ui.spec.js`.

---

## 12. Silvercord Document View (`/silvercord/{token}`)

**[code]** Every readable document request to `GET /silvercord/{token}` renders `src/bible/templates/share.html` with `src/bible/static/css/local_graph.css`, `src/bible/static/css/silvercord.css`, `src/bible/static/js/local_graph.js`, and `src/bible/static/js/silvercord.js` (bundled into `_SHARED_HTML` by `src/bible/web/pages.py`). Design principles are in [`SILVERCORD_RENDERING_DESIGN.md`](../design/SILVERCORD_RENDERING_DESIGN.md).

- **Responsive Chrome and Switcher**:
  - Desktop (`>= 820px`): `#sc-bar` (`48px` sticky header) shows the brand link, KB badge (`#sc-kb-badge`, or generic link-only badge when `link_only` is true), `본문` | `의견` tablist (`#sc-tablist-top`, `role="tablist"`, `focusgroup="tablist nomemory"`), graph toggle (`#sc-graph-toggle-top`), conditional workspace link (`#sc-ws-link` pointing to `/silvercord/{token}/workspace`), and theme switch (`#sc-theme-btn`, `localStorage` key `claireTheme`).
  - Mobile (`< 820px`, `SQ3:B`): `#sc-bar` shrinks to a `44px` slim bar; `#sc-bottom-bar` renders a fixed/sticky bottom bar with `본문` | `의견` inside `#sc-tablist-bottom` (`role="tablist"`) and a separate `#sc-graph-toggle-bot` button outside `role="tablist"`.
  - Tab switching (`switchTab()`): inactive panels use `hidden="until-found"` with padding on `.sc-panel-inner` and a `beforematch` listener for browser Find-in-Page. Active tabs render a `border-block-end` indicator animated via CSS Anchor Positioning (`@supports (position-anchor: auto)`) with a `::after` fallback and keyboard arrow navigation (`ArrowLeft`/`ArrowRight`/`Home`/`End`). Switching from `본문` to `의견` saves `window.scrollY` and hides `#srail`; returning to `본문` restores `savedDocScrollY` and updates `#srail`.
- **Pull-Out Local Graph Panel and Shared `ClaireLocalGraph`**:
  - Closed by default on initial load (`aria-expanded="false"`, no `.sc-graph-open`). First open lazily fetches `GET /silvercord/{token}/graph` (`credentials: "same-origin"`) and caches it for the page session, showing loading and retryable error states.
  - Desktop (`>= 1100px`): opens a right-hand `360px` grid column (`#sc-desktop-aside`) beside the reading area. Hovering a Ring 1 node or row calls `ClaireLocalGraph.setEntityHoverHighlight()` and activates CSS Custom Highlight API marks (`claire-entity-hover`) in the document body (`applySilvercordEntityMarks()`).
  - Compact/Mobile (`< 1100px`): opens a native modal `<dialog id="sc-mobile-dialog" closedby="any">` bottom sheet via `showModal()` (`overscroll-behavior: contain` on `:modal` and `::backdrop`, plus outside-bounds pointer fallback) and hides `#srail` while open.
  - Sub-tabs `로컬 그래프` (`ClaireLocalGraph.renderSvg()`, Ring 1 + Ring 2 + shared documents or blocked-documents notice on `link_only`) and `엔티티 (N)` drill down in-panel (`SQ5:A`) to Entity Detail with `#gp-back-btn`, relations jump links, source documents (or blocked count on `link_only`), and conditional `/entity/{token}` link.
- **ActivityPub `의견` Visual Prototype**:
  - Public KB documents render `#op-public-content` with `--proto`/`--proto-bg` prototype badges, `--remote`/`--remote-bg` ActivityPub target metadata (`/ap/objects/{object_id}`), disabled composer/reaction buttons (`disabled`, `aria-disabled="true"`), sample thread preview, inline SVG line icons only (`ClaireIcons.svg()`), and zero emojis. Private `link_only` documents render `#op-private-content` (non-federated notice).
