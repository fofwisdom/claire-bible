# User Home ActivityPub Profile, Timeline, and Knowledge Map Design

- Status: Partially implemented (conditional Proposal B and Section 5 post interactions implemented, including Section 5.8 rule 7 via `FN6` `sidecar/fedify/src/actors.ts::setWebFingerLinksDispatcher`, while `A3` `PI11` `EmojiReact` remains on hold; verified against `HEAD e4aa3d10`, `claire.db` `SCHEMA_VERSION = 95`, `client.db` `CLIENT_SCHEMA_VERSION = 26`). Amended by [`FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md`](FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md) (`FN6`, `FN7a`, `FN7c`, `FN7d`, 2026-12-08): `Person` adds `icon`, `image`, `PropertyValue`, `indexable`, `featured`, and `featuredTags`; posts add outbound media, `Question` polls, and remote `QuoteAuthorization` verification; Section 5.8 rules 2 and 7 converge onto Fedify `setWebFingerLinksDispatcher` and `ctx.lookupWebFinger`.
- Related documents:
  - [Home Overview and Context Panel Design](HOME_OVERVIEW_AND_CONTEXT_PANEL_DESIGN.md)
  - [Federation Implementation](../implementation/FEDERATION.md) (§3.1, §4, §25, §28)
  - [Web UI Implementation](../implementation/WEBUI.md) (§4)
  - [API HTTP Contract](../implementation/API_HTTP_CONTRACT.md)
  - [Schema Versioning](../implementation/SCHEMA_VERSIONING.md)
  - [User Home Timeline Replies and Thread View Design](USER_HOME_THREADS_DESIGN.md) (implemented 2026-12-03, replaces retired `USER_HOME_REPLIES_AND_THREAD_DESIGN.md`)
  - [Fedify-Native ActivityPub Convergence Design](FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md) (`FN6`, `FN7a`, `FN7c`, `FN7d`)

## 1. Goals

This design specifies how the personal User Home (`/@{username}/`) shows the ActivityPub identity and the personal Knowledge Base overview together:

1. Show the account ActivityPub profile (`Person` handle, display name, bio `summary`, Fediverse follow handle copy/dialog trigger, and compose Note dialog for owners) in the User Home header card.
2. Use the short title **Timeline** (`타임라인`) for the outbox timeline section.
3. Apply conditional **Proposal B** layout:
   - **Wide / desktop container (`>= 960px`)**: Full-width ActivityPub Profile card at the top, followed by a two-column workspace grid: Timeline on the left, and Knowledge Base Summary with the Ontology Health strip, Recent Ingestion, Knowledge Map (Star-Constellation mini-map canvas with tabs for **Hubs**, **Bridges**, and **Recent**), Themes, and Maintenance on the right. The Home view has no left document list, no right context panel, and no entity dock: the Home surface uses the full center width (flat single-surface cards, content at most `1240px` wide).
   - **Narrow / mobile container (`< 960px`)**: Full-width ActivityPub Profile card at the top, followed by mobile-only tabs (**Timeline** | **Knowledge Base**) using progressive enhancement (`hidden="until-found"`).
4. Show an **always-public Knowledge Base summary** (`kb_summary`: label, public/private badge, document/entity/relation counts, and last ingestion date) in visitor views even when personal KB `is_public` is `0`, without leaking private document titles, entities, articles, or `/graph` and `/documents` routes.
5. Add editable account bio `summary` backed by `claire.db` (`accounts.summary`, schema v42) and federated as escaped HTML `<p>...</p>` on ActivityPub `Person.summary` (internal federation contract `1.16`).
6. Exclude personal ActivityPub Profile, Timeline, and mobile tabs on Shared KBs (`/kb/{number}/`).

## 2. Account Bio `summary` and ActivityPub Federation

- **Storage**: `accounts.summary TEXT NOT NULL DEFAULT ''` in `claire.db` (schema version 42).
- **Validation**: `validate_summary` in `src/claire/api/accounts_routes/common.py` accepts plain text up to 500 characters (`SUMMARY_MAX_LENGTH = 500`) and rejects disallowed control characters.
- **Edit surface**:
  - API: `PATCH /api/me` accepts `{"summary": ...}` and `me_payload` returns `"summary"`.
  - Console UI: `/account/profile` renders a top-level `.console-subcard` (`#settings-summary`) managed by `console_account.js`.
