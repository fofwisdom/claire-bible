# User Home Counter Buttons: Followers, Following, and Posts (`USER_HOME_CONNECTIONS_DESIGN`)

- **Document Identifier**: `DESIGN-USER-HOME-CONNECTIONS-20261214`
- **Status**: Proposal. Not implemented. The implementation waits for the owner decisions `UC-D1` to `UC-D5` (Section 3). No item of this document is an owner decision yet.
- **Date**: 2026-12-14 · Base Commit `e969cbbb`
- **Owner request (2026-12-14)**: On the User Home, the texts "팔로워 N", "팔로잉 N", and "게시물 N" become buttons. Each button shows its information. The owner asked for visual prototypes for three placements: the timeline space, the card that holds the texts, or a new placement.
- **Visual prototype**: [`prototypes/user_home_connections_prototype.html`](prototypes/user_home_connections_prototype.html) (mock data; options A, B, C; owner and visitor; V1 and V2; wide and narrow; light and dark).
- **Parent designs**: [`USER_HOME_ACTIVITYPUB_DESIGN.md`](USER_HOME_ACTIVITYPUB_DESIGN.md), [`USER_HOME_THREADS_DESIGN.md`](USER_HOME_THREADS_DESIGN.md) (`UHT-2` right column rule).
- **Related**: [`FEDERATION_REMOTE_READING_DESIGN.md`](FEDERATION_REMOTE_READING_DESIGN.md) (`RD9`, Section 5.1 rule 7), [`FEDERATION.md`](../implementation/FEDERATION.md) Section 30 (Fediverse lookup).

---

## 1. Purpose

1. Make the three counters of the profile card into buttons.
2. A button shows the list or the summary that its number counts.
3. Keep the timeline, the thread view, and the knowledge base column usable.
4. Keep the visibility rules of the lists (`RD9`) unless the owner changes them (`UC-D2`).

## 2. Facts at the Base Commit

| Item | Fact | Source |
| :--- | :--- | :--- |
| Counters | `renderProfileCard()` writes three `<span>` elements in `.uh-stats-inline`: followers, following, posts, then the join date. They are not controls. | `src/bible/static/js/user_home_ap.js` (`renderProfileCard`) |
| Numbers | `followers_count` = `count_followers`. `following_count` = `count_accepted_following` (accepted follows only). `outbox_count` = public documents (`count_objects(public_themes_only=True)`) + own notes (`count_notes`). | `src/claire/accounts/user_home.py` (`build_user_home_profile`) |
| Catalog keys | `home.profile.followers`, `home.profile.following`, `home.profile.posts` (en and ko). | `src/claire/i18n/locales/*.json` |
| Page modes | `workspace` (`index.html`, the owner in the workspace) and `standalone` (`private_profile.html`, server-rendered with the `uh-bootstrap` JSON). The owner state is `state.mode === "workspace" && currentAuthScope() === "owner"`. | `user_home_ap.js`, `src/claire/api/server.py` |
| Timeline filters | The timeline head has the filters all, note, and article (`data-uh-kind`). | `user_home_ap.js` |
| Thread view | `UHT-2`: at container width `>= 820px` the thread view replaces the knowledge base column; below `820px` it replaces the timeline. `?post={id}` keeps the URL in sync. | `USER_HOME_THREADS_DESIGN.md` |
| Owner followers API | `GET /api/federation/followers` (owner): `{"total", "items": [{"id", "actor_iri", "created_at"}], "next_max_id"}`. No name, no handle. `DELETE /api/federation/followers` with `{"actor_iri"}` removes one follower and queues `Reject(Follow)`; the answer has `followers.total`. | `src/claire/api/accounts_routes/federation.py` |
| Owner following API | `GET /api/federation/following` (owner): all states (`pending`, `accepted`, `rejected`, …); `total` is `count_following` (all states), not the accepted number of the counter. `DELETE /api/federation/following/{id}` queues `Undo(Follow)`. `POST /api/federation/following` with `{"target"}` starts a follow. | same file |
| Stored profile of an actor | `_stored_profile` in the Mastodon-compatible API reads the newest `author_json` or `announced_by_json` of `federation_timeline_items`, else the name of a follow. It is a closure inside `src/claire/api/mastodon_api/routes.py`. | `routes.py` |
| Server software | `federation_known_servers.software_name` by domain. | `src/claire/store/federation.py` (`follower_servers`) |
| Visibility to others | `RD9` (locked 2026-11-13): the `following` collection gives `totalItems` only. The `followers` collection gives `totalItems` only to a general GET (`FN6` adds origin-filtered items for signed `?base-url=` requests). `account_connections` of the Mastodon-compatible API gives the lists to the caller for its own account only. | `sidecar/fedify/src/collections.ts`, `routes.py` (`account_connections`) |
| Profile of another actor | The Fediverse lookup (`POST /api/federation/lookup`, owner session, rate limit) reads one actor now. Nothing is stored. | `FEDERATION.md` Section 30 |

## 3. Open Owner Decisions

The agent recommendation is marked "Agent proposal". It is not a decision.

