# User Home Timeline Replies and Thread View Design (`USER_HOME_THREADS_DESIGN`)

- **Document Identifier**: `DESIGN-USER-HOME-THREADS-20261203`
- **Status**: Implemented (U1-U4) (replaces the retired `USER_HOME_REPLIES_AND_THREAD_DESIGN.md`). Amended by [`FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md`](FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md) (`FN5`, `FN7a`, `FN7c`, `FN7d`, 2026-12-08): the ActivityPub `replies` collection moves to Fedify `setOrderedCollectionDispatcher` (`?cursor=`), Phase 2 adds `InboxContext.forwardActivity` for ghost-reply prevention, and own notes gain outbound media attachments and `Question` polls.
- **Date**: 2026-12-03 · Base Commit `0f95a763`
- **Parent Design**: [`USER_HOME_ACTIVITYPUB_DESIGN.md`](USER_HOME_ACTIVITYPUB_DESIGN.md)
- **Related Documents**:
  - [`FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md`](FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md) (`FN5`, `FN7a`, `FN7c`, `FN7d`)
  - [`FEDERATION_REMOTE_READING_DESIGN.md`](FEDERATION_REMOTE_READING_DESIGN.md) (`RD11`: public-only storage boundary stays unchanged)
  - [`DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md`](DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md) (Section 5.11: opinions fetch, moderation, and daily refresh)
  - [`PERMALINK_UNIFICATION_DESIGN.md`](PERMALINK_UNIFICATION_DESIGN.md)
  - [`FEDERATION.md`](../implementation/FEDERATION.md) (Sections 4.7, 22.5, 25, and 28)

---

## 1. Purpose and Boundaries

### 1.1 Objectives

1. Show reply context on own reply notes in the User Home timeline (`/@{username}/`) instead of a raw `inReplyTo` address box.
2. Show reply counts and a two-reply preview directly under each post in the User Home timeline (**Q1: C**).
3. Open an interactive thread view when a reader selects a post, showing the ancestor chain above, the focused post in the middle, and the reply tree below (**Q2: right column** on wide containers `>= 820px`, replacing the timeline on narrow containers `< 820px`).
4. Extend Claire's existing public opinion collection (E7) from published documents to own notes, including public parent-chain (`ancestor`) collection and a live fetch status banner.

### 1.2 Architectural Invariants (Non-Negotiable)

These existing boundaries stay completely intact and MUST NOT be weakened by this design:

1. **Public-Only Storage (`RD11`)**: Claire stores and shows only public and quiet-public (`as:Public` in `to` or `cc`) posts. Followers-only posts and direct messages are never stored as content, and `TimelineObject` / `federation_timeline_items` stay unchanged.
2. **Automatic Non-Public Notice (`FEDERATION.md` Section 22.5)**: Non-public messages and replies from remote servers keep the existing counter and automatic notice behavior (`federation.auto_reply.text`).
3. **No Raw Remote HTML on Public Pages**: Remote post text in the timeline and thread renders strictly as plain text segments (`text_segments`) plus lead-mention chips (`split_lead_mentions`). Formatted remote HTML and attachments render only inside an opaque-origin sandboxed `<iframe>` on user request (`frame_url`).
4. **Clean-Room Rule**: Implementation relies only on W3C ActivityStreams 2.0 / ActivityPub, FEPs, Fedify (MIT), permissive-licensed reference implementations (MIT/BSD/ISC/Apache-2.0/CC0), official protocol documentation, and Claire's own data model. Copyleft source code (AGPL/GPL) must not be read or copied.

---

## 2. Locked Owner Decisions (from Visual Prototype)

