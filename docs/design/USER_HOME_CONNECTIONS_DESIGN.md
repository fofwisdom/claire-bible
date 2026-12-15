# User Home Counter Buttons: Followers, Following, and Posts (`USER_HOME_CONNECTIONS_DESIGN`)

- **Document Identifier**: `DESIGN-USER-HOME-CONNECTIONS-20261214`
- **Status**: Implemented (owner decisions `UC-D1`–`UC-D5` locked 2026-12-15: Option C + 12-month bars, V2 `hide_collections`, path URLs `/@{username}/followers` & `/@{username}/following`, accepted-only Following + `following_state` on Followers).
- **Date**: 2026-12-14 · Updated 2026-12-15
- **Owner request (2026-12-14)**: On the User Home, the texts "팔로워 N", "팔로잉 N", and "게시물 N" become buttons. Each button shows its information. The owner asked for visual prototypes for three placements: the timeline space, the card that holds the texts, or a new placement.
- **Visual prototype**: [`prototypes/user_home_connections_prototype.html`](prototypes/user_home_connections_prototype.html) (historical exploration of options A, B, C; owner and visitor; V1 and V2; wide and narrow; light and dark).
- **Parent designs**: [`USER_HOME_ACTIVITYPUB_DESIGN.md`](USER_HOME_ACTIVITYPUB_DESIGN.md), [`USER_HOME_THREADS_DESIGN.md`](USER_HOME_THREADS_DESIGN.md) (`UHT-2` right column rule).
- **Related**: [`FEDERATION_REMOTE_READING_DESIGN.md`](FEDERATION_REMOTE_READING_DESIGN.md) (`RD9` amended for V2 `hide_collections`), [`FEDERATION.md`](../implementation/FEDERATION.md) Sections 17, 28.7, and 30, [`WEBUI.md`](../implementation/WEBUI.md) Section 4.3.

---

## 1. Purpose

1. Make the three counters of the profile card into buttons (`게시물`, `팔로잉`, `팔로워`).
2. Each button opens a panel showing the posts summary (including 12-month publishing bars and timeline filter cells) or the followers/following list.
3. Keep the timeline, the thread view, and the knowledge base column usable via the `UHT-2` right-column rule.
4. Support V2 public collection visibility with an account-level `hide_collections` toggle (`claire.db` v91, default `False`) across User Home, ActivityPub collections, and the Mastodon-compatible API.

## 2. Locked Owner Decisions (`UC-D1`–`UC-D5`, 2026-12-15)

| ID | Question | Locked Decision | Implementation Notes |
| :--- | :--- | :--- | :--- |
| **UC-D1** | Placement | **Option C (right column panel, `UHT-2` rule)** | `#home-ap-connections` sits in `.home-b-grid` alongside `#home-ap-thread` (`data-connections-open="1"`): at `>= 820px` it replaces the right Knowledge Base column while keeping `#home-ap-timeline` visible on the left; below `820px` it replaces the timeline and mobile tabs. Opening connections closes an open thread, and opening a thread closes connections. |
| **UC-D2** | Lists for a visitor | **V2 (public by default, per-account `hide_collections` toggle)** | Amends `RD9`. `accounts.hide_collections` (`claire.db` v91, default `0`) is configurable via native switch on `/account/federation` (`PATCH /api/account/profile`). When `hide_collections` is `false`, visitors see clickable `팔로잉`/`팔로워` buttons, `GET /@{u}/home-followers` & `/home-following`, ActivityPub `followers`/`following` collection items, and Mastodon `account_connections`. When `true`, visitor counters become static text with a lock icon, visitor list routes return `403 collections_hidden`, AP `followers`/`following` return `totalItems` only (while signed `?base-url=` `FN6` and outbound delivery keep working), and Mastodon `account_connections` returns empty for non-owners. |
| **UC-D3** | URL of a list | **Path URLs (`/@{username}/followers`, `/@{username}/following`)** | Mounted in `server.py`, `security.py` (`_namespaced("public", "none")`), and `v1/reference.py` (`_ACCOUNT_HTML_PATHS`), serving the same workspace/standalone HTML branch as `/@{username}/` so reloads and direct visits work. `user_home_ap.js` keeps `?post={id}` and `/followers|following` synchronized atomically via `syncUserHomeUrl()`. |
| **UC-D4** | Monthly bars in posts summary | **Include 12-month bars** | `build_user_home_profile` reconciles `outbox_count` with `_count_visible_articles` and adds `notes_count`, `articles_count`, `last_post_at`, `monthly_posts` (12 zero-filled UTC `YYYY-MM` buckets), and `hide_collections`. Rendered as an accessible `<figure>` + `<ol role="list">` bar chart with `.sr-only` per-month values. |
| **UC-D5** | Pending follows | **Following shows `accepted` only + Followers exposes `following_state`** | `GET /api/federation/following?state=accepted` aligns the list and `total` with `following_count`. `GET /api/federation/followers` returns `following_state` (`accepted \| pending \| rejected \| null`) alongside `mutual`, and `add_following` deduplicates existing `pending`/`accepted` follows. Clicking `맞팔로우하기` transitions the row to `팔로우 요청됨` without prematurely incrementing `following_count`. |

## 3. Implemented Architecture