| ID | Question | Options | Agent proposal |
| :--- | :--- | :--- | :--- |
| **UC-D1** | Placement | **A** timeline slot: the list replaces the timeline card; "게시물" is the timeline itself. **B** in the profile card: a panel opens below the counter row. **C** right column: the panel uses the slot of the thread view (`UHT-2` rule). | A. Fediverse profiles (Mastodon and others) change the main column to the list when the user selects a counter, and the posts counter selects the posts. The three buttons then have one meaning. |
| **UC-D2** | Lists for a visitor | **V1** keep `RD9`: for a visitor, followers and following stay text (with a lock mark); only "게시물" is a button. **V2** show the lists to visitors: this changes `RD9`, and then also the ActivityPub collections and `account_connections`. | V1 for this work. V2 is a separate decision with its own design (Mastodon has a per-account setting `hide_collections`). |
| **UC-D3** | URL of a list (option A) | Path `/@{username}/followers` and `/@{username}/following` (fediverse form; needs new namespaced page routes, `ROUTE_POLICY` entries, and `v1/reference.py`), or query `?view=followers` (same form as `?post={id}`; no new route). | Query, because `?post=` is the existing form of the User Home. The prototype shows the path form; the visible behaviour is the same. |
| **UC-D4** | Monthly bars in the posts summary (options B and C) | Keep (needs a new monthly count from the server) or remove. | Remove for the first version. |
| **UC-D5** | Follows that wait for an answer | The following list shows accepted follows only (same as the counter), or also pending follows with a state chip. | Accepted only. A pending remote follow is a declared bug, not a normal state. |

## 4. Behaviour for All Options

### 4.1 Counter Buttons

1. Order: posts, following, followers (fediverse order). The join date stays at the end of the row.
2. Each counter is a `<button type="button">` with the number in `<strong>` and the label after it. One new catalog key per label is not necessary: the existing keys keep the number in the text. If the design needs the number and the label as two elements, add new keys `home.profile.posts_label`, `home.profile.following_label`, `home.profile.followers_label` (en and ko) and do not split a translated string in code.
3. Selected state: `aria-current="true"` (option A) or `aria-expanded="true"` with `aria-controls` (options B and C). The selected button has the accent colour (`--active` background, accent border).
4. A counter that the viewer cannot open (V1, visitor) is a `<span>`, not a disabled button. It has a lock mark and a `title` that says that the account does not show the list.

### 4.2 List Rows (Followers and Following)

1. Row content: initial avatar, name, chips, handle, server software, date. Chips: "맞팔로우" when the follow goes in both directions; "그룹" when the actor type is `Group`.
2. Date: followers show the date of the follow (`created_at`); following shows the date of the follow request. Only the owner sees dates.
3. Owner actions:
   - Follower: "맞팔로우" when the owner does not follow the actor (`POST /api/federation/following` with the actor IRI), "프로필", "팔로워 삭제" (`DELETE /api/federation/followers`).
   - Following: "프로필", "언팔로우" (`DELETE /api/federation/following/{id}`).
   - "팔로워 삭제" and "언팔로우" send an activity to another server. Agent proposal: a two-step inline confirm on the same button (first select changes the text to the confirm text; a second select within a short time does the action). No dialog.
4. After a removal, the row goes away and the counter takes the new total from the answer (`followers.total`) or decreases by one (following).
5. "프로필": opens the Fediverse lookup of that actor (Section 30 of `FEDERATION.md`) for the owner. For a visitor (only with V2) it is a plain link to the actor `url`.
6. Pages: 40 rows per page, "더 보기" loads the next page with `max_id`. Keys `j` and `k` move the current row, as in the timeline (`aria-current="true"` on the row).
7. A search field filters the loaded rows by name, handle, and host (client side). It does not query the server.
8. Empty list: one line of text (new keys `home.connections.followers_empty`, `home.connections.following_empty`).
9. Owner footer: one line that tells who can see the list (V1: "only you"; V2: "visitors too").

### 4.3 Posts Summary (Options B and C Only)

Three cells: all, notes, documents, with their numbers. A cell selects the timeline filter (`all`, `note`, `article`) and scrolls to the timeline. The line below the cells gives the time of the last post. Monthly bars depend on `UC-D4`.

The split of `outbox_count` into notes and documents needs two numbers in the profile data: add `notes_count` and `articles_count` next to `outbox_count` in `build_user_home_profile` (the two values are already computed there).

### 4.4 Close and Focus

- `Esc` closes the list or the panel. A close control is always visible ("← 타임라인", "✕", or "← 지식 베이스").
- When a list opens, focus goes to its heading (`tabindex="-1"`). When it closes, focus goes back to the counter button.
- Opening a list closes an open thread view, and opening a thread view closes the list (options A and C use the same slots).

## 5. Behaviour per Option

### 5.1 Option A: Timeline Slot