- **Federation**:
  - When `AccountStore.update_summary()` changes `summary` on an account with an active federation actor, it enqueues `update_actor` (`Update(Person)`).
  - Internal federation API (`1.16`) adds nullable `summary: string | null` on `ActorRecord`.
  - The Fedify sidecar escapes HTML entities and wraps non-empty text in `<p>...</p>` (with `<br>` for line breaks) on ActivityPub `Person.summary`, and omits `summary` when empty.

## 3. Conditional Proposal B Layout (`/@{username}/`)

- **Full-width Home**: On the Home view (`body[data-center-view="home"]`), `#docs`, `#detailpane`, and `#entity-dock` are hidden and `#wrap` has one column. `#homewrap` fills the center width. `.home-inner` has `max-width: 1240px` and `word-break: keep-all`. Cards are flat single surfaces with `1px` hairline borders and dividers, and no rounded boxes inside rounded boxes. Buttons, filters, and tabs share the crisp `.ws-btn` look (`1px` border, accent border on hover, `3px` bottom border when active). On a screen of `720px` or less, the bottom bar hides the document list and context buttons on Home.
- **Container query**: `.home-profile-layout` / `.home-b-grid` enables the two-column desktop grid when container width is at least `960px` (personal Home: `minmax(0, 1.45fr) minmax(380px, 1fr)`; Shared KB Home: a balanced two-column grid), and hides `#home-mobile-tabs`.
- **Narrow viewport (`< 960px`)**: `#home-mobile-tabs` becomes visible with two tabs (`Timeline` and `Knowledge Base`), switching panels while preserving in-page search via `hidden="until-found"`.
- **Ontology Health strip**: `#home-health-strip` inside `#home-kb-summary` shows three clickable cells: topic clusters (`주제 묶음`), logical contradictions (`논리 모순`), and type-rule mismatches (`타입 규칙 불일치`). A click opens the Entity view at Overview, the conflict audit, or the mismatch audit. Privacy: the strip is not shown and its data is not loaded for a visitor of a private Knowledge Base (`is_public` is `0`).
- **Knowledge Map**: Preserves `#home-map` with `#home-map-col-hubs` (Hubs), `#home-map-col-bridges` (Bridges), and `#home-map-col-recent` (Recent), plus a Star-Constellation canvas preview (square hubs, circle satellites, gradient edges, slow particles that stop with `prefers-reduced-motion`). The tabs `핵심 허브`, `다수 문서 연결`, and `최근 7일` switch the visible list; all three lists show by default on desktop.
- **Recent ingestion**: `#home-recent` has hairline rows and the link `전체 문서 보기 ›`, which opens the Document view (`문서`), where the document list is visible.
- **Shared KB exclusion**: When `ns.pinned_kb_id` is set (`/kb/{number}/`), `GET /home-profile` and `GET /home-timeline` return `404`, and `ClaireUserHome` hides `#home-ap-profile`, `#home-ap-timeline`, and `#home-mobile-tabs`.

## 4. Public Endpoints and Visitor Privacy Boundary

- `GET /home-profile` (`/@{username}/home-profile`):
  - Returns `{"actor": ..., "kb_summary": ...}` for an active personal account with `Cache-Control: no-store`.
  - `kb_summary` (`label`, `is_public`, `documents`, `entities`, `relations`, `last_ingest_at`) is always returned regardless of `personal_kb.is_public`.
  - Exposes no private document lists, entity names, or article items when `is_public` is `0`.
- `GET /home-timeline` (`/@{username}/home-timeline`):
  - Supports `limit` (1 to 50, default 20), `max_id` (cursor), and `kind` (`all`, `note`, `article`).
  - Returns public `Note` items and public `Article` entries when personal KB `is_public` is `1`, or public `Note` items only when `is_public` is `0`.
- **Private Visitor SSR (`private_profile.html`)**:
  - Sets `data-profile-state="private"` when `is_public` is `0` for non-owners.
  - Renders SSR Actor Profile, `summary`, always-public KB Summary card (`#uh-private-kb-summary`), and public `Note` Timeline (hydrated by `user_home_ap.js`), while `/graph` and `/documents` keep returning `404`.

## 5. Post Interactions: Boost, Like, Quote, Bookmark

- Status: Partially implemented — post interactions implemented (2026-12-01), and Section 5.8 rule 7 (this server as the home server of Activity Intents) is implemented via `FN6` (`sidecar/fedify/src/actors.ts::setWebFingerLinksDispatcher`); `A3` (`PI11`, `EmojiReact`) remains on hold. The owner decided PI4, PI5, PI6, PI10, and PI11 on 2026-12-01. The other decisions are decisions of the agent by the instruction of the owner ("implement the recommended decision first"); the owner has not confirmed them. Section 5.7 lists the other views with data and their state.
- Implementation record: [`FEDERATION.md`](../implementation/FEDERATION.md) Section 28.