| ID | Decision | Details |
| :--- | :--- | :--- |
| **UHT-1** | Timeline reply display = **C** (Owner Q1) | Own reply to another person shows `↩ {handle} 님에게 답글` and a 2-line excerpt of the parent. Own reply to an own post shows `↳ 이어진 글` without repeating the excerpt. An unavailable parent shows `원글을 볼 수 없습니다. 지워졌거나 공개 글이 아닙니다.`. Under the body, each post with visible replies shows the first 2 top-level replies (oldest first) and `답글 N개 모두 보기 →`. Footer stats put the reply count first. |
| **UHT-2** | Thread placement = **Right column** (Owner Q2) | At container width `>= 820px` (`@container home (min-width: 820px)`), the thread view replaces the right Knowledge Base column while the timeline stays visible on the left with `aria-current="true"` on the open post. Below `820px`, the thread view replaces the timeline. Both widths provide `← 타임라인` to close, `Esc` to close, and `?post={id}` URL history sync. |
| **UHT-3** | Public-only reply visibility | Every visible reply in the timeline and thread is public or quiet-public (`as:Public` in `to` or `cc`), matching `RD11`. No followers-only or direct-message content is stored or exposed. Hidden replies are visible only to the post owner and server admins (dimmed with a badge). |
| **UHT-4** | Common opinion fetch for notes and documents | Own notes share the existing E7 opinion fetch queue, 5-minute age / 15-minute interval schedule (rule B2), daily refresh, hourly purge, and owner/admin moderation (`POST /api/federation/opinions/hide`). While a fetch runs, the thread view shows a `role="status"` banner and polls every `retry` seconds without moving focus. |

---

## 3. Data Model and Internal Contract (`client.db` v14, Contract `1.28`)

### 3.1 `client.db` Schema Version `14`

Only one minimal, idempotent schema change is needed (`src/claire/store/client_db.py`):

- **`federation_opinions`**: expand the `kind` check constraint from `CHECK (kind IN ('reply', 'quote'))` to `CHECK (kind IN ('reply', 'quote', 'ancestor'))`.
  - Because SQLite cannot alter a `CHECK` constraint with `ALTER TABLE`, `_migrate_v14(conn)` checks `sqlite_master` DDL for `federation_opinions` and rebuilds the table in place only when `'ancestor'` is absent, preserving all existing rows and recreating `idx_federation_opinions_parent`.
- **`federation_timeline_items`**: unchanged. No `audience` or `addressed_json` column is added.

### 3.2 Ancestor Rows (`kind = 'ancestor'`)

- Ancestors of an own reply note are stored in `federation_opinions` with `kind = 'ancestor'` and `parent_iri = obj.get("in_reply_to") or ""`.
- Ancestors are **not** opinions:
  - `opinions_of`, `count_visible_opinions`, the document 의견 tab, and the ActivityPub `replies` collection (served via Fedify `setOrderedCollectionDispatcher` with `?cursor=` under `FN5`) exclude `kind = 'ancestor'`.
  - Ancestors do not count toward `MAX_OPINIONS` (`1000`).
  - `ancestors_of(conn, object_iri)` returns the `kind = 'ancestor'` rows for an object.
  - Deleting an own object (`delete_for_object`) removes its opinions and ancestors together.

### 3.3 Internal Federation Contract `1.28`

`CONTRACT_VERSION` increments from `"1.27"` to `"1.28"` in `src/claire/api/federation_routes.py`, `sidecar/fedify/src/internal_api.ts`, and `tests/fixtures/federation_contract/`.

`TimelineObject` does **not** change. Only the opinion-fetch pair changes:

1. **`GET /internal/federation/v1/opinion-tasks` (`OpinionTaskItem` / `OpinionTask`)**:
   - Adds `ancestor_start: string | null`.
   - For an own note (`own: true`) that has `in_reply_to_iri`, Claire sets `ancestor_start = note.in_reply_to_iri`; for all other objects, `ancestor_start` is `null`.