### 3.1 Backend & Protocol (`claire.db` v91, Contract `1.40`)

- **Profile & Posts Summary (`src/claire/accounts/user_home.py`)**: `build_user_home_profile` returns `notes_count`, `articles_count`, `outbox_count` (`articles_count + notes_count`), `last_post_at`, `monthly_posts` (12 UTC months), and `hide_collections` for both `GET /@{username}/home-profile` and `private_profile.html` `#uh-bootstrap`.
- **Batched Actor Enrichment (`src/claire/store/federation_client.py`)**: `stored_actor_profiles` resolves actor metadata in batched queries (`federation_timeline_items`, `federation_following`, `federation_known_servers` with `own_host -> "claire-bible"`, and local `accounts` lookup) without N+1 queries.
- **Owner Routes (`src/claire/api/accounts_routes/federation.py`)**:
  - `GET /api/federation/followers`: `limit + 1` lookahead pagination, enriched with `name`, `handle`, `type`, `host`, `software`, `mutual`, `following_state`.
  - `GET /api/federation/following`: optional `state` filter (`accepted`), hardened `max_id` validation, `limit + 1` lookahead, enriched with `name`, `handle`, `host`, `software`, `mutual`.
  - `POST /api/federation/following`: deduplicates existing `pending`/`accepted` targets (`200 {created: false}`).
- **Visitor Routes (`src/claire/api/server.py`, `security.py`, `v1/reference.py`)**:
  - HTML pages: `GET`/`HEAD /@{username}/followers` and `/@{username}/following`.
  - JSON feeds: `GET`/`HEAD /@{username}/home-followers` and `/@{username}/home-following` (`limit` 1–80 default 40, `max_id`, `403 collections_hidden` when `hide_collections` is `True`, strict field stripping omitting `created_at`, `request`, `mutual`, `following_state`, and validated `url`).
- **ActivityPub Sidecar & Mastodon API**: Contract `1.40` adds `hide_collections` on `ActorRecord` and paginates `GET /internal/federation/v1/actors/{public_id}/following`. `sidecar/fedify/src/collections.ts` paginates public `followers` and `following` collections when `hide_collections` is `false`, while preserving `FN6` signed `?base-url=` and outbound delivery when `true`. `src/claire/api/mastodon_api/` exposes `hide_collections` on account entities and respects it in `account_connections`.

### 3.2 Frontend, Console UI, i18n, and Accessibility

- **DOM & CSS (`src/bible/templates/index.html`, `src/claire/api/templates/private_profile.html`, `src/bible/static/css/user_home.css`)**:
  - `#home-ap-connections` mounts in `.home-b-grid` with its own container context (`container-name: connections`) so `.cx-row` switches cleanly between 2-row compact cards (`< 480px`, including the `minmax(280px, 0.95fr)` right column) and 3-column rows (`>= 480px`).
  - CSS container queries swap the close button label (`← 지식 베이스` wide vs `← 타임라인` narrow) without resize listeners.
- **Controller (`src/bible/static/js/user_home_ap.js`, `src/bible/static/js/app.js`)**:
  - Profile counters use locale-native `{count}` placeholder injection (`\u0000` marker) and update in place on mutations without clobbering open inline panels.
  - WAI-ARIA `role="tablist"` (`focusgroup="tablist nomemory"`, manual activation, roving `tabindex` fallback) + `role="tabpanel"`; omitted when a visitor views an account with `hide_collections: true`.
  - Owner row actions: `"프로필"` links to `/syndication?stage=collect&lookup=...` with disambiguated `aria-label`; `"맞팔로우하기"` handles async `pending` state (`팔로우 요청됨`); `"팔로워 제거"` / `"언팔로우"` use inline `[확인]` (auto-focused) + `[취소]` without timeouts, moving focus to the next row or heading after removal.
  - Client-side search input stays outside the re-rendered `<ul class="cx-list">` to preserve IME composition, shows partial-search hints when `next_max_id` remains, and handles `j`/`k` and `Esc` cleanly.
  - `app.js` `shouldDefaultToReader` and `enterHome` handle `/@{username}/followers` and `/@{username}/following` directly.
- **Console UI (`src/claire/api/accounts_routes/console_federation_panels.py`, `src/bible/static/js/console_account.js`)**:
  - Native `input[type="checkbox"][switch]` (`#pref-federation-hide-collections`) inside `#settings-federation-status` on `/account/federation`, calling `PATCH /api/account/profile` with `{"hide_collections": boolean}`.
- **i18n (`src/claire/i18n/locales/en.json`, `ko.json`)**:
  - All User Home keys live under `home.connections.*` (`PRIVATE_PROFILE_KEY_PREFIXES` compatible) and Console keys under `console.federation.hide_collections.*` and `console.js.account.hide_collections_saved`.

## 4. Verification

- Backend unit tests: `tests/test_user_home_connections.py`, `tests/test_console_ui_contract.py`, `tests/test_federation_routes.py`, `tests/test_federation_console.py`, `tests/test_e2e_federation_following.py`.
- Sidecar checks: `cd sidecar/fedify && deno task check && deno task test`.
- End-to-end tests: `e2e/user_home_connections.spec.js`, `e2e/user_home_threads.spec.js`, `e2e/user_home_interactions.spec.js`, `e2e/console_ui_consistency.spec.js`.