### 5.1 Goal

A post of the timeline of the User Home has five controls: reply, boost (`Announce`), like (`Like`; the request of the owner calls it 즐겨찾기, and the term of [`GLOSSARY.md`](../implementation/GLOSSARY.md) is 좋아요), quote (FEP-044f), and bookmark (북마크). The same controls must work when stage 1 (교류) of `/syndication` shows an ActivityPub timeline later. Thus the controls do not belong to the User Home: one module draws them, and one set of routes serves them, for each page that shows a post.

The activities go through the Fedify sidecar only. Claire makes no ActivityPub JSON: it makes a task, and the sidecar makes the `Like`, the `Announce`, the `Undo`, and the `QuoteRequest` with the vocabulary of Fedify and sends them (Sections 25 and 26 of `FEDERATION.md`). This section adds no activity type and no change of the sidecar. *(Amended 2026-12-08 by [`FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md`](FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md) `FN7c`–`FN7d`: Phase 2 adds inbound remote `QuoteAuthorization` verification, `Add`/`Remove`, and `Question` poll vote support.)*

### 5.2 Data Graph

```mermaid
erDiagram
    ACCOUNT ||--o{ TIMELINE_ITEM : "has (client.db)"
    ACCOUNT ||--o{ NOTE : "writes (client.db)"
    ACCOUNT ||--o{ PUBLISHED_OBJECT : "publishes (claire.db)"
    POST_ADDRESS ||--o| TIMELINE_ITEM : "object_iri, one item for each account"
    NOTE ||--|| POST_ADDRESS : "/ap/objects/{id}"
    PUBLISHED_OBJECT ||--|| POST_ADDRESS : "/ap/objects/{id}"
    REMOTE_OBJECT ||--|| POST_ADDRESS : "address of another server"
    TIMELINE_ITEM ||--o{ CLIENT_TASK : "like, undo_like, announce, undo_announce (ref_id)"
    NOTE ||--o| CLIENT_TASK : "quote_request (ref_id)"
    NOTE }o--o| POST_ADDRESS : "quote_of_iri"
    POST_ADDRESS ||--o{ OBJECT_REACTION : "counter of an own object (inbound Like, Announce)"
    POST_ADDRESS ||--o{ QUOTE_AUTHORIZATION : "approved quotes of an own object"

    TIMELINE_ITEM {
        int id PK
        int account_id
        text object_iri
        int in_timeline "0 for an item that a page made by an address"
        int favourited "state of the Like of the account"
        int boosted "state of the Announce of the account"
        int starred "the bookmark (북마크): private, no activity"
        int unread
    }
    CLIENT_TASK {
        int id PK
        text kind
        text target_iri "the post address"
        int ref_id "item id, or note id"
    }
    NOTE {
        int public_id PK
        text quote_of_iri
        text quote_state "pending, approved, refused, revoked"
        text quote_policy "public, followers, manual, nobody"
    }
```

- The key of a post on a page is its **object address** (`object_url` of `GET /home-timeline`, `object_iri` of `GET /api/federation/timeline`). The key of each action is the **item** of the account for that address (`federation_timeline_items`, unique for `account_id` and `object_iri`).
- The item is the one record of the state of the account for a post: `favourited`, `boosted`, and `starred`. No new table and no new column: `client.db` and `claire.db` do not change.
- The counters of a post of this server come from `federation_object_reactions` (likes, boosts) and `federation_quote_authorizations` (approved quotes), as before.

### 5.3 Workflow Graphs

Draw of the controls and state of the viewer:

```mermaid
sequenceDiagram
    participant P as Page (User Home, later /syndication)
    participant M as ClaireApInteractions
    participant C as Claire routes
    P->>C: GET /home-profile (answer has viewer.account)
    P->>C: GET /home-timeline (public posts with counters)
    P->>M: barHtml(post) for each post
    alt viewer.account is true
        P->>M: load(addresses)
        M->>C: POST /api/federation/posts/states
        C-->>M: actor, states (item_id, favourited, boosted, starred)
        M->>P: pressed state of each control
    else no account
        P->>M: load(addresses, {account: false})
        M->>P: no bookmark, the other controls open the dialog of the Fediverse ID
    end
```

One action of an account of this server:

```mermaid
flowchart TD
    A[Click on a control] --> B{Viewer}
    B -- visitor --> R[Dialog: Fediverse ID of the visitor] --> R1["GET /api/federation/intents: WebFinger of the ID, safe templates only"] --> R2["Open the intent of the action on the home server (Like, Announce, Create with inReplyTo), else Object, else the subscribe template, else /authorize_interaction"]
    B -- account --> C{Item of the address known?}
    C -- no --> D[POST /api/federation/posts/item] --> D1{Public post of this server, or an item of the account?}
    D1 -- no --> X[404 object_not_found]
    D1 -- yes --> E[Item, in_timeline 0, read]
    C -- yes --> F{Action}
    E --> F
    F -- bookmark --> G["PATCH /api/federation/timeline/{item}: starred"] --> G1[No task, no activity. The item is in the starred stream and stays through the retention run]
    F -- like or boost --> H["POST or DELETE /api/federation/timeline/{item}/favourite or boost"] --> H1[Task like, announce, undo_like, undo_announce]
    F -- quote --> I[Compose dialog of the page, else of the module] --> I1["POST /api/federation/notes with quote_of = item"] --> I2[Note with quote state pending, task quote_request]
    F -- reply --> J[Compose dialog of the page, else of the module] --> J1["POST /api/federation/notes with in_reply_to = item"] --> J2[Note, task note]
    J2 --> S2
    H1 --> S[Fedify sidecar: Like, Announce, Undo]
    I2 --> S2[Fedify sidecar: QuoteRequest for a quote, then Create of the note]
    S --> T[Inbox of the author, through the loopback for an account of this server, also for the own account]
    S2 --> T
    T --> U[Counter of the post on the server of the author. Accept or Reject of the quote]
```

### 5.4 Decisions

| ID | Decision | Reason |
| :--- | :--- | :--- |
| PI1 | A page knows a post by its object address. `POST /api/federation/posts/item` gives the item of the caller for the address. Each action uses the existing routes of the item. | The User Home has posts, not items. `/syndication` has items. The address is the one key that the two pages share, and the routes of the item stay the one place that makes tasks. |
| PI2 | An account of this server is a peer as an account of another server: the like, the boost, and the quote of a post of this server go through the sidecar and the loopback. No local path writes a counter. | Owner decision RD30. |
| PI3 | A new item comes from a public post of this server only: a published document object or a rendition object of a public personal knowledge base, or a note that is not deleted, of an account that is an actor. Another address needs an item that the account has already (an inbound post). | The route does not fetch an address of another server: that is the work of the thread fetch and of the follow. A page that shows posts of other servers has their items. |
| PI4 | The bookmark (북마크) is the mark `starred` of the item. It is private, makes no activity, and needs no actor. The bookmark stream of `/syndication` also shows the bookmarked items outside the home stream. The term is 북마크 in each view (owner decision of 2026-12-01: the specification of the User Home leads; `/syndication` is a prototype). | ActivityPub has no bookmark activity, and no FEP defines one. One concept has one record and one term. |
| PI5 | An own post has each interaction: reply, boost, like, quote, and bookmark (owner statement of 2026-12-01). The refusal 409 `own_item` and the rule that the inbox ignores a `Like` of the author were decisions of an agent, not of the owner; they do not exist now. | The activities go to the own inbox through the loopback (RD30), as for each other actor. |
| PI6 | A viewer without an account of this server gets a dialog for the Fediverse ID of the viewer. The action opens on the home server of the viewer by its Activity Intents (FEP-3b86; owner decision of 2026-12-01: follow the FEP). Section 5.8 has the rules. A viewer without an account has no bookmark. | A bookmark is data of an account. The FEP gives each server its own address for each action. |
| PI7 | The answer of `GET /home-profile`, and the data of the private-profile page, have `viewer.account`. The page asks for the states only when it is true. | The states route gives 404 without an account. A request that fails for each visitor is a console error and is not necessary. |
| PI8 | A count changes at once after a like or a boost of the viewer. The server of the post counts the activity when the delivery comes. | The 의견 tab does the same. The delivery takes time. |
| PI9 | The quote control is off for a post whose quote policy is `nobody`. For the other policies the request goes out, and the note shows "waits for the answer of the author". | The author refuses each request of a `nobody` post. For `followers` the page does not know if the viewer is a follower. |
| PI10 | The bar has a reply control (owner decision of 2026-12-01). The reply is a note with `in_reply_to` = the item. | The compose routes have the reply. |
| PI11 | Emoji reactions (`EmojiReact`, FEP-c0e0) are on hold (owner decision of 2026-12-01). | |