2. **`POST /internal/federation/v1/opinion-objects` (`OpinionObjectsRequest`)**:
   - Each item in `objects` is an `OpinionObject` (all fields of `TimelineObject` plus `role: "opinion" | "ancestor"`).
   - Sidecar (`sidecar/fedify/src/context.ts` `walkAncestors` and `sidecar/fedify/src/opinions.ts`):
     - Walks opinion replies/quotes as before and emits each with `role: "opinion"`.
     - When `task.own && task.ancestor_start !== null`, walks the `inReplyTo` parent chain starting from `task.ancestor_start` up to `Math.min(16, task.max_depth)` levels, fetching **public** posts only (`isPublic(post)`), signed with the server actor, enforcing origin-match, blocked-domain, loop-prevention, request-count, and deadline limits, and emits non-duplicate ancestors with `role: "ancestor"`.

### 3.4 Unified Own-Post Lookup (`own_post`)

In `src/claire/federation/opinions.py`, add `own_post(conn, client, public_id: int) -> tuple[str, int, float] | None`:

- Returns `("document", obj.account_id, obj.published_at)` or `("rendition", doc_obj.account_id, rendition.created_at)` via `federation_store.owning_object(conn, public_id)`.
- Otherwise checks `notes_store.get_note(client, public_id)`: if present and `deleted_at is None`, returns `("note", note.account_id, note.published_at)`.
- Otherwise returns `None`.

Callers updated to use `own_post`:
- `purge_gone_objects`: keeps opinions and ancestors of active own notes; purges deleted notes.
- `active_objects`: includes active own notes in the 7-day daily refresh set.
- `DELETE /api/federation/notes/{id}` (`src/claire/api/accounts_routes/federation_notes.py`): calls `opinions_store.delete_for_object(client, object_iri)` in the same `client.db` transaction as `notes_store.delete_note`.
- `POST /api/federation/opinions/hide` (`src/claire/api/accounts_routes/opinion_moderation.py`): accepts own notes so the note author and server admins can hide or restore replies of a note.
- `opinion_internal_routes`: `_start` and `_approved` recognize own notes alongside documents.

---

## 4. Public HTTP APIs

### 4.1 `GET /@{username}/home-timeline` (Extended)

Stays public (`Cache-Control: no-store`, identical reply data for every viewer). Each item in `items` adds:

- `replies: int` — count of visible replies (`kind == 'reply'`, not hidden, including local replies of active server actors, excluding quotes and ancestors).
- `reply_preview: list[dict]` — first 2 visible top-level replies (`parent == object_url`), oldest first, in the remote/local entry shape of Section 4.2 (`iri`, `parent`, `local`, `origin_kind`, `author`, `url`, `summary`, `sensitive`, `language`, `published`, `text`, `lead_mentions`, `attachments`, `frame_url`).
- `reply_to: dict | null` — present only on an own `Note` with `in_reply_to_iri`:
  - Own non-deleted post of the same account: `{"iri": iri, "own": true, "state": "available"}`.
  - Other available public post (from stored `kind = 'ancestor'` rows, or fallback to a stored public timeline item of the account with the same `object_iri`): `{"iri": iri, "own": false, "author": {"iri", "name", "handle"}, "text": "<first 200 chars of plain segments>", "state": "available"}`.
  - Otherwise: `{"iri": iri, "own": false, "state": "unavailable"}`.

### 4.2 `GET /@{username}/posts/{post_id}/thread` (New)

Public namespaced route (`("GET", "/posts/{post_id}/thread"): _namespaced("public", "none")` and `HEAD` in `src/claire/api/security.py`; excluded from v1 OpenAPI reference via `_ACCOUNT_HTML_PATHS` in `src/claire/api/v1/reference.py`).

Headers: `Cache-Control: private, no-store`, `Vary: Cookie`, `X-Robots-Tag: noindex, nofollow`, `Referrer-Policy: strict-origin-when-cross-origin`.

| Condition | Response |
| :--- | :--- |
| Account is not an active actor, or `post_id` is not an own non-deleted `Note` or published `Article` of the account | `404` |
| Post is an `Article` whose personal KB has `is_public == 0` or whose document is hidden/withdrawn-inaccessible | `404` (same visibility rule as `GET /home-timeline`) |
| Valid post | `200` JSON payload below |