- The list replaces the content of `#home-ap-timeline`. The knowledge base column stays.
- "게시물" is selected while the timeline shows. Selecting it again does nothing.
- The head of the list card: "← 타임라인", the title with the number, the search field.
- URL: see `UC-D3`. Browser back closes the list.
- Narrow container: the same; the mobile tab "타임라인" shows the list while it is open.

### 5.2 Option B: Inside the Profile Card

- A panel opens below the counter row inside `.uh-profile-card`. The same button closes it.
- The list area has a maximum height of 18rem and scrolls inside (`overscroll-behavior: contain`).
- "게시물" shows the posts summary (Section 4.3).

### 5.3 Option C: Right Column

- Container width `>= 820px`: the panel replaces the knowledge base column; the timeline stays on the left. Below `820px`: the panel replaces the timeline. This is the `UHT-2` rule.
- The panel head has the close control and three tabs (posts, following, followers). With V1, a visitor sees the posts tab only.

## 6. Data and API Changes

1. **Follower rows need names and handles.** Move `_stored_profile` from `mastodon_api/routes.py` to a store function (for example `federation_client.stored_actor_profile(client, account_id, actor_iri)`), and use it from `account_connections` and from `GET /api/federation/followers`. Do not write a second lookup path.
2. Add to each item of `GET /api/federation/followers`: `name`, `handle`, `type`, `host`, `software`, `mutual`. `host` comes from the actor IRI; `software` from `federation_known_servers`; `mutual` from `accepted_following_iris` (one query per page, not one per row). When the stored profile has no name or handle, the fields are `null` and the row shows the host and the actor IRI. This is a display of missing data, not a default that drives behaviour.
3. `GET /api/federation/following`: add a `state` query parameter (`state=accepted`) so that the pages are full and `total` matches the counter (`UC-D5`). Add `host`, `software`, and `mutual` (from `get_follower`) to each item.
4. `build_user_home_profile`: add `notes_count` and `articles_count` (Section 4.3).
5. With V2 only (`UC-D2`): a public read of the lists, the sidecar collections, and `account_connections` change. This is out of scope until the owner decides V2.

No database schema change is necessary for V1.

## 7. Text (Catalog Keys)

All new text goes to `en.json` and `ko.json` from the start. Proposed keys (final names at implementation):

`home.connections.back_timeline`, `home.connections.followers_title`, `home.connections.following_title`, `home.connections.search`, `home.connections.more`, `home.connections.mutual`, `home.connections.group`, `home.connections.follow_back`, `home.connections.profile`, `home.connections.remove_follower`, `home.connections.unfollow`, `home.connections.confirm_remove`, `home.connections.confirm_unfollow`, `home.connections.followers_empty`, `home.connections.following_empty`, `home.connections.private_list`, `home.connections.owner_only_footer`, `home.connections.since_follower`, `home.connections.since_following`, and for B and C `home.connections.posts_summary`, `home.connections.show_notes`, `home.connections.show_articles`, `home.connections.last_post`.

## 8. Tests

- Unit (interface and I/O only): the new fields of `GET /api/federation/followers` and `GET /api/federation/following?state=accepted`; the moved stored-profile function used by both routes (`account_connections` answer stays the same).
- E2E (one new spec, run one file through `CLAIRE_E2E_RUNNER=systemd scripts/e2e.sh`): owner opens followers, sees a row with name and handle, removes the follower with the two-step confirm, the counter decreases; `Esc` closes and focus returns to the counter; a visitor sees the followers and following counters as text (V1) and the posts button works.
- Keep `e2e/user_home_threads.spec.js` and `e2e/user_home_interactions.spec.js` passing (shared slots and keys).

## 9. Work Units (after the owner decisions)

| Unit | Work |
| :--- | :--- |
| UC1 | Store function for the stored actor profile; use it in `account_connections`. |
| UC2 | New fields of the two owner list routes; `state` parameter; unit tests. |
| UC3 | `notes_count` and `articles_count` in the profile data (only for B or C). |
| UC4 | Counter buttons and the chosen placement in `user_home_ap.js` and `user_home.css`; catalog keys. |
| UC5 | Row actions with the two-step confirm; counter update; `j`/`k`; search filter. |
| UC6 | E2E spec; update `FEDERATION.md` or `WEBUI.md` (implemented state) and the status of this document. |

## 10. Files

- `src/bible/static/js/user_home_ap.js` (`renderProfileCard`, global events, thread view interaction)
- `src/bible/static/css/user_home.css`
- `src/bible/templates/index.html`, `src/claire/api/templates/private_profile.html` (only if the placement needs a new host element)
- `src/claire/accounts/user_home.py` (`build_user_home_profile`)
- `src/claire/api/accounts_routes/federation.py` (`federation_followers_get`, `federation_following_get`)
- `src/claire/api/mastodon_api/routes.py` (`_stored_profile`, `account_connections`)
- `src/claire/store/federation_client.py`, `src/claire/store/federation.py`
- `src/claire/i18n/locales/en.json`, `src/claire/i18n/locales/ko.json`
- With path URLs (`UC-D3`): `src/claire/api/server.py`, `src/claire/api/security.py`, `src/claire/api/v1/reference.py`