### 5.5 Use from Another Page

`src/bible/static/js/ap_interactions.js` (`window.ClaireApInteractions`) and `src/bible/static/css/ap_interactions.css` do not depend on the User Home. A page does these steps:

1. Load the two files and the catalog keys `post.*`.
2. Put `barHtml({object_iri, likes, announces, quotes, quote_policy, author})` into each post. A count that is not a number shows no number.
3. Give the state of the viewer: `load(addresses)` asks the server, or `seed({address: {item_id, favourited, boosted, starred}}, {actor})` gives the items that the page has already (stage 1 of `/syndication` has them in `GET /api/federation/timeline`).
4. Give each click to `handleClick(event)`. It gives `true` when the click was on a control.
5. Optional: `configure({compose})` gives the reply and the quote (`target.mode`) to the compose dialog of the page (`ClaireSyndicationCompose.open` in `/syndication`). Without it the module shows its own dialog.
6. Optional: the document event `claire:post-interaction` (`detail`: `object`, `action`, `state`) tells the page each change.

### 5.6 Limits

- A count of a post of another server is not available on a page of this server: the item has no counters of a remote object.
- The identifiers of the bookmark are `starred`. Only the labels have the term 북마크.

### 5.7 Other Views, with Data

Data: read on 2026-12-01. The numbers of FediDB (`fedidb.com/software`) are servers / monthly active users: Mastodon 8,688 / 649,000; Pixelfed 617 / 144,000; Lemmy 393 / 28,200; PeerTube 1,572 / 26,300; Misskey 1,068 / 1,380 (this number is too low to be correct); Akkoma 376 / 2,173. Other counters give different numbers (Fediverse-Observer: Mastodon 836,360). A statement with "not confirmed" has no source that the agent read.

State on 2026-12-01 after the answers of the owner: A1 decided (북마크, one record; done). A2 done (PI5). A3 on hold (PI11). A4 decided: follow FEP-3b86; the part of the visitor is done (Section 5.8 rules 1 to 6). A5 and A7 are the open part of the same decision (Section 5.8 rule 7). A9 done (PI10). A6 and A8: no answer of the owner, no change. The rows below keep the text and the data that the owner read.

| ID | Other view | Data | Cost and effect of a change |
| :--- | :--- | :--- | :--- |
| A1 | One name for the bookmark and the star: 북마크 in all views, or 별표 in all views. Or two records: a bookmark apart from the star. | No bookmark activity and no FEP: bookmarks are private and local in Mastodon. Bluesky added private bookmarks in September 2025 and keeps them outside its protocol. Mastodon 4.6 (June 2026) "Collections" are lists of accounts, not of posts. No trend to public bookmarks of posts was found. | A new label is a catalog change only. Two records need a new column and a rule for the retention run. Recommendation: one record, and the owner selects the one label (a term decision for `GLOSSARY.md`). |
| A2 | Permit the like, the boost, and the quote of an own post. | Mastodon documents the quote of an own post ("you can always quote yourself"), and FEP-044f says that a quote of an own post needs no authorization. The boost and the like of an own post on Mastodon, Misskey, Bluesky, Threads, and X: not confirmed by a source in this work. | Remove 409 `own_item`, deliver to the own inbox through the loopback, and approve an own quote without a request. It needs tests with a real sidecar. Effect: the owner can use all four controls on the own User Home; now the owner has the bookmark only there. |
| A3 | Emoji reactions (`EmojiReact`, FEP-c0e0) in addition to, or in place of, the like. | FEP-c0e0 is a draft. Misskey, Pleroma, Akkoma, Hollo, Mitra, and Iceshrimp.NET support it; Mastodon does not, and no plan of Mastodon was found. A server without support reads a `Like` with `content` as a plain like. Fedify 2.4.6 has the class `EmojiReact`. | A new task kind, a new column or table for the emoji, and a picker. Low value for the largest part of the network (Mastodon). Recommendation: no change now. |
| A4 | Remote interaction with Activity Intents (FEP-3b86) before the fixed address. | FEP-3b86 is a draft. Publishers: Mastodon (`Create`, `Object`), NodeBB, Emissary, Friendica, WordPress, Loops, PieFed, Forte, streams, Mitra. The order of the FEP: intents first, then the OStatus subscribe template of WebFinger, then fixed paths. `/authorize_interaction?uri=` is the address of Mastodon for the `Object` intent and for the subscribe template. | The browser cannot read WebFinger of another server in each case (CORS), so a route of Claire must do the lookup: a new outbound request with the SSRF rules. Effect: servers that are not Mastodon-compatible work (Misskey has no `/authorize_interaction`). Recommendation: a later step; the fixed address serves the largest part. |
| A5 | Publish Activity Intents of this server, so that a page of another server can start a like or a boost here. | Consumers of intents: Mastodon (`Follow`, `Announce`, `Like`, `Object`), WordPress (`Like`, `Announce`), Emissary, NodeBB. | A WebFinger link for each intent and a page such as `/authorize_interaction?uri=` on Claire that makes the item (the thread fetch can get a remote object). This is the inbound half of A4. Recommendation: decide with A4. |
| A6 | `viewer` state inside `GET /home-timeline` in place of the states route. | Mastodon's API puts `favourited`, `reblogged`, and `bookmarked` into each status for the token of the caller. | One request less. But the public answer then differs for each viewer, and `/syndication` and other pages need the states route anyway. Recommendation: no change. |
| A7 | A new item for an address of another server (fetch by the server). | Mastodon resolves a remote address with a search (`resolve=true`) before an interaction. | A signed fetch task and its SSRF rules; the thread fetch has most of the code. It is necessary for A5. Recommendation: with A5. |
| A8 | Show the quote control only when the policy permits the viewer (`followers` needs the follower state). | Mastodon 4.5 (2025-11-06) has the policies Anyone, Followers only, and Just me, and shows a control that is off when the policy refuses the viewer. FEP-044f implementations: Mastodon, Pixelfed, Friendica, WordPress ActivityPub, PieFed, Loops, Bonfire, Iceshrimp.NET, and others; Misskey, GoToSocial, Akkoma, and Threads are not in the list of the FEP. | The states route must give the follower state for each author. Small. Recommendation: do it when the quote gets more use. |
| A9 | A reply control in the same bar. | Each ActivityPub microblog has reply, boost, like, and bookmark in one bar. | The compose routes have `in_reply_to`. The module needs a second dialog mode. Small. The request did not name it. |