Response JSON:
- `post`: same item object shape as `GET /@{username}/home-timeline` (for the requested post).
- `ancestors`: list ordered oldest-first (up to 16 levels):
  - Own non-deleted note of the account, or public remote post from `ancestors_of` (fallback: account's stored public timeline item): entry object with `state: "available"`, `iri`, `local`, `origin_kind`, `author`, `url`, `summary`, `sensitive`, `language`, `published`, `text`, `lead_mentions`, `attachments`, `frame_url`.
  - Missing/deleted/non-public parent: `{"iri": iri, "state": "unavailable"}` (chain stops at the unavailable parent).
- `replies`: flat list in **depth-first tree order** (each reply immediately after its parent; siblings oldest first), each entry having:
  - `iri`, `parent`, `depth` (0-based tree depth; UI caps visual indent at 3), `kind` (`"reply"`), `local` (bool), `origin_kind` (`"local"` | `"claire"` | `"remote"`), `own_continuation` (bool: true when `parent == post.object_url` and author is the post owner), `hideable` (bool), `hidden` (bool), `author` (`iri`, `name`, `handle`), `url`, `summary`, `sensitive`, `language`, `published`, `text` (plain segments), `lead_mentions`, `attachments` (count), `frame_url` (string or null).
  - Hidden entries (`hidden: true`) are included **only** when the caller is `moderation`-authorized (post owner or server admin).
  - `origin_kind`: `"local"` when `local` is true; `"claire"` when the author's host is in `federation_known_servers` (formerly `kf_known_servers`) with `software_name = 'claire-bible'`; else `"remote"`.
- `counts`: `{"replies", "quotes", "likes", "shares"}` (excluding hidden entries).
- `refresh`: same object as the opinions route (`{"id", "status", "retry", "result_count"}` or `null`). Calling this route calls `opinions_store.request_fetch(client, object_iri, own=True, object_published=published, now=now)` with rule B2 (5-min age / 15-min interval). When `status == "running"`, `retry` is `3`.
- `moderation`: `{"url": "/api/federation/opinions/hide"}` for owner or admin, else `null`.
- `actions`: same structure as `permalink_opinions_route` for a signed-in active actor (`item_url`, `notes_url`, `post`, `author_handle`, `liked`, `states`), else `null`.

### 4.3 `GET /@{username}/posts/{post_id}/thread/{key}` (New Sandboxed Frame Fallback)

Public namespaced route (`_namespaced("public", "none")` for `GET` and `HEAD`; excluded from v1 OpenAPI reference).

- Used as `frame_url` when no dedicated `usercontent` host role is configured (`frame_base = f"{ns.prefix}/posts/{post_id}/thread"`); when a `usercontent` origin is configured, `_opinion_frame_url_fn(object_iri)` is used as in the document 의견 tab.
- Validates the same post visibility rules as Section 4.2, looks up the stored opinion or ancestor matching `opinion_key(iri) == key` (refusing hidden rows with `404`), and returns the exact same opaque-origin sandboxed HTML document (`usercontent`) as `permalink_opinion_frame_route`.

---

## 5. Frontend Design (`RT-U5`, Modern Web Guidance)

### 5.1 DOM Mount and Responsive Container Switch

- Add `<div class="home-b-thread" id="home-ap-thread" hidden></div>` inside `.home-b-grid` in both `src/bible/templates/index.html` and `src/claire/api/templates/private_profile.html`.
- Toggle `data-thread-open="1"` on `.home-b-scope` when a thread is open:
  - **Narrow (`< 820px`)**: hide `.uh-mobile-tabs-wrap`, `.home-b-timeline`, and `.home-b-kb`; show `.home-b-thread`.
  - **Wide (`@container home (min-width: 820px)` with `@media (min-width: 820px)` fallback)**: keep `.home-b-timeline` on the left, hide `.home-b-kb`, and show `.home-b-thread` in the right column.

### 5.2 Timeline Card Updates (`src/bible/static/js/user_home_ap.js`, `ap_interactions.js`, `user_home.css`)

- Remove the old `uh-quote-box` reply address block (`home.timeline.reply_label`).
- Render `.uh-rp-context` above the post body when `item.reply_to` is present:
  - `own === true`: `↳ 이어진 글` (`.uh-self-mark`).
  - `state === "available"`: `↩ {handle} 님에게 답글` (clickable to open thread) + 2-line `.uh-rp-parent` excerpt (`-webkit-line-clamp: 2`).
  - `state === "unavailable"`: `↩ 답글` + `.uh-rp-parent.is-gone` (`원글을 볼 수 없습니다. 지워졌거나 공개 글이 아닙니다.`).
- Render `.uh-rp-preview` below the body when `item.reply_preview.length > 0`: up to 2 mini-reply rows (avatar initial, display name, handle, time, 2-line plain text excerpt) + `<button type="button" class="uh-rp-more">` (`답글 N개 모두 보기 →`).
- In post footer stats/bar: show reply count (`item.replies`) first on the reply control / stats bar (`ClaireApInteractions.barHtml` accepts optional `replies` count on the reply button; fallback stats bar also puts `↩ 답글 N` first).
- Make each `.uh-post` clickable (`is-clickable`, `tabindex="0"`, `aria-current="true"` and `.is-current` when open):
  - Click or `Enter` opens the thread, ignoring clicks inside `a`, `button`, `summary`, `details`, `input`, `textarea`, or non-empty text selection (`window.getSelection().toString().trim()`).

### 5.3 Thread Panel Behavior and Accessibility

- **Focus and Keyboard**:
  - Opening moves focus to `<h2 id="uh-thread-title" tabindex="-1">글타래</h2>`.
  - `← 타임라인` button, `Esc` key, and browser Back close the thread and restore focus to the originating `.uh-post[data-uh-post-id="..."]`.
  - All interactive controls use native `<button>` or `<a href>` with `:focus-visible` outlines and minimum 24x24 CSS px target sizing.
- **URL Sync**:
  - Opening pushes `?post={id}` via `history.pushState`; `popstate` opens or closes the thread to match the URL; page load with `?post={id}` opens that post's thread directly (removing an invalid `?post=` with `history.replaceState` on 404).
- **Fetch Polling (`role="status"`)**:
  - When `refresh && refresh.status === "running"`, show `.uh-th-note` (`role="status"`) with `.uh-th-spin` (`animation: none` under `@media (prefers-reduced-motion: reduce)`) and `home.thread.fetching`.
  - Poll `GET /@{username}/posts/{post_id}/thread` after `refresh.retry * 1000` ms; update replies, counts, and status banner in place **without moving focus**. Clear timer on close or post switch.
- **Content Safety and Moderation**:
  - Render remote `text` segments with escaped text nodes and validated `http`/`https` links only (`target="_blank" rel="nofollow noopener noreferrer"`), plus lead-mention chips when `lead_mentions` is non-empty.
  - `"본문 보기"` button toggles an inline `<iframe class="uh-th-frame" sandbox="" title="..." src="...">` (scrollable, descriptive `title` naming the author).
  - For `moderation` callers, `"숨기기"` / `"다시 보이기"` sends `POST /api/federation/opinions/hide` with `{"object": post.object_url, "opinion": reply.iri, "hidden": !reply.hidden}` and re-renders the thread in place.

### 5.4 New i18n Keys (`src/claire/i18n/locales/ko.json`, `en.json`)

| Key | ko | en |
| :--- | :--- | :--- |
| `home.timeline.reply_to` | `{handle} 님에게 답글` | `Reply to {handle}` |
| `home.timeline.reply_plain` | `답글` | `Reply` |
| `home.timeline.continues` | `이어진 글` | `Continued` |
| `home.timeline.parent_unavailable` | `원글을 볼 수 없습니다. 지워졌거나 공개 글이 아닙니다.` | `The original post is not available. It was deleted or is not public.` |
| `home.timeline.replies` | `답글 {count}` | `{count} replies` |
| `home.timeline.replies_all` | `답글 {count}개 모두 보기 →` | `See all {count} replies →` |
| `home.thread.title` | `글타래` | `Thread` |
| `home.thread.back` | `타임라인` | `Timeline` |
| `home.thread.open_permalink` | `고유 주소 열기` | `Open the permalink` |
| `home.thread.published` | `발행` | `Published` |
| `home.thread.posted` | `게시` | `Posted` |
| `home.thread.replies` | `답글 {count}` | `{count} replies` |
| `home.thread.empty` | `아직 답글이 없습니다.` | `No replies yet.` |
| `home.thread.fetching` | `다른 서버에서 답글을 더 찾고 있습니다. 찾은 답글은 이 자리에 더해집니다.` | `Looking for more replies on other servers. New replies appear here.` |
| `home.thread.public_only` | `공개 답글만 보입니다` | `Only public replies show` |
| `home.thread.hidden_dim` | `숨긴 답글은 흐리게 보입니다` | `Hidden replies are dimmed` |
| `home.thread.hidden_badge` | `숨김 · 계정 주인에게만 보임` | `Hidden · only you see it` |
| `home.thread.hide` | `숨기기` | `Hide` |
| `home.thread.unhide` | `다시 보이기` | `Show again` |
| `home.thread.origin_remote` | `다른 서버` | `Other server` |
| `home.thread.origin_claire` | `클레어바이블 서버` | `Claire Bible server` |
| `home.thread.show_body` | `본문 보기` | `Show the text` |
| `home.thread.hide_body` | `본문 닫기` | `Hide the text` |
| `home.thread.frame_title` | `{author} 님의 게시물 본문` | `Post content by {author}` |

Remove `home.timeline.reply_label` once no caller uses it.

---

## 6. Work Units and Verification Plan

| Unit | Scope | Verification |
| :--- | :--- | :--- |
| **U1** | `client.db` v14 (`kind = 'ancestor'`), Contract `1.28` (`OpinionTask.ancestor_start`, `OpinionObject.role`), `own_post`, note opinions/purge/refresh/delete/hide, sidecar `walkAncestors` | `deno task check && deno task test`; pytest for v14 migration, `own_post`, note purge/delete/refresh/hide, ancestors excluded from counts/의견 tab, and Contract `1.28` fixtures |
| **U2** | `GET /@{username}/posts/{post_id}/thread`, frame route, `GET /@{username}/home-timeline` (`replies`, `reply_preview`, `reply_to`), `security.py` ACLs, `v1/reference.py` | pytest for 404 rules, DFS tree order, unavailable ancestors, `refresh` running state, moderation hide visibility, frame sandbox headers, and security/OpenAPI contract tests |
| **U3** | `user_home_ap.js`, `ap_interactions.js`, `user_home.css`, `index.html`, `private_profile.html`, `ko.json`/`en.json`, `e2e/seed_db.py`, `e2e/user_home_threads.spec.js` | Playwright E2E (`e2e/user_home_threads.spec.js` and `e2e/user_home_interactions.spec.js`): wide right-column + `aria-current`, narrow timeline swap, `Esc`/Back/reload with `?post=`, parent line & `모두 보기`, running fetch polling without focus steal, owner hide/unhide, zero console errors |
| **U4** | Update `docs/implementation/FEDERATION.md` (Sections 4.7, 28, contract `1.28`), `docs/design/USER_HOME_ACTIVITYPUB_DESIGN.md` (Section 5.6), `docs/implementation/WEBUI.md`, and mark this design implemented | Clean-room `git grep` audit and doc review |