### 5.8 Activity Intents (FEP-3b86)

Owner decision of 2026-12-01: Claire follows FEP-3b86 (status of the FEP: draft). Implementation record: `FEDERATION.md` Section 28.3.

A page of Claire for a viewer without an account (Claire as the remote server of the FEP):

1. The dialog asks for the Fediverse ID of the viewer and keeps it in the browser (FEP Section 7.1).
2. *(Amended 2026-12-08 by [`FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md`](FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md) `FN6`)* `GET /api/federation/intents` reads the WebFinger document of the ID on the server side, with the private network policy of the fetchers. In Phase 1 convergence, remote WebFinger lookups move to sidecar `ctx.lookupWebFinger(...)` via internal API, and `user_home_ap.js` uses `/api/federation/intents` instead of a hardcoded `/authorize_interaction` path.
3. Only a safe template goes to the page: `https`, a public DNS name, no variable in the scheme or the host (FEP Section 6.3). An unsafe template is absent.
4. The page fills each known parameter with a percent-encoded value and each other parameter with an empty string (FEP Sections 3.2 and 3.3), sends `(close)` as `on-success` and `on-cancel`, and opens the address with `GET` in a new window (FEP Section 6.1).
5. Mapping: like = `Like` (`object`), boost = `Announce` (`object`), reply = `Create` with `inReplyTo`. The FEP has no intent for a quote: the quote opens the post on the home server (`Object`).
6. Sequence when an intent is absent (FEP Section 7.2): `Object`, then the OStatus subscribe template, then the fixed path `/authorize_interaction?uri=` of Mastodon. A viewer that gives a domain only gets the fixed path.

Claire as the home server of the FEP *(Scheduled in Phase 1 of [`FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md`](FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md) `FN6` via `setWebFingerLinksDispatcher`)*:

7. Publish the intents `Like`, `Announce`, `Create`, `Object`, and `Follow` in the WebFinger answer of each actor (the sidecar), and serve each intent address: sign-in, a page that shows the action and asks for confirmation (a `GET` changes no data, FEP Section 6.1), the action with the routes of Section 5.4, and the interstitial page before a redirect to `on-success` or `on-cancel` (FEP Section 3.4). An intent of a page of another server names an object of another server, thus this part needs a task of the sidecar that reads one object by its address and makes the item (A7), with a change of the internal API contract. Without that task the published intents fail for their main case, so the two parts go together.

