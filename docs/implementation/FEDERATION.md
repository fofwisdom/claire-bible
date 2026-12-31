# Federation Implementation Reference

Basis: `claire.db` v102, `client.db` v28, `auth.db` v12 (prior phases FP1 to FP4, units GL1 to GL3, FS1 to FS7, FNU4 to FNU7, User Home ActivityPub lists/type-filtered timelines, Shared KB Scribe Federation Phase 1–2, and contract 1.42). Readers: agents and operators who change or operate the Fedify sidecar federation.

Design principles: [`ACCOUNT_IDP_AND_FEDIFY_SIDECAR_INTEGRATION_DESIGN.md`](../design/ACCOUNT_IDP_AND_FEDIFY_SIDECAR_INTEGRATION_DESIGN.md) (phases FP1 to FP3), [`FEDERATION_REMOTE_READING_DESIGN.md`](../design/FEDERATION_REMOTE_READING_DESIGN.md) (phase FP4 and the work that waits), [`FEDERATION_GO_LIVE_DESIGN.md`](../design/FEDERATION_GO_LIVE_DESIGN.md) (units GL1 to GL4), [`FEDERATED_SERVER_MANAGEMENT_DESIGN.md`](../design/FEDERATED_SERVER_MANAGEMENT_DESIGN.md) (units FS1 to FS7), and [`PRIVATE_NETWORK_FEDERATION_DESIGN.md`](../design/PRIVATE_NETWORK_FEDERATION_DESIGN.md) (private network FQDN allowlist and contract 1.39). This document tells what the code does now. Section 13 lists choices that the code made in phases FP1 to FP3.

## 1. Scope and State

Phases FP1 to FP3 and all units of phase FP4 are implemented. A remote server can resolve the handle `@username@{host}` to an actor document, get the public keys of the actor, and follow the actor. An account owner can publish documents of a public personal knowledge base to followers, follow remote actors, read their posts, and reply, favourite, boost, and quote (for every federation actor). The admin sees each known server and moderates it (Section 29).

| Function | State |
| :--- | :--- |
| WebFinger, NodeInfo, actor document (`discoverable` from `profile_public`, contract 1.15), server actor | Implemented (Sections 3 and 4.1) |
| Internal federation API: `config`, `heartbeat`, `actors`, `keys` | Implemented |
| Actor keys in `auth.db` | Implemented |
| Edge service: one upstream for the external reverse proxy, always active in production with the rules of Section 10 in the repository (no `CB_EDGE` switch) | Implemented (unit GL3, revised GD2 2026-11-22). Section 10.1 |
| Federation without a switch: no server setting `federation`, no container switch `CB_FEDERATION`; the sidecar is a service of each installation | Implemented. Section 7.1 |
| Readiness checks GF1 to GF20 (a report of the state, not a gate) | Implemented (API, CLI, and the console section `/admin/federation`). Answer attribution, path record, and traffic counters: Section 7.2 (units GL1 and GL2, 2026-11-22) |
| Alternate link on the profile page; `PATCH /api/me` changes `profile_public` with no step-up confirmation (Section 8.1, decision GD6) | Implemented |
| `claire.db` version 17: followers, tombstones, domain blocks (Section 5.6) | Implemented (FP2-1). Version 76 changed the domain blocks to moderation rules (Section 29.5). |
| Internal federation API: `inbox-events`, `followers`, `domain-blocks` (since contract 1.29 `server-rules`) (Section 5.3) | Implemented (FP2-2). The sidecar uses them for the inboxes and the followers collection (FP2-3). |
| Public inboxes, `Accept(Follow)`, public followers collection, blocked domains in the sidecar (Section 4.3) | Implemented (FP2-3) |
| Management of followers and domain blocks: API and console sections `/account/federation` and `/admin/federation` (Section 7.5) | Implemented (FP2-4). Since unit FS7 the domain blocks are moderation rules of the tab "알려진 서버" (Section 29). |
| Federated servers: known servers of all ActivityPub servers with their sources, refused contacts, reads with NodeInfo, availability (`available`, `failing`, `unavailable`), moderation rules (`none`, `limit`, `suspend` and three options), purge, admin routes `/api/admin/federation/servers*`, internal routes of contract 1.29, console tab (Section 29) | Implemented (FS1 to FS7, `claire.db` version 76) |
| `claire.db` version 18: published objects and the outbox; routes `POST /api/federation/publish` and `POST /api/federation/withdraw` (Section 7.6; until 2026-12-02 `retract`, a removal) | Implemented (FP3-1). `publish` requires an active actor and a public personal KB (decision GD8: `profile_public` is not a gate). `claire.db` version 67 adds `federation_objects.withdrawn_at` (PV7). |
| Internal federation API: `outbox-tasks`, task acknowledgement, `objects`, `actors/{public_id}/outbox` (Section 5.8) | Implemented in Claire, with client functions in the sidecar (FP3-2) |
| Sidecar task poller, delivery of `Create`, `Update`, and `Delete` of an `Article` to followers, public object path and outbox collection (Section 4.4) | Implemented (FP3-3) |
| Lifecycle tasks (`Update(Person)`, purge with `Delete(Person)` and the skip option) and privacy triggers (private KB, purged document, deleted KB) (Section 8.5) | Implemented (FP3-4). `update_profile_public` enqueues `update_actor` (decision GD7). |
| Publish dialog of `/syndication` (Section 7.7), recovery command `claire federation requeue` (Section 7.4) | Implemented (FP3-5; own dialog since 2026-12-01) |
| Account feeds: `claire.db` version 21, poller, OPML import and export, routes `/api/feeds*`, command `claire feeds poll` (Section 15). They need no actor and work in single mode. | Implemented (FP4-F1, FP4-F2) |
| Feed view in `/syndication`: tree of folders and feeds, list, reader in the sandbox frame, link share, star, read state, feed discovery, ingest of one item, merge by URL with the timeline (Section 23). It works in single mode. | Implemented (FP4-F3) |
| Inbound posts: `client.db` version 2 (`federation_timeline_items`), internal endpoints `timeline-events` and `timeline-interest`, fan-out, the timeline rule, and the parent chain (Section 18) | Implemented (FP4-4) |
| Federation client: timeline routes, render route with the `remote` token, ingest of one item, stage bar and client view in `/syndication`, context menu with the Markdown export, console fields of the reading settings (Section 19) | Implemented (FP4-5). Reply, favourite, and boost: Section 25. |
| Media storage backends: local default, S3-compatible object storage (reference server: Garage), console section `/admin/storage` with its routes and the connection test, read fallback to local storage, command `claire media migrate` (Section 20) | Implemented (FP4-1) |
| Media proxy: `client.db` version 3 (`federation_media_cache`), route `/media/remote/{url_hash}` with the media token, fetch rules, media in the body of an item, cleanup of entries, command `claire federation prune` (Section 21) | Implemented (FP4-7) |
| Inbound interactions with the account: `client.db` version 4 (`federation_object_reactions`, `federation_auto_replies`), contract 1.4, mentions and replies of actors that are not followed, counters of `Like` and `Announce` on published documents, mention rate limit, automatic notice for a non-public message (Section 22) | Implemented (FP4-8) |
| Thread fetch: route `POST /api/federation/timeline/{item_id}/context`, task `fetch_context` of the client outbox, internal endpoints `context-tasks` and `context-objects`, contract 1.5, sidecar fetch with `@fedify/backfill` (Section 24) | Implemented (FP4-6) |
| Outbound interactions: `client.db` version 5 (`federation_notes`), contract 1.6, reply, new note, edit, delete (410), content warning, language, hashtags, favourite and boost with their undo, counters of own notes, compose controls of the client (Section 25) | Implemented (FP4-9). Works for every federation actor regardless of `profile_public` (decisions GD7 and GD8). |
| Quotes (FEP-044f): `client.db` version 6 (quote columns of `federation_notes`, `federation_quote_authorizations`), contract 1.7 (the quote policy of a published document of `claire.db` version 24 does not exist since version 49: a published document is always quotable, Section 26.4 rule 3), outbound `QuoteRequest` with the quote states, inbound requests with the quote policy, the authorization path `/ap/quote-authorizations/{id}` with 410 after a revoke, quote controls of the client (Section 26) | Implemented (FP4-9Q). Quote requests, approvals, refusals, and revocations for both own notes and published KB documents work for every federation actor regardless of `profile_public` (decision GD8). |
| End-to-end with a remote server and retention: the DrFed 0.1.0 test stack in Docker with scenarios of a real Claire process and its sidecar, the development switch `allow_private_addresses` (contract 1.8), the retention run of the timeline items in the daily cleanup and in `claire federation prune` | Unit FP4-10 complete. See Section 27. |
| Collections of an own object (phase E6 of [`DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md`](../design/DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md), contract 1.19, `client.db` version 10): `replies`, `likes`, and `shares` on each published document and own note, and the paths `/ap/objects/{id}/replies`, `/likes`, `/shares` | Implemented (Section 4.5) |
| Rendition objects (phase E4b of [`DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md`](../design/DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md), contract 1.20, `claire.db` version 52): one object for each published rendition that is not the 대표 정리본, the `claire:` fields of each object at its ID, the collection `claire:renditions`, and the signed body path `/ap/objects/{id}/body` | Implemented (Section 4.6) |
| Private network federation allowlist (contract 1.39): admin-managed FQDN allowlist in `claire.db` (`server_settings`), outbound `ssrfGuardFetch` and bounded `GET /internal/discover-hosts` in the sidecar, `POST /private-blocked` ephemeral notices, `media_proxy.py` enforcement, admin API `/api/admin/federation/private-allowlist*`, and the 5th `/admin/federation` tab | Implemented (Section 39) |
| Language data and reader translation (unit FNU4, `client.db` versions 21 and 23, no contract change): `summaryMap` of a content warning, the language of an incoming post with `content` and `contentMap`, the default language of a new note from the preferred languages and the script rule, translation of a stored public note or document through DeepL, Google Cloud Translation Basic, Azure Translator, or LibreTranslate (console section `/admin/translation`, card on `/account/profile`, routes `/api/translations*`), and the translation control on User Home, `/syndication`, and the Silvercord pages (Section 40) | Implemented (FNU4). The server keeps each translation while its object is on this server. Only LibreTranslate was observed live. |
| Mastodon-compatible client API for client applications (units FNU5, FNU6, FNU7, `claire.db` version 84, `client.db` versions 22 and 26, contract 1.42): the second API family of the OAuth server (`POST /api/v1/apps`, an own redirect scheme, optional PKCE, a token of the audience `{origin}/api/mastodon`), and the routes `/api/v1/*` and `/api/v2/*` of the documentation of the Mastodon API for the sign-in, the account (`update_credentials`, `{id}/{block,unblock}`, `/api/v1/blocks`), the home timeline, direct conversations (`/api/v1/conversations*`), statuses (`unlisted`, `pin`/`unpin`, `?pinned=true`), notifications (`mention`, `favourite`, `reblog`, `follow`), media, and search (Sections 41 and 43) | Implemented (FNU5, FNU6, FNU7). Decisions of the agent `FQ1` to `FQ16` wait for the owner (`FQ7`, `FQ9`, `FQ10` advanced in `FNU6`/`FNU7`). The application that was observed live is Flare 1.8.0 (Section 41.1). |
| Post-convergence boundary hardening and parity (unit FNU7, `claire.db` version 94, `client.db` version 26, contract 1.42): `hl:` remote hashlink SHA-256 verification and up to 4 gateway failover (`media_proxy.py`), `"claire-portable-v1"` media binary bundling (25 MiB / 10 MiB per blob) and digest check, post-`Move` read-only account lock (`accounts.moved_locked`, `409 account_moved`, step-up `/api/account/federation/portable/unlock`), `unlisted` visibility, and pin/unpin notes (max 5 `public`/`unlisted` notes) | Implemented (FNU7). Section 43. |

The sidecar makes these outbound requests: the public self-check to the public origin of this server (Section 7.2), signed fetches of remote actor documents and keys for the signature check of an inbox activity, deliveries of `Accept` and `Reject` for a `Follow` (Section 4.3), deliveries of published objects to the inboxes of followers (Section 4.4), deliveries of own notes, favourites, and boosts with the fetches of the actors that get them (Section 25), and deliveries of the quote activities with the fetch of the authorization of an `Accept` (Section 26).

## 2. Architecture

```mermaid
flowchart LR
    R["Remote server"] -->|HTTPS| P["External reverse proxy"]
    P -->|"production: all paths on CB_API_PORT"| E["edge (nginx, container port 8080)"]
    E -->|"federation paths of app host"| S["Fedify sidecar (Deno, container port 8790)"]
    E -->|"all other requests (Unix socket data/run/edge.sock)"| A["Claire api"]
    S -->|"Unix socket, signed requests"| I["Internal federation API (in the api process)"]
    I --- D1[("claire.db")]
    I --- D2[("auth.db: actor_keys")]
    S --- D3[("data/fedify/fedify.db")]
```

- Claire is canonical. The sidecar reads account data through the internal API for each request. The sidecar stores no account data.
- Control goes in one direction: the sidecar calls Claire. Claire does not call the sidecar.
- Claire does not register the federation paths. A federation path that gets to the Claire public listener returns 404, because it is not in `ROUTE_POLICY`.
- The sidecar returns 404 for all paths that are not federation paths, without a call to Claire.

| File | Function |
| :--- | :--- |
| `src/claire/api/federation_internal.py` | Unix socket listener, `ListenerRouter`, service key, `SignedRequestMiddleware`, `sign_request` |
| `src/claire/api/federation_routes.py` | Route table and sealed models of the internal API, `CONTRACT_VERSION`, `read_heartbeat` |
| `src/claire/store/actor_keys.py` | Key generation, encrypted storage, `ensure_actor_keys`, `load_actor_keys` |
| `src/claire/accounts/federation_readiness.py` | Readiness checks GF1 to GF20, answer attribution |
| `src/claire/api/accounts_routes/federation.py` | `GET /api/admin/federation` |
| `sidecar/fedify/src/internal_api.ts` | Signed client of the internal API with sealed response shapes |
| `sidecar/fedify/src/sidecar.ts` | WebFinger, NodeInfo, actor documents, server actor, public self-check, knowledge self-check (`/ap/self-check`), loop states |
| `sidecar/fedify/src/probes.ts` | Answer attribution of a self-check request, path record of the public host, traffic counters |
| `sidecar/fedify/src/diagnostics.ts` | Diagnostic records of the heartbeat (contract 1.26, Section 7.2): delivery journal, inbound signature rejections, inbound decisions |
| `sidecar/fedify/src/queues.ts` | Role-split SQLite queues (`fedify_msg_inbox`, `fedify_msg_outbox` with `ParallelMessageQueue(4)`, `fedify_msg_fanout`, `fedify_msg_task`) and legacy `fedify_message` migration |
| `sidecar/fedify/src/claire_contexts.ts` | Shared local Claire JSON-LD context registration in Fedify `preloadedContexts` |
| `ops/edge/`, `src/claire/api/edge_listener.py` | Edge service (always active in production, Section 10.1): the image with the reverse proxy rules and the edge listener of Claire |
| `sidecar/fedify/src/main.ts` | Entry point: database, Unix socket client, heartbeat, HTTP listener |

### 2.1 Accounts of the Same Server (RD30, 2026-11-26)

An account of this server is an actor as an actor of another server, in each interaction of the federation client ([`FEDERATION_REMOTE_READING_DESIGN.md`](../design/FEDERATION_REMOTE_READING_DESIGN.md) Section 6.7). One code path serves both.

1. **Loopback** (`sidecar/fedify/src/loopback.ts`, `main.ts`). The sidecar wraps the global `fetch`: a request to the canonical origin of its server (or `/.well-known/webfinger` on its `handle_host`) goes to its own request handler (`Sidecar.handle`) in the same process; each other request goes to the network. Fedify 2.4.6 on Deno makes its reads, deliveries, and WebFinger lookups with the global `fetch` after its address check (its runtime pinner is null on Deno), so the wrapper catches all of them. The transport of the internal API and the public self-checks (`publicSelfCheck`, `knowledgeSelfCheck`) keep the real `fetch`. The knowledge federation (its pinned transport) is not changed: a server does not exchange with itself.
2. **Order.** Deliveries run through role-split Fedify `SqliteMessageQueue` instances (`queues.ts`, started with `manuallyStartQueue: true` and stopped via per-instance `AbortController` on `Federation` rebuild or `Sidecar.close()`), so they arrive after task acknowledgement. Without a queue, Fedify sends synchronously and an `Accept` can arrive before Claire stores the follow actor (then Claire ignores it). Production sidecar instances must configure the role-split queues.
3. **Inbound rule** (`_peer_host`, `_own_actor_address`, `_object_refusal` in `federation_routes.py`). An address of this server is accepted for an inbound activity only when it is the address of the verified actor (the actor itself or its inbox) or the shared inbox, and the actor is an active account with a USERNAME. An object of this server is accepted only when it exists here (a published document object, a rendition object, or a note that is not deleted) and its author is the author that the object names. Another server cannot use an address of this server. This server is never a blocked domain (`_blocked` in `federation_note_routes.py`).
4. **Effects.** Two accounts of this server follow each other (WebFinger, `Follow`, `Accept`, the fill of Section 17.1), get each other's posts in the home stream, reply (an item with `mention` 1 and the notification `ap_mention`), like, boost, and quote (FEP-044f with the automatic approval of a document) with the same tasks, activities, and rules as with another server. The sidecar reads objects of this server in a thread fetch, an opinion fetch, and the parent chain of a timeline event.

Tests: `tests/test_local_federation.py` with `sidecar/fedify/e2e/local_federation_e2e.ts` (one Claire process and its real sidecar code with the loopback: follow, a note in the home stream, a reply with its notification, like, boost, a reply and a like from the 의견 tab, the opinion fetch of a local reply and its hide, and a quote), `sidecar/fedify/tests/loopback_test.ts`.

## 3. Actor Rule

An account is a federation actor only when all these conditions are true:

1. The account status is `active`.
2. The account has a USERNAME.

`profile_public` is not a condition of the actor ([`FEDERATION_GO_LIVE_DESIGN.md`](../design/FEDERATION_GO_LIVE_DESIGN.md) decisions GD5, GD7, and GD8, 2026-11-22). Every `active` account with a USERNAME is a federation actor (`_is_actor`), and existence-hiding rule `N1` is withdrawn (decision GD8): `/@{username}/...` resolves in network mode for every `active` account with a USERNAME regardless of `profile_public`, and active entries in `username_tombstones` always return `410 Gone`. Following Mastodon and Fedify defaults (decision GD7), `Person.discoverable` is `bool(accounts.profile_public)` and `manuallyApprovesFollowers` stays `false` (FD9). Under decision GD8, `profile_public` controls ONLY discovery (`Person.discoverable` and `/directory` directory inclusion) and search engine indexing (`noindex, nofollow` and `/sitemap.xml` exclusion); personal KB visibility (`knowledge_bases.is_public`), KB document publishing, notes, favourites, boosts, quotes, and Knowledge Federation participation work for every active actor regardless of `profile_public` (Section 3.1).

The server has no condition: federation has no switch (Section 7.1), and the rule is the same in the two server modes (`KNOWLEDGE_FEDERATION_DESIGN.md` Section 15 rule 5, KD2).

All other states give the same 404 on the internal API (`{"error": "not_found"}`) and on the public paths of the sidecar (`Not Found`, `text/plain`). This includes an unknown account, an account without a USERNAME, a suspended account, an account in deletion, a purged account that was never an actor, and a public ID that is not a positive decimal number of 19 digits or less without a leading zero. An account that was an actor at its purge gives 410 (Section 8.5).

### 3.1 Private-Profile Behaviour (`profile_public`)

Under Model 1, `profile_public` controls only discovery and search indexing: `Person.discoverable`, inclusion in the public directory (`/directory`), `noindex, nofollow` robots directives on `/@{username}/` HTML pages, and exclusion from `/sitemap.xml`. It does not gate ActivityPub actors, personal KB visibility (`knowledge_bases.is_public`), KB document publishing, quotes, or Knowledge Federation participation. The actor rule (`_is_actor` in `src/claire/api/federation_routes.py` and `actor_state` in `src/claire/api/accounts_routes/console_federation_panels.py`) and `knowledge_bases.is_public` apply independently.

| Function | Account with a private profile (`profile_public` 0) |
| :--- | :--- |
| **Discovery and search indexing (`profile_public` 0)** | |
| `Person.discoverable` and `GET /api/federation/status` (`discoverable`) | `false` (`true` when `profile_public` is 1); toggling `profile_public` enqueues `update_actor` (`Update(Person)`) without step-up authentication |
| Public directory (`/directory`) | Omitted (`GET /directory` lists only `active` accounts with `profile_public` 1, [`ACCOUNTS.md`](ACCOUNTS.md)) |
| Search engine indexing under `/@{username}/` and `/sitemap.xml` | In network mode, HTML responses under `/@{username}/` (`GET`/`HEAD /@{username}/` and HTML `GET /@{username}/kb`) emit `<meta name="robots" content="noindex, nofollow"/>` and `X-Robots-Tag: noindex, nofollow`, and `/sitemap.xml` excludes that account's personal KB |
| **Identity, personal KB visibility, and ActivityPub federation (independent of `profile_public`)** | |
| Identity resolution at `/@{username}/...` and username tombstones (`username_tombstones`) | `/@{username}/...` resolves in network mode for every `active` account with a USERNAME regardless of `profile_public` (rule `N1` withdrawn); active `username_tombstones` return `410 Gone` regardless of `profile_public` |
| Personal KB workspace at `/@{username}/` and `/kb/{number}/` | Gated solely by `knowledge_bases.is_public`: when `is_public` is 1 (or the caller is the owner), Claire renders the workspace (with `noindex, nofollow` when `profile_public` is 0 in network mode); when `is_public` is 0 and the caller is not the owner, `GET`/`HEAD /@{username}/` returns the HTTP 200 User Home profile page (`src/claire/api/templates/private_profile.html`) with `rel="alternate"`, `Link` header, `Cache-Control: no-store`, actor `summary`, public `Note` timeline, and always-public KB summary (`label`, counts, last ingestion date), while personal KB subpaths (`/@{username}/graph`, `/@{username}/documents`, and other subpaths) and `/kb/{number}/` return 404 |
| WebFinger, actor document (`Person` with `discoverable: false`, `manuallyApprovesFollowers: false`), keys, inbox, followers collection, following collection | Same as with `profile_public` 1 (only `discoverable` changes) |
| Inbound `Follow` from another server, follow of a remote actor, remote timeline, mentions, notifications, thread fetch, automatic notice for a non-public message | Same as with `profile_public` 1 (auto-accepted `Accept(Follow)`) |
| `Update(Person)` after a change of display name, USERNAME, or `profile_public` (`discoverable`), and `Delete(Person)` at a purge | Enqueued and sent |
| Own `Note`s (`POST`, `PATCH`, `DELETE /api/federation/notes*`), favourites (`Like`/`Undo`), boosts (`Announce`/`Undo`), own `Note`s at `/ap/objects/{id}` and `outbox`, inbound reactions and quotes on own `Note`s | Same as with `profile_public` 1 (`409 not_actor` only; `lease_interaction_tasks` leases all `INTERACTION_KINDS`) |
| Published KB documents (`POST /api/federation/publish`, `POST /api/federation/withdraw`, `Article` at `/ap/objects/{id}` and `outbox`, `create`/`update`/`delete` outbox tasks, inbound `Like`/`Announce`/`Undo`/`QuoteRequest`, `PATCH /api/federation/quotes/{quote_id}`) | Same as with `profile_public` 1 — gated only by active actor status and KB `knowledge_bases.is_public` + `not document.hidden` (`profile_public` is not a gate) |
| Shared KB member views (`/kb/{kb}/members`, `/kb/{kb}/membership`, `/kb/{kb}/members/{account}`), contributor credit (`attributedTo`), network-mode root-page recent activity (`recent.py`), Knowledge Federation `Offer` (`offers.send`, `auto_contribution.remote_state`, `/api/auto-rule/dry-run`) | Same as with `profile_public` 1 — active accounts with a USERNAME include `username`, credit, and remote offers regardless of `profile_public` ([`KNOWLEDGE_FEDERATION.md`](KNOWLEDGE_FEDERATION.md) Sections 12.2, 13.4, 15.4, and 16.1) |

- Toggling `profile_public` enqueues `update_actor` (`Update(Person)` with the updated `discoverable` boolean); it sends no `Delete` for published KB `Article`s and holds no KB outbox tasks (personal KB privacy triggers follow `knowledge_bases.is_public`, Section 8.5).
- The actor document has `url` `{origin}/@{username}/`. In network mode, `/@{username}/` resolves for every `active` account with a USERNAME regardless of `profile_public`: if the personal KB has `is_public` 1 (or the caller is the owner), Claire renders the workspace (adding `noindex, nofollow` when `profile_public` is 0); if `is_public` is 0 and the caller is not the owner, `GET`/`HEAD /@{username}/` returns the HTTP 200 basic profile card (`src/claire/api/templates/private_profile.html`) with `rel="alternate"` and the `Link` header while personal KB subpaths return 404 (Section 8.2). Active entries in `username_tombstones` return `410 Gone` regardless of `profile_public`.

The actor ID contains `accounts.public_id`, not the USERNAME: `{origin}/ap/actors/{public_id}`. `{origin}` is the canonical web origin that Claire supplies in `config` (`WebRuntimeConfig.public_origin`, from `CLAIRE_FQDN` / `--fqdn`), passed to Fedify `createFederation` as `origin.webOrigin`. The ActivityPub handle and WebFinger domain is `handle_host` (`WebRuntimeConfig.handle_host`, from `CLAIRE_SITE_DOMAIN` / `--site-domain` when set, otherwise `WebRuntimeConfig.expected_authority`), passed to Fedify as `origin.handleHost`. The sidecar does not read the request `Host` header to make a URL.

## 4. Public Paths of the Sidecar

The paths are the same in the two server modes. No server state makes them 404.

| Method | Path | Answer |
| :--- | :--- | :--- |
| `GET` | `/.well-known/webfinger?resource=acct:{username}@{handle_host}` | JRD. Lookup ignores ASCII letter case on `{username}` and maps `/@{username}` profile URL aliases via `mapAlias`. `subject` is the requested resource, the `self` link (type `application/activity+json`) is `{origin}/ap/actors/{public_id}`, `http://webfinger.net/rel/profile-page` uses `{origin}/@{accounts.username}/`, and `setWebFingerLinksDispatcher` in `sidecar/fedify/src/actors.ts` (`FN6`, implementing [`USER_HOME_ACTIVITYPUB_DESIGN.md`](../design/USER_HOME_ACTIVITYPUB_DESIGN.md) §5.8 rule 7) publishes FEP-3b86 Activity Intents plus OStatus subscribe links. |
| `GET` | `/.well-known/nodeinfo` | Link to `{origin}/nodeinfo/2.1` |
| `GET` | `/nodeinfo/2.1` | `software.name` `claire-bible`, `software.version`, `protocols` `["activitypub"]`, `openRegistrations` `false`, `usage.users.total` = number of federation actors, `localPosts` and `localComments` from `/config` |
| `GET` | `/ap/actors/{public_id}` | Actor document of type `Person` |
| `GET` | `/ap/actors/server` | Server actor of type `Application` |
| `POST` | `/ap/actors/{public_id}/inbox` | Personal inbox (Section 4.3) |
| `POST` | `/ap/inbox` | Shared inbox (Section 4.3) |
| `GET` | `/ap/actors/{public_id}/followers` | `OrderedCollection` with `totalItems` only for anonymous requests, or origin-filtered followers when signed `?base-url=` matches `getSignedKeyOwner()` origin (FEP-8fcf sync) |
| `GET` | `/ap/actors/{public_id}/following` | `OrderedCollection` with `totalItems` only (Section 17) |
| `GET` | `/ap/actors/{public_id}/outbox` | `OrderedCollection` of public objects (published KB `Article`s whose personal KB is public and own `Note`s, for all actors regardless of `profile_public`), in pages with `last` cursor (Section 4.4) |
| `GET` | `/ap/actors/{public_id}/featured` | `OrderedCollection` of pinned notes and featured public KB documents (`setFeaturedDispatcher`) |
| `GET` | `/ap/actors/{public_id}/tags` | `OrderedCollection` of `#tag` `Hashtag` objects linking to public `/tags/{tag}` pages (`setFeaturedTagsDispatcher`) |
| `GET` | `/ap/objects/{object_public_id}` | Published KB object of type `Article` (while the personal KB is public and the document is not hidden) or own `Note` (for all actors), or 410 with a `Tombstone` (Section 4.4, Section 25) |
| `GET` | `/ap/quote-authorizations/{id}` | Quote authorization, or 410 after a revoke (Section 26) |
| `GET` | `/ap/kb`, `/ap/themes` | Collections of shared knowledge for a request that a server actor signed; 404 for each other request ([`KNOWLEDGE_FEDERATION.md`](KNOWLEDGE_FEDERATION.md) Sections 10.6 and 11.2) |
| `POST` | `/ap/kb/{number}/inbox` | Inbox of a knowledge base actor: only an activity of the knowledge federation ([`KNOWLEDGE_FEDERATION.md`](KNOWLEDGE_FEDERATION.md) Section 10.6) |

Rules of the sidecar (`sidecar/fedify/src/sidecar.ts`):

- The sidecar accepts only these paths: exact `/.well-known/webfinger`, exact `/.well-known/nodeinfo`, exact `/nodeinfo/2.1`, and paths below `/ap/`. `/nodeinfo/2.0` returns 404.
- The sidecar removes these request headers before Fedify gets the request: `Cookie`, `Authorization`, `Forwarded`, `X-Forwarded-For`, `X-Forwarded-Host`, `X-Forwarded-Proto`, `X-Forwarded-Port`. A response has no `Set-Cookie` header.
- An actor request with an `Accept` header that does not permit an ActivityPub format gets 406.
- If the internal API is not available, the answer is 503 with `Retry-After: 5`. The sidecar does not give a 404 or an old answer in this condition.
- The sidecar caches the `config` answer for 5 seconds. Thus a change of the mode has an effect on NodeInfo after 5 seconds at most. An actor path stops immediately, because Claire refuses the actor record.

### 4.1 Actor Document (`Person`)

| Property | Value |
| :--- | :--- |
| `id` | `{origin}/ap/actors/{public_id}` |
| `type` | `Person` |
| `preferredUsername` | `accounts.username` (preserves stored display case) |
| `name` | `accounts.display_name` |
| `summary` | Escaped `accounts.summary` wrapped in `<p>...</p>` when non-empty (plain text, max 500 characters; omitted when empty, contract 1.16) |
| `url` | `{origin}/@{accounts.username}/` |
| `inbox` | `{origin}/ap/actors/{public_id}/inbox` |
| `endpoints.sharedInbox` | `{origin}/ap/inbox` |
| `publicKey` | RSA 2048 public key. The key ID is `{actor ID}#main-key`. `owner` is the actor ID of the document: for a portable actor the Compatible Identifier, not the `ap+ef61` IRI that `getActorKeyPairs` of Fedify gives (`buildPerson` in `sidecar/fedify/src/actors.ts`). Mastodon accepts a key only when its owner is the URI of the actor document; with the `ap+ef61` owner it refused each signature of a portable actor (401 "Public key not found" on deliveries and on signed reads, so a follow stayed "requested"; measured with Mastodon 5.0.1, 2026-12-11) |
| `assertionMethod` | Multikey entries for the keys of the actor, with the Ed25519 key. `controller` is the actor ID of the document, as `owner` |
| `published` | `accounts.activated_at`. The sidecar sets no value when the account has no activation time. |
| `discoverable` | `bool(accounts.profile_public)` (`true` when `profile_public` is 1, `false` when 0; Mastodon default, decision GD7, contract 1.15) |
| `manuallyApprovesFollowers` | `false` |

- `outbox` is `{actor ID}/outbox`, `followers` is `{actor ID}/followers`, `following` is `{actor ID}/following`, `featured` is `{actor ID}/featured`, and `featuredTags` is `{actor ID}/tags` (`buildPerson` in `sidecar/fedify/src/actors.ts`).
- The document has no `icon` property; `summary` is emitted only when `accounts.summary` is non-empty.
- The document has no email address, no external identity value, no server role, and no internal `accounts.id`.

### 4.2 Server Actor

- Path `/ap/actors/server`, type `Application`, `preferredUsername` `claire`, `name` = `handle_host`, `manuallyApprovesFollowers` `true`.
- The WebFinger handle is `acct:claire@{handle_host}` (WebFinger lookup is case-insensitive). `claire` is in `RESERVED_USERNAMES`, so no account can have this USERNAME.
- The server actor has its own key pairs (`actor_keys.account_id` 0).
- Claire has no actor record for `server`: `GET /internal/federation/v1/actors/server` returns 404. The sidecar makes the document from `config` and the keys.

### 4.3 Inboxes and the Followers Collection (Unit FP2-3)

Answer of an inbox path, in this sequence:

| Condition | Answer |
| :--- | :--- |
| The method is not `POST` | 405 with `Allow: POST` |
| The internal API is not available | 503 with `Retry-After: 5` |
| The body is larger than `limits.inbox_body_bytes` of `config` (1048576) | 413. The sidecar stops the read at the limit. |
| The account of a personal inbox is not an actor | 404 |
| Fedify cannot verify the signature | 401 |
| The host of the `actor` of the activity is a blocked domain | 403. This answer comes only after a valid signature. |
| All other conditions | 202 |

- Fedify verifies the activity (HTTP Signatures, Linked Data Signatures, or Object Integrity Proofs) and fetches the key of the remote actor. That fetch is signed: with the key of the recipient for a personal inbox, and with the key of the server actor for the shared inbox.
- The key fetch has the address check of Fedify (`validatePublicUrl`) while `allow_private_addresses` is off (Section 11). If the DNS of the server gives a private address for the name of another server (split-horizon DNS), each key fetch of that server is refused, and each signed request of that server gets 401. Fedify writes only `ERROR [fedify.utils.docloader] Disallowed private URL: {key URL}` (since TL3), without the address that the DNS gave. Thus, for each 401 on an inbox path, the sidecar does the same check on the key ID of the request (`sidecar/fedify/src/key_address.ts`). When the check refuses it, the sidecar writes one `WARNING` line with the key host and the refusal (for example `Invalid or private address: 192.168.153.23`), at most one time per hour for each host. A failed DNS lookup gives no line. The operator requirement is in [`EXTERNAL_ACCESS.md`](EXTERNAL_ACCESS.md). On 2026-12-02 this was found as the probable cause of the 401 answers to the Mastodon 5.0.0-rc.3 server netsphere.one: the DNS of the LAN of claire.bible gives `192.168.153.23` for its name (public DNS gives Cloudflare addresses). With that DNS, a computer of the same LAN refuses the key of netsphere.one in the sidecar code with this warning; the production host is not checked.
- The signature forms of Mastodon 5.0.0-rc.3 verify through the request path of production (TLS at the external reverse proxy, plain HTTP from `edge`, the `Host` of the request): draft-cavage with `rsa-sha256` over `host date content-type digest (request-target)`, and the second knock with RFC 9421 over `@method @target-uri content-digest` (`sidecar/fedify/tests/mastodon_signature_test.ts`).
- With the queue of `data/fedify/fedify.db`, Fedify gives 202 and then runs the listener from the inbox queue. If the listener fails (for example, the internal API is not available), Fedify tries again. The sidecar never accepts an activity on behalf of Claire.
- One listener gets all activity types. It makes the event of Section 5.7 and sends it to `POST /inbox-events`. Claire decides: the sidecar has no list of the v1 types.
- Event fields: `object_type` has a value only for an `Undo` (the type of the activity that is undone). `recipient_public_id` is null for the shared inbox and for the inbox of the server actor. `verified_by` names the strongest mechanism that the activity has (`proof`, then `signature`, then the HTTP signature); the sidecar cannot see which mechanism Fedify used.
- `accepted` with `reply` `accept` for a `Follow`: the sidecar sends `Accept` to the inbox of the remote actor, signed with the key of the actor that was followed. The `Accept` ID is `{actor ID}#accepts/{hash of the Follow ID}`. The object is the `Follow` with IDs only.
- `rejected` for a `Follow`: the sidecar sends `Reject` only for the reason `recipient_mismatch` and only when the actor that was followed has a key. For the other reasons there is no key to sign with (the account is not an actor), or a delivery is not permitted (blocked domain, address that is not permitted).
- The sidecar drops an activity without a call to Claire when: the actor host is blocked; the activity has no ID or no actor; or the document of the remote actor has no inbox or cannot be read. A `Delete` of an actor whose document is gone is in this group.
- Blocked domains: the sidecar keeps the lists of `/server-rules` in memory and reads them again when `server_rules_etag` in `config` changes (`config` stays 5 seconds in memory). A domain of `suspended` is a blocked domain; the subdomain rule is the same as in Claire (Section 5.6). Claire makes the final check for each event (Section 29).
- Fedify does not run the listener two times for the same activity ID in the same inbox. Thus a `Follow` that comes again with the same ID gets no second `Accept`.
- Counters: `Sidecar.counters` has the number of activities by result (`accepted`, `rejected`, `ignored`, `blocked`, `dropped`) since the start of the process. The sidecar writes one log line for each result that is not `accepted`. The counters do not go to Claire.
- Followers collection: a public read gets `totalItems` from Claire and an empty item list. The delivery code (Section 4.4) reads all pages of `/actors/{public_id}/followers` through `Sidecar.followerRecipients`.

### 4.4 Publishing: Task Poller, Objects, and the Outbox Collection (Unit FP3-3)

**Task poller.** `sidecar/fedify/src/main.ts` calls `Sidecar.processOutboxTasks` each 5 seconds and immediately when Claire calls the HMAC-signed `POST /internal/wake` endpoint after committing an outbound task (concurrent wake signals coalesce into one follow-up pass). One call takes 10 tasks at most from `GET /outbox-tasks`. When a call gets 10 tasks, the next call follows immediately. Only one poll runs at a time.

| Task | Activity | Activity ID |
| :--- | :--- | :--- |
| `create` | `Create` with the `Article` | `{object ID}#create` |
| `update` | `Update` with the `Article`. A withdraw (Section 7.6) and the publish after it are such tasks: the `Article` then has the record of a withdrawn object (below), or the content of the document again. | `{object ID}#updates/{updated_at in milliseconds}` |
| `delete` | `Delete` with a `Tombstone` that has the object ID. Only a privacy trigger makes this task (Section 8.5). | `{object ID}#delete` |
| `update_actor` | `Update` with the actor document (`Person`) | `{actor ID}#updates/{updated_at in milliseconds}` |
| `delete_actor` | `Delete` with the actor ID as the object | `{actor ID}#delete` |

- The object ID is `{origin}/ap/objects/{object_public_id}`. The activity IDs have no random part and no task number. Thus a second handoff of the same task makes the same activity, and a remote server that has the activity makes no second object.
- For `create` and `update` the sidecar reads `/objects/{id}`. For `delete` it reads nothing.
- `Article` fields: `id`, `attributedTo` (the actor ID), `name` with `nameMap` (when `name_language` is known; W3C ActivityStreams 2.0), `summary` with `summaryMap` (when `summary` and `content_language` are present), `content` with `contentMap` (when `content_language` is known), `url`, `published`, `updated`, `to` (the public collection), and `cc` (the followers collection of the actor). Per `FD8`, published documents (`Article`) emit no hashtags (`tags` is omitted from `ObjectRecord` and `tag` is omitted from `Article`). `name` is the first line of the post: the title of the rendition body (the level-0 heading `= Title` before other content, as plain text; `document_renditions.published_title`), else the title of the document ([`PUBLISH_VIEW_AND_PREVIEW_DESIGN.md`](../design/PUBLISH_VIEW_AND_PREVIEW_DESIGN.md)). `summary` (contract 1.25, PV2) is the abstract as HTML: the summary of the latest extraction in paragraphs (`federation_routes.published_abstract_paragraphs`: a blank line, also one with only spaces, separates paragraphs; in a paragraph, runs of spaces become one space and a single line break stays), at most 500 visible characters, cut at a word end with "…" in the paragraph where the limit falls, with no later paragraphs; each paragraph has `&`, `<`, and `>` escaped and is in `<p>…</p>`, and a single line break is `<br>` (`published_abstract_html`). A document without a summary has no `summary`. Mastodon shows the `summary` of an `Article` under its title, and does not use `content` (it converts `Article` to a title, the summary, and the `url` link). `content` has the same abstract paragraphs (else the first line as one paragraph) and then a paragraph with the link to the share page. `federation_routes.published_object_text` makes `name`, `summary` (HTML), and `content` for the object path, the local timeline items, and the opinions view, so that the `summary` they store is the `summary` that the delivery sends. The body of the document is never in the object (RD21, [`FEDERATION_REMOTE_READING_DESIGN.md`](../design/FEDERATION_REMOTE_READING_DESIGN.md) Section 5.5). A document without a valid share has no link.
- **Article languages** (contract 1.27):
  - `name_language`: `"ko"` when `name` comes from a rendition body heading (`= Title`, because `src/claire/extract/rendition_templates.py` always builds Korean AsciiDoc bodies); otherwise the normalized BCP 47 tag from `documents.lang` or `documents.meta["lang"]` (`notes.normalize_language`), or `null` when absent or invalid.
  - `content_language`: `"ko"` when an extraction summary exists (because Claire's extraction prompts always generate Korean summaries); otherwise equal to `name_language` (when `content` falls back to `name` plus the permalink).
- **Record of a withdrawn object** (`federation_objects.withdrawn_at` is not NULL; [`PUBLISH_VIEW_AND_PREVIEW_DESIGN.md`](../design/PUBLISH_VIEW_AND_PREVIEW_DESIGN.md)). The object exists and Claire gives its record, also for each of its rendition objects, with these values: `name` is the catalog key `federation.withdrawn.name` ("발행을 취소했습니다", "Publication withdrawn") in the locale of the account, else the server locale (`CLAIRE_LANG`), else English (the rule of Section 22.5 rule 4); `name_language` is that resolved locale (`"ko"` or `"en"`); `summary` is `federation_routes.WITHDRAWN_MASK_HTML`, one paragraph of mask characters (`<p>▒▒▒▒▒▒▒▒▒▒▒▒ ▒▒▒▒▒▒▒ ▒▒▒▒▒▒▒▒▒▒<br>▒▒▒▒▒ ▒▒▒▒▒▒▒▒ ▒▒▒▒▒▒</p>`); `content` is the same paragraph and then the link paragraph to the permalink; `content_language` is `null` (mask characters have no natural language); `url` (the permalink) and `published_at` do not change; `updated_at` is the time of the withdraw; `body_hash`, `source_key`, and `source_id_version` are null; the counters (`likes`, `shares`, the +1 counts), `rendition_of`, `template`, and `template_version` do not change. No part of the document is in the record. `withdrawn_object_text` makes the text, and `published_object_text` gives it to the object path, the local timeline items, and the opinions view.
- Recipients: all followers of the actor (`Sidecar.deliveryRecipients`). A follower whose actor, inbox, or shared inbox is on a blocked domain gets no delivery. A follower whose inbox or shared inbox host is `unavailable` gets no delivery (contract 1.29, Section 29.4). A shared inbox gets one delivery for all its followers.
- The sidecar gives the activity to Fedify (`sendActivity`), signed with the key of the actor, and then sends the acknowledgement `handed_off`. With the queue of `data/fedify/fedify.db`, Fedify delivers from the queue and tries again after a failure. The ordering key of the queue is the object ID: the activities of one object go to a remote server in sequence.
- An actor without followers that can get a delivery: the task is `handed_off` and nothing is sent.
- For `update_actor` the sidecar reads the actor record. For `delete_actor` it reads the keys and the followers that Claire gives for a purged actor while the task waits (Section 8.5). The ordering key of the two actor tasks is the actor ID.
- `rejected` for an actor task: `not_an_actor` (`update_actor` of an account that is not an actor now: it is not `active`, or it is purged), `no_actor_key` (`delete_actor` of an actor that has no key: no remote server has a key to verify with).
- `rejected` with an error code, and no delivery: `object_gone` (a privacy trigger removed the object before the handoff: its `delete` task follows), `object_not_found` (Claire does not show the object, for example the theme is private now), `actor_mismatch` (the object is of a different actor).
- An error in one task (the internal API or the followers are not available, the actor has no key) gives no acknowledgement for that task and does not stop the other tasks. Claire gives the task again after its lease.
- Counters: `Sidecar.outboxCounters` has the number of tasks by result (`handed_off`, `rejected`, `failed`, `skipped`) since the start of the process. The counters do not go to Claire.

**Object path.** `GET /ap/objects/{object_public_id}`:

| Condition | Answer |
| :--- | :--- |
| Claire gives the record | 200 with the `Article`, the same form as in the delivery |
| Claire gives 410 | 410 with a native Fedify `Tombstone` (`formerType` is JSON-LD CURIE `as:Article` or `as:Note`, with `deleted` and ActivityStreams `id`) and `application/activity+json` content type |
| All other conditions | 404, the same body as for all 404 answers |
| The `Accept` header does not permit an ActivityPub format | 303 to the `url` of the object (its permalink, [`PERMALINKS.md`](PERMALINKS.md)) with `Vary: Accept`, for a published document and for a note that has a `url`; 406 for each other case (a deleted object, an object that Claire does not show) |

**Outbox collection.** `GET /ap/actors/{public_id}/outbox` gives `totalItems` and the link `first`. A page (`?cursor=`) has 20 items at most, newest first, and the link `next` when Claire has more objects. An item is `Create` with the activity ID of the table above, `actor`, `published`, `to`, `cc`, and the object ID as `object`. An item does not have the `Article` or `Note`: a reader gets it from the object path. For published KB documents, the collection has only objects of KBs that are public now (`knowledge_bases.is_public` 1) regardless of `profile_public`, together with own notes (Section 3.1, Section 25.1). A withdrawn object is not in the collection (`list_objects` and `count_objects` leave it out). An account that is not an actor, and the server actor, get 404.

### 4.5 Collections of an Own Object: `replies`, `likes`, `shares` (Phase E6)

Design: [`DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md`](../design/DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md) Section 5.11 A. Code: `src/claire/federation/object_collections.py` (builders), `src/claire/api/federation_collection_routes.py` (internal route), `sidecar/fedify/src/object_collections.ts`. Contract: 1.19. Data: `client.db` version 10 (two indexes).

Purpose: a server that crawls reply trees (Mastodon 4.5 and later reads the `replies` collection of each post) gets the thread of a Claire object, also the replies that did not reach that server. The forms follow Mastodon.

- **Object.** Each published document (`Article`) and each own note (`Note`) has `replies` (the address `{object ID}/replies`), and `likes` and `shares` as `{"id", "type": "OrderedCollection", "totalItems"}`: the numbers of `Like` and `Announce` that the object got (`federation_object_reactions`). The form is the same in a delivery and at the object path.
- **Paths.** `GET` and `HEAD` of `/ap/objects/{id}/replies`, `/ap/objects/{id}/likes`, and `/ap/objects/{id}/shares`. Fedify `setOrderedCollectionDispatcher` serves them from structured Claire data (`StructuredObjectCollectionResponse`), with the content type `application/activity+json` and no signature required. An object that is not public now gives 404, also a retracted object. A withdrawn object (Section 7.6) is not gone: its collections answer as before.
- **`replies`.** An `OrderedCollection` with `totalItems` and `?cursor=` pagination (20 items per page, starting from `cursor=0`, ordered with own replies first and then other replies). Invalid cursors return 404 from the sidecar.
- **Which replies.** The public replies that this server knows: the notes of the accounts of this server whose reply target is the object (not deleted, and the account is an actor now), and the received posts whose reply target is the object (`federation_timeline_items`; each post one time, also when more than one account has it). A post on a blocked domain, or with an address that is not a permitted remote address, is not listed. An item is the address of the reply only.
- **`likes` and `shares`.** `totalItems` only, no items: who liked or boosted is not public.
- **Not in this phase.** Replies that this server did not get: since phase E7a, the list has also the fetched opinions that reply to the object, and no hidden opinion (Section 4.7). The control that hides an opinion (phase E7c) and a `context` collection are not done.

Tests: `tests/test_federation_object_collections.py` (contract fixtures `object_collection_*.json`, the list rules, the refusals, the pages), `sidecar/fedify/tests/outbox_test.ts` and `internal_api_test.ts` (the properties of the object and the paths), `sidecar/fedify/e2e/publish_e2e.ts` run by `tests/test_fedify_sidecar.py` (a real Claire process and the sidecar).

### 4.6 Rendition Objects (Phase E4b)

Design: [`DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md`](../design/DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md) Section 5.5. Code: `src/claire/store/federation.py` (`RenditionObject`, `sync_rendition_objects`, `owning_object`, `rendition_objects_of`), `src/claire/api/federation_routes.py` (`published_object`), `src/claire/api/federation_collection_routes.py` (`renditions`, `rendition_body`), `sidecar/fedify/src/renditions.ts`. Contract: 1.20. Data: `claire.db` version 52.

- **Objects.** The object of a published document is also its 대표 정리본 (template `standard`). Each other rendition of a published document (`concise`, `academic`) has one row in `federation_rendition_objects` with its own number in the number space of `/ap/objects/{public_id}` (`is_taken` checks the document objects and the tombstones). `sync_rendition_objects` makes the rows match the renditions: at each publication (`publish_document`), and when `document_renditions.store_additional` or `delete_additional` changes a rendition. A deleted rendition and each rendition of a retracted document (`retract_object`) get a tombstone (410). No rendition sends an outbox task (Section 5.4 rule 2: pull first). While the document object is withdrawn (PV7), `sync_rendition_objects` changes nothing: the rendition objects stay, each with the record of a withdrawn object (Section 4.4), and the next publish makes them match the renditions again.
- **Object record.** `GET /objects/{public_id}` gives the record of a document object or of a rendition object. New fields: `rendition_of` (the number of the document object; `null` for a document object), `template`, `template_version` (`null` for a body without a rendition row), `body_hash` (SHA-256 of the AsciiDoc body), `source_key`, `source_id_version` (`null` without a source key). A rendition object has the `url` and the content link of its sub-path `/silvercord/{token}/renditions/{template}`, and is public with its document object.
- **The object at its ID.** The sidecar adds the `claire:` fields to the `Article` of the object dispatcher (`withRenditionFields`) with the context `https://w3id.org/claire-bible/ns/v2` (a local document of the loaders): `claire:renditions` (`{id}/renditions`) on a document object, `claire:renditionOf` on a rendition object, `claire:template`, `claire:templateVersion`, `claire:body` (`{id}/body`) and `claire:bodyHash` with a body, and `claire:sourceKey` with `claire:sourceIdVersion` with a source key. Fedify gives a dispatched object without compaction, so the fields stay. A delivered `Create` or `Update` has none of them: Fedify compacts each activity and drops the terms that it does not know.
- **`claire:renditions`.** `GET /ap/objects/{id}/renditions` (the internal collection route with the name `renditions`): an `OrderedCollection` without pages, the document object first, then the rendition objects in the template order. A rendition object has no such collection (404). The collection of a withdrawn object has no item.
- **Body.** `GET /ap/objects/{id}/body`: the sidecar verifies the HTTP signature (`#requestSigner`) and gives the signer to `GET /objects/{public_id}/body?signer=...`. Claire answers only the server actor of another server that is not blocked (`knowledge.access.collection_access`, KS1); each refusal, also a request without a valid signature, is the same 404. The answer is a `claire:RenditionBody` with the compiled HTML (`nh3`) in `content`, the AsciiDoc text in `source` (`text/asciidoc`), and `claire:bodyHash`; `Cache-Control: private, no-store`. The readers are not recorded yet (phase E5). A withdrawn object and its rendition objects have no body: 404, and the object at its ID has no `claire:body`, `claire:bodyHash`, and `claire:sourceKey`.
- **Source index (phase E5a, contract 1.21).** `GET /ap/sources/{sourceKey}` (64 lowercase hexadecimal characters): the sidecar verifies the HTTP signature and gives the signer to `GET /sources/{source_key}?signer=...`. Claire answers only the server actor of another server that is not blocked (KS1); each refusal is the same 404. The answer is an `OrderedCollection` of the published objects of the documents with this source key (at most 50 documents, the newest publications first), each document object followed by its rendition objects, with the context of version 2. A withdrawn object and its rendition objects are not in the index.
- **Body readers and the delete list (phase E5a, `claire.db` version 53).** Each answer of the body route records the server actor in `federation_body_readers` (`record_body_reader`). When a rendition object or a document object is gone (`sync_rendition_objects`, `retract_object`), or when its document object is withdrawn (`withdraw_object`: the body is not offered from then), its rows get `gone_at`, the template, and the account. `knowledge.outbox.sync` then puts one `Delete` (`vocabulary.build_delete_rendition`: a `Tombstone` with `formerType` `Article` and `claire:template`, the context of version 2) in `kf_outbox` for these server actors only, signed by the account actor (`account:{public_id}`), and removes the rows. An account that is not an actor sends nothing. The receiving server routes the activity to its knowledge inbox (the sidecar takes the context of version 2 as a Claire context); the handler `delete_rendition` changes nothing until the cache of phase E5b.
- **Renditions of other servers (phase E5b, `claire.db` version 54).** Code: `src/claire/federation/remote_renditions.py`. The Silvercord page of a document with a source key calls `request_set`: each Claire server among the known servers (`known_servers.claire_servers`, Section 29.1) and each server of a cached rendition of the key (at most 20, not this server, not a blocked domain) gets one read `rendition_index` of `{server}/ap/sources/{key}` when its last answer (`remote_rendition_indexes`, also a refusal) is older than 24 hours. The reads are rows of `kf_remote_reads` ([KNOWLEDGE_FEDERATION.md](KNOWLEDGE_FEDERATION.md)): the sidecar does each one as a GET that the server actor signs and gives the JSON as it came (`knowledge.remote_documents.record_result` gives the kinds `rendition_*` to this module). The index answer makes one `rendition_object` read for each listed address on that server (at most 60) and removes the copies that it does not list. The object answer must have its own address, the type `Article`, the asked source key, a template of the set, and a body address, an account, and a document object on the same server; else it is not stored. A new `claire:bodyHash` makes a `rendition_body` read; the body is stored only when the SHA-256 of its AsciiDoc text is the hash of the object, and its HTML goes through `nh3` again. A `rendition_actor` read gives the handle and the name of the account. `renditions_of` gives the copies that can be shown: with the body of the current hash, inside the lifetime of 24 hours, not on a blocked domain, in the template order and the newest first. A 404 or 410 of an object or body address removes the copy; the handler `delete_rendition` removes it when the actor of the `Delete` is the account of the copy (else `not_own_object`). The lease of the read queue deletes copies that no request refreshed for 7 days. Tests: `tests/test_remote_renditions.py`; `tests/test_renditions_exchange.py` with `sidecar/fedify/e2e/renditions_exchange_e2e.ts` runs two Claire processes (`https://a.claire.test`, `https://b.claire.test`) and their real sidecars, with the network between the two sidecars in the Deno process: B reads the source index, the objects, the bodies, and the account of A with signed requests; a +1 of an account of B reaches the inbox of A and A counts it; the retraction on A sends one `Delete` for each object to the server actor of B only, and B removes its copies.
- **+1 at the origin (phase E9a, `claire.db` version 55, contract 1.22).** Code: `src/claire/store/plus_ones.py`, the handlers `plus_one` and `undo_plus_one` of `knowledge.handlers`. A +1 is the activity `["Activity", "claire:PlusOne"]` of an account actor of another Claire server with the context of version 2 (`vocabulary.build_plus_one`): `object` is the rendition object, and each recipient is on the server of the object. It comes through the knowledge inbox and the inbox journal as each Claire activity. The handler stores one row for each actor and object in `rendition_plus_ones`; a second +1 of the same actor changes nothing. Refusals: `not_a_rendition` (the object is not an own published rendition object, or it is withdrawn; a document object is its 대표 정리본) and `rate_limited` (600 stored marks of the domain of the actor in the last hour). `Undo` with the mark embedded removes the row of its actor. The object record has `plus_ones`, `plus_one_servers`, and `plus_one_score`; the score counts at most 1,000 marks for one server (`plus_ones.SERVER_LIMIT`). The sidecar writes `claire:plusOnes` (`{id}/plus-ones`, `totalItems`, `claire:servers`, `claire:score`) on the object at its ID, and `GET /ap/objects/{id}/plus-ones` gives the same counts (the collection name `plus-ones`; a note has none). Who gave a +1 is not public. A gone object loses its marks; a withdrawn object keeps them. No notification. Tests: `tests/test_plus_ones.py`, the fixtures `plus_one.json` and `undo_plus_one.json` of the vocabulary, `object_collection_plus_ones.json`.
- **+1 of the accounts of this server (phase E9b, `claire.db` version 56).** Code: `src/claire/federation/plus_one_marks.py`, `src/claire/api/accounts_routes/rendition_marks.py`. `POST /api/renditions/plus-one` (`owner`) with `{"token", "rendition", "on"}`: `token` is the address token of the document of the page, `rendition` a template or `remote:{key}`. The account must be a federation actor (409 `not_actor`). A rendition of this server needs its object (a published document that is public now; else 404 `rendition_not_found`; a new mark also gets 404 while the object is withdrawn, and the account can take its mark back): the mark is a row of `rendition_plus_ones` with the actor of the account, and no activity goes out. A cached rendition of another server: the mark is a row of `account_plus_ones`, and `build_plus_one` (a new activity address with the time for each mark) or `build_undo_plus_one` goes to `kf_outbox` for the account of the rendition, signed by the account actor (`account:{public_id}`). Refusals: 409 `own_rendition`, 429 `rate_limited` (60 marks of the account in the last hour, of the two kinds), 400 `blocked_domain`. The answer is `{"on", "score"}`. The reader side stores the counts of the origin from `claire:plusOnes` at each read of the object (`remote_renditions.plus_total`, `plus_score`) and shows them as they are; a mark of the account that is newer than the last read counts at once (`rendition_marks.remote_score`). The page data and the control: [PERMALINKS.md](PERMALINKS.md) §3. Account purge (Section 5.12 rule 14): `plus_one_marks.purge_account` deletes the marks of the account (`account_plus_ones` and its rows in `rendition_plus_ones`) and puts one `Undo` for each mark of a rendition of another server into the knowledge outbox. The server actor signs it (the keys of a purged account go with the purge; the journal of the receiver accepts a signer on the server of the actor of the activity); the actor of the activity stays the account actor. A purge with `skip_federated_delete` and a blocked domain send no `Undo`. Tests: `tests/test_plus_one_marks.py`, the phase `unplus` of `tests/test_renditions_exchange.py`.
- **Reactions of a rendition object (2026-11-26).** An inbound `Like` or `Announce` of a rendition object, and its `Undo`, change a row of `federation_object_reactions` with the number of the rendition object (design Section 5.6 rule 2); its document object gives the account and the access rules (`_reaction` in `federation_routes.py`). The record of the rendition object shows `likes` and `shares`. A quote of a rendition object and its collections work (`quoted_object` knows rendition objects). Test: `tests/test_federation_rendition_objects.py`.

Tests: `tests/test_federation_rendition_objects.py` (contract fixtures `object_rendition.json`, `object_collection_renditions.json`, `object_body.json`, `object_body_unsigned.json`, the refusals, the lifecycle), `sidecar/fedify/tests/internal_api_test.ts`, `sidecar/fedify/tests/knowledge_test.ts` (the signed body and the object fields), `sidecar/fedify/e2e/publish_e2e.ts` run by `tests/test_fedify_sidecar.py` (a real Claire process and the sidecar).

### 4.7 Opinions of a Published Object or Own Note (Phase E7a, User Home Threads)

Design: [`DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md`](../design/DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md) Section 5.11 B, C, and F; [`USER_HOME_THREADS_DESIGN.md`](../design/USER_HOME_THREADS_DESIGN.md) Section 3. Code: `src/claire/store/federation_opinions.py` (queue and rows), `src/claire/api/federation_opinion_routes.py` (internal routes), `src/claire/federation/opinions.py` (the JSON of the page and `own_post`), `permalink_opinions_route` and `home_thread_route` in `src/claire/api/server.py`, `sidecar/fedify/src/opinions.ts`, `walkPosts` and `walkAncestors` in `sidecar/fedify/src/context.ts`. Data: `client.db` version 11 (version 12 adds `attachments_json`; version 14 adds `'ancestor'` to `kind`). Contract: 1.23 (1.28 adds `OpinionTaskItem.ancestor_start` and `OpinionObject.role`).

Purpose: the 의견 tab of a published object and the thread view of an own post (User Home, Section 28.6) show the public replies and quote posts of the whole fediverse, not only the replies that reached this server. Every stored post obeys `RD11` (public or quiet-public only).

- **Trigger.** `GET /silvercord/{token}/opinions`, `GET /silvercord/{token}/renditions/{template}/opinions` ([`PERMALINKS.md`](PERMALINKS.md) Section 3.1c), and `GET /@{username}/posts/{post_id}/thread` (Section 28.6). A request starts a fetch when the object is older than 5 minutes and the last fetch is older than 15 minutes (`AGE_SECONDS`, `FETCH_INTERVAL_SECONDS`); anonymous visitors too, because the conditions are of the object. One object has one row in `federation_opinion_fetches`, so more visitors do not make more fetches. Since 2026-11-26 the view of a published document in `/syndication` asks too: when the owner opens it in the knowledge base view, the page sends `POST /api/federation/objects/{object_id}/opinions` one time for each document and page load (`opinion_actions.py`; scope `owner`, only an own document object, else 404 `object_not_found`; the answer is `{"refresh"}`).
- **Own-post lookup (`own_post`).** Since `USER_HOME_THREADS_DESIGN.md` (Unit U1), `opinions.own_post(conn, client, public_id)` resolves own published documents (`"document"`), rendition objects (`"rendition"`), and non-deleted own notes (`"note"`). `opinion_internal_routes` (`_start`, `_approved`, `_ancestor_start`), `purge_gone_objects`, `active_objects`, and `POST /api/federation/opinions/hide` all use `own_post` so own notes share the opinion fetch queue, 7-day daily refresh, purge cleanup, and moderation.
- **Queue.** `GET /opinion-tasks?limit=` (1 to 10, default 2) gives the fetches that wait, each with a lease of 300 seconds. A fetch that gets no last call comes again after its lease; after 3 leases it is `failed`. The sidecar asks each 5 seconds in the loop of the thread fetches (`main.ts`). When `fetch.own` is true and the target is a non-deleted own note with `in_reply_to_iri`, `OpinionTaskItem.ancestor_start` carries `note.in_reply_to_iri` (else `null`, contract 1.28).
- **Start set of an own object.** (Before RD30 the sidecar did not read its own origin; the start set stays.) `start`: the delivered replies (`federation_timeline_items` with the object as reply target) and the known reply opinions. `quotes`: the quoting objects of the approved stamps (FEP-044f) and the known quote opinions. Each list has addresses of other servers and, since RD30, of this server (replies of local accounts, which the sidecar reads through its loopback), 200 at most. For an object of another server, the two lists are empty and the sidecar walks from the object (no trigger uses this now).
- **Walk.** The server actor signs each request (the result is of the object, not of an account). For each start post, `walkPosts` reads the post from its origin and runs the strategies `context-auto` and `reply-tree` of `@fedify/backfill` 2.4.6, and merges the two results (Section 5.11 F). It reads each quote post without a walk: the replies of a quote post are not opinions of the object. Limits: 1000 posts, 16 levels under a start post, `3 × 1000 + 20` requests, and 120 seconds. When `task.own` is true and `task.ancestor_start` is not null, `walkAncestors` walks the `inReplyTo` parent chain starting from `task.ancestor_start` up to `Math.min(16, max_depth)` levels, fetching public posts only (`isPublic` check), verifying origin match, blocked domains, loop prevention, request count, and deadline. The posts go to Claire in `TimelineObject` form as `OpinionObject` items (`role: "opinion"` or `"ancestor"`, contract 1.28) with `POST /opinion-objects` (50 posts and 512 KiB at most in one call), with `gone` (the start and quote addresses that gave 404 or 410) in the first call and `done` in the last call. Backfill gets a second instance of each document: Fedify 2.4.6 keeps an empty value on an instance after a link that it cannot read (for example the reply target on this server), and the normal form then loses `inReplyTo`.
- **Store.** Claire applies the rules of a `Create` to each post (`object_refusal`: a permitted remote address, no blocked domain, the size limits). A post with `role == "opinion"` (or default) is an opinion when it replies to the object or to a reply opinion of the object (also one of the same call), or when it quotes the object (`quote`, or a quoting object of an approved stamp). A reply to a quote post is not stored. One object has 1000 opinions at most (`MAX_OPINIONS`). A post with `role == "ancestor"` is stored with `kind = 'ancestor'` and `parent_iri = str(obj.get("in_reply_to") or "")`: ancestors are not opinions, do not count toward `MAX_OPINIONS`, do not join the `replies` frontier, and are excluded from `opinions_of`, `count_visible_opinions`, the `replies` collection (Section 4.5), and the 의견 tab; `ancestors_of(conn, object_iri)` returns them for the User Home timeline and thread view. A row has the parent, `kind` (`reply`, `quote`, `ancestor`), `source` (`delivered`, `fetched`), the author profile, the HTML as it came, `language`, `summary`, `sensitive`, `published`, `updated`, `fetched_at`, `hidden_at`, and `hidden_by`. A gone address deletes its row; its replies move under the object.
- **Page JSON.** `{"published", "object", "opinions", "counts", "refresh"}`. Each opinion has `iri`, `parent`, `kind`, `local`, `origin_kind` (`"local"`, `"claire"` via `federation_known_servers` with `software_name = 'claire-bible'`, or `"remote"`), `author` (`iri`, `name`, `handle`), `url`, `summary`, `sensitive`, `language`, `published`, `text`: paragraphs of segments `{"text"}` and `{"text", "href"}` (`text_segments`; `href` only `http` or `https`), and `lead_mentions`: the mentions (`label`, `href`) at the start of the first paragraph, which `text` then does not have (Section 25.7). No markup of a remote server goes to the page. The replies of the accounts of this server (their notes) are in the list with `local: true`. `counts` has `replies`, `quotes`, `likes`, and `shares`. `refresh` is `{"id", "status": "running" | "finished" | "failed", "retry", "result_count"}` (the Async Refreshes of Mastodon; `retry` is 3 seconds while a fetch runs), or null before the first fetch. A document that is not published gives `{"published": false}`. The answer has `X-Robots-Tag: noindex, nofollow` and `Cache-Control: private, no-store`.
- **Page.** The 의견 tab of the Silvercord page shows the JSON since phase E7b ([`PERMALINKS.md`](PERMALINKS.md) Section 3.1c). The User Home thread view shows opinions and ancestors for own documents and own notes (Section 28.6).
- **Hide (phase E7c, own notes since 2026-12-03).** `POST /api/federation/opinions/hide` (`src/claire/api/accounts_routes/opinion_moderation.py`, scope `owner`) with `{"object", "opinion", "hidden"}` gives `{"hidden"}`. It resolves the object through `own_post`: only the author of the published document or own note and a server admin can use it; each other caller, an object that is not an own published document, rendition, or non-deleted note, and an opinion that the object does not have get 404 `opinion_not_found`. A hidden opinion is not in the page, the counts, and the `replies` collection. For the author and an admin the Silvercord opinions JSON and the User Home thread JSON have `moderation` (`{"url"}`) and the hidden opinions with `hidden` true; for each other reader `moderation` is null. The stamp of a quote stays valid.
- **Severity `limit` (Section 29.5).** The page JSON, the counts, and the app-origin frame route of one opinion of a document or note leave out an opinion of an author on a domain with a rule `limit` for a reader that does not follow the author (`src/claire/federation/moderation.py::limit_hides`).
- **Remote `Delete` (phase E7c).** A timeline event `Delete` whose actor is the author of an opinion deletes that opinion for each object (`delete_opinion`); its replies move under the object.
- **Gone objects and note deletion (phase E7c, own notes since 2026-12-03).** `src/claire/federation/opinion_scheduler.py` runs in the `api` process 2 minutes after the start and then each hour. Each run deletes the opinions, ancestors, and the fetch of each own object that is gone (`purge_gone_objects`: `own_post` returns `None`, so there is no published document, rendition object, or non-deleted own note with the number). A gone rendition, a privacy trigger (a private knowledge base, a purged document, Section 8.5), a deleted note, and an account purge all end in a gone object. `DELETE /api/federation/notes/{id}` (`src/claire/api/accounts_routes/federation_notes.py`) also calls `opinions_store.delete_for_object(client, object_iri)` in the same `client.db` transaction as `notes_store.delete_note`. A withdrawn object (PV7) is not gone: it has its row, so the run keeps its opinions, the opinions route and the `replies` collection give them, the fetch and the daily refresh continue, and inbound replies, likes, boosts, and quote requests are accepted as for a published object. Before the run, the routes give nothing for a gone object.
- **Daily refresh (phase E8).** One run each day (the time of the last refresh is `opinions_refreshed_at` in `client_meta` of `client.db`) asks for a fetch of each own object (`own_post` not `None`, including active own notes) that got a delivered reply (`federation_timeline_items.in_reply_to_iri`), a `Like` (`federation_object_reactions`), or a quote request (`federation_quote_authorizations`) in the last 7 days (`active_objects`, `daily_refresh`): the newest activity first, 200 objects at most, with the conditions of the trigger (an object older than 5 minutes, the last fetch older than 15 minutes). The sidecar takes these fetches from the same queue.
- **Formatted body (phase E7e, `client.db` version 12).** A row keeps the attachments of the post (`attachments_json`: `url`, `media_type`, `name`; only `http` and `https`, 16 at most). Each remote opinion of the page JSON has `attachments` (the number) and `frame_url`: `{opinions route}/{key}`, where `key` is the first 16 hexadecimal characters of the SHA-256 of the opinion address (`opinion_key`). The frame route gives `usercontent.remote_item_response` without a media source: the HTML through `sanitize_remote_html`, the attachments as links, no script and no resource, an opaque origin, `frame-ancestors 'self'`, `X-Frame-Options: SAMEORIGIN`, and `X-Robots-Tag: noindex, nofollow` ([`PERMALINKS.md`](PERMALINKS.md) Section 3.1c).
- **Actions (phase E7d).** `src/claire/api/accounts_routes/opinion_actions.py`, scope `owner`, an account that is an actor (else 409 `not_actor`). For such a reader the page JSON has `actions`: `item_url`, `notes_url`, `post` (false on a rendition page, which is not a post, and for the author), `liked` (the favourite of the item of the object), `states` (the favourite and the boost of the reader for each opinion that is already an item of its timeline), and `author_handle` (the handle of the author of the object, the first mention chip of a reply to the object; null for the author; since 2026-12-02, Section 25.7); for each other reader `actions` is null.
  - `POST /api/federation/opinions/item` with `{"object", "opinion"}` gives `{"item_id", "favourited", "boosted"}`: the opinion as an item of the timeline of the account with `in_timeline` 0 (not in the home stream). Since RD30 also a note of this server and the object itself (the post): the like of the post is the favourite of the item of the object, a `Like` that the sidecar delivers. The favourite, the boost, a reply (`in_reply_to`), and a quote (`quote_of`) then use the routes of Sections 25 and 26. Refusals: 404 `opinion_not_found` (also a hidden opinion and an object that is not an own published object), 400 `blocked_domain`.
  - `POST /api/federation/notes` takes `in_reply_to_object`: the address of a published object of this server, or of a note of an account of this server that is not deleted (404 `object_not_found` when it is neither, and with `in_reply_to`). The note has that address as `inReplyTo`, and the author of the target is a mention (Section 25.3 rule 2), so the delivery reaches the author (Section 2.1).
  - The page JSON lists the notes of this server that reply to the object or to an opinion of it, with `local` true.
- **Remote renditions (2026-11-26, design rule C2).** `GET /silvercord/{token}/renditions/remote/{key}/opinions` asks for a fetch of the cached rendition object of another server with `own` false (the sidecar walks from the object at its origin; the conditions of rule B2 apply, with no age check because the age of the remote object is not known) and gives the JSON of the opinions without the controls of this server: `moderation` and `actions` are null, no opinion has `frame_url`, and `likes` and `shares` are null (the origin counts them). The hourly run deletes the opinions of an object of another server that is not in `remote_renditions` now. The page data has `opinions_url` for each remote rendition; the 의견 tab follows the shown rendition ([`PERMALINKS.md`](PERMALINKS.md) Section 3.1c).
- **Not in this phase.** A notification to the author for a like or a reply from an account of this server.

Tests: `tests/test_federation_opinions.py` (contract fixtures `opinion_tasks.json` and `opinion_objects.json`, the store rules, the queue, the text segments), `tests/test_silvercord_rendering.py` (the route), `sidecar/fedify/tests/context_test.ts` (the merge, the pages of a `replies` collection, the walk of an own object, the task), `sidecar/fedify/tests/internal_api_test.ts`, and the phase `opinions` of `sidecar/fedify/e2e/renditions_exchange_e2e.ts` run by `tests/test_renditions_exchange.py` (two real Claire servers: A fetches the reply of an account of B and the reply in its `replies` collection; the daily run of A asks for a second fetch that gets a new reply; after the retract, the run deletes the opinions).

## 5. Internal Federation API

### 5.1 Listener

- The `api` process opens a second listener on a Unix domain socket: `{data_dir}/run/federation.sock` (absolute path), mode 0660. `open_federation_socket` sets the mode with the umask at the time of the bind and then with `chmod`.
- One uvicorn `Server` serves the public socket and the internal socket in the same event loop (`run_api` in `src/claire/api/server.py`).
- `ListenerRouter` (the outermost ASGI layer, made in `wrap_web_app` in `src/claire/api/security.py`) selects the internal sub-application when `scope["server"]` is `(socket path, None)`. It does not read the `Host` header. The internal sub-application is outside all public middleware.
- The internal paths do not exist on the public listener: `/internal/federation/v1/...` is not in `ROUTE_POLICY` and returns 404 there.
- If the bind fails, `run_api` prints `internal federation listener failed ...` and continues with the public listener only. Then GF2 fails, because no heartbeat arrives.
- The process removes the socket file at a normal stop. If a socket file stays from an earlier process, the next start replaces it.

### 5.2 Service Key and Signature

- Service key file: `{data_dir}/auth/fedify_service.key`, 32 random bytes, mode 0600. `claire migrate` makes the file if it does not exist (`ensure_service_key`). It does not change an existing key, but it sets the mode to 0600 again and fails if the file does not contain 32 bytes.
- Each internal channel has its own key file, made the same way by `claire migrate` (thus `./cb-manuscript update` makes a key that an earlier version did not have): `fedify_service.key` (Claire and the sidecar, both directions), `media_service.key` (Claire to the media daemon, Section 31), `bot_service.key` (the bot runner to the internal bot API). The media container mounts only `media_service.key`, so it cannot sign a request to this API.
- The middleware reads the key file at the first request and keeps the key in memory. The sidecar reads the key file at its start.
- Each request must have these three headers, each one time:

| Header | Value |
| :--- | :--- |
| `X-Claire-Timestamp` | Unix time in seconds, ASCII decimal digits, 12 characters at most |
| `X-Claire-Nonce` | 16 random bytes, 32 lowercase hex digits, new for each request |
| `X-Claire-Signature` | HMAC-SHA256 with the service key, lowercase hex |

- Signature input (UTF-8, six lines divided by `\n`):

```text
{audience}
{METHOD}
{request target}
{timestamp}
{nonce}
{SHA-256 of the body, lowercase hex}
```

- The audience is the label of the channel and its direction (`AUDIENCE_*` in `src/claire/api/federation_internal.py` and `sidecar/fedify/src/internal_api.ts`): `claire-federation-api` (sidecar to Claire, this API), `fedify-internal` (Claire to the sidecar `/internal/*`), `claire-media-daemon` (Claire to the media daemon), `claire-bot-api` (bot runner to the internal bot API). A request that is signed for one channel or direction is not valid on another, also with the same key. The shared vector of the Python and Deno code is `tests/fixtures/federation_signature_vector.json`.
- The request target is the path as sent, and `?` with the query string if there is one.
- Claire refuses a request when the difference between its clock and the timestamp is more than 60 seconds (`MAX_REQUEST_AGE_SECONDS`), in the two directions.
- Replay: each verifier (`SignedRequestMiddleware`, the sidecar, the media daemon) keeps the nonce of each accepted request in memory until the timestamp of that request is stale (`NonceCache`), and refuses the same nonce again. It records a nonce only after the signature is valid. With `MAX_NONCE_CACHE_ENTRIES` (100,000) fresh nonces, the verifier refuses new requests (Claire: 503 `replay_cache_full`) until some nonces are stale. The `api` process has one worker, so one cache sees all requests.
- Absolute-form request target: the Deno HTTP client uses the Unix socket as an HTTP proxy and sends `GET http://claire.internal/internal/...`. The middleware changes this target to its path before the signature check and before routing. Thus the client signs the path only. The host name `claire.internal` is a placeholder and has no function.
- Body limit: 1048576 bytes (`MAX_BODY_BYTES`).
- No `Principal` credential (cookie, API token, OAuth token) is valid on this listener. The handlers do not read one.

Error responses. All have the body `{"error": "<code>"}` and `Cache-Control: no-store`.

| Status | Code | Condition |
| :--- | :--- | :--- |
| 401 | `invalid_signature` | A header is absent or occurs more than one time, the timestamp or the nonce is not valid, the timestamp is outside the window, the signature is wrong (also a signature for another audience), or the nonce was accepted before. All these conditions give the same body. The log has the reason. |
| 503 | `replay_cache_full` | The nonce cache has `MAX_NONCE_CACHE_ENTRIES` fresh nonces |
| 413 | `body_too_large` | The body is larger than the limit |
| 503 | `service_key_unavailable` | The key file is absent or does not contain 32 bytes |
| 404 | `not_found` | The path is not in the route table (after the signature check), or the actor does not exist |
| 405 | `method_not_allowed` | Wrong method for a path |
| 400 | `invalid_request` | The heartbeat body does not agree with the model |
| 409 | `contract_version_mismatch` | The heartbeat has a different contract major version |
| 500 | `internal_error` | A handler failed |

### 5.3 Endpoints

The path prefix is `/internal/federation/v1`. Request and response models are sealed (`extra="forbid"`, `strict=True`). All responses have `Cache-Control: no-store`.

| Method | Path | Response fields |
| :--- | :--- | :--- |
| `GET` | `/config` | `contract_version`, `canonical_origin`, `handle_host`, `mode` (`single` or `network`), `software` (`name`, `version`), `trusted_proxies` (list of networks from `CLAIRE_TRUSTED_PROXIES`), `federated_actors`, `local_posts`, `local_comments` (contract 1.30), `limits` (`inbox_body_bytes`), `server_rules_etag` (contract 1.29; before it `domain_blocks_etag`), `allow_private_addresses` |
| `POST` | `/heartbeat` | Request: `contract_version` (`major.minor`), `sidecar_version`, `queue_depth`, `marker`, `public_host` (`host`, `addresses`, `error`), `self_check` (`ok`: true, false, or null; `checked_at`, `answer`), `knowledge_self_check` (`checked_at`, `failed_paths`, `answers`, `signed`), `loops` (`knowledge_reads`, `knowledge_exchange`), `traffic` (`window_seconds`, `inbound_verified`, `inbound_rejected`, `deliveries`), `diagnostics` (contract 1.26: `window_seconds`, `deliveries`, `inbound_rejections`, `inbound_rejected_by`, `inbound_decisions`; Section 7.2). Response: `contract_version`. |
| `GET` | `/actors/by-username/{username}` | Actor record, or 404. Lookup ignores ASCII letter case (rejects non-ASCII) and returns the stored `username` display case and `profile_url`. |
| `GET` | `/actors/{public_id}` | Actor record, 404, or 410 `{"error": "gone", "gone_at"}` for a purged actor (Section 8.5) |
| `GET` | `/actors/{public_id}/keys` | `public_id`, `keys`: list of `alg` (`rsa2048`, `ed25519`), `public_jwk`, `private_jwk`. `{public_id}` can be `server`. 404 when the account is not an actor. A purged actor with a `delete_actor` task that waits gets its keys (Section 8.5). |
| `GET` | `/actors/{public_id}/followers` | `public_id`, `total`, `items` (newest first: `id`, `actor_iri`, `inbox_iri`, `shared_inbox_iri`), `next_max_id`. Query: one of `max_id`, `min_id`, `since_id`, and `limit` (1 to 80, default 20). 404 when the account is not an actor: the exception is a purged actor with a `delete_actor` task that waits. 400 `invalid_request` for a query that is not valid. |
| `POST` | `/inbox-events` | One verified inbound activity. The response is the decision (Section 5.7). |
| `GET` | `/actors/{public_id}/outbox` | `public_id`, `total`, `items` (newest first: `id`, `published_at`, `updated_at`), `next_max_id`. The query is that of `/followers`. 404 when the account is not an actor. Includes published KB objects of public personal KBs and own notes for all actors regardless of `profile_public` (Section 3.1). |
| `GET` | `/outbox-tasks` | `tasks`: oldest first, each with `id`, `kind`, `actor_public_id`, `object_public_id`, `created_at`, `lease_until`. Query: `limit` (1 to 50, default 20). The request gives a lease on each task that it returns (Section 5.8). |
| `POST` | `/outbox-tasks/{id}/ack` | Request: `result` (`handed_off` or `rejected`), `error_code` (null, or 1 to 64 characters of `a-z`, `0-9`, `_`). Response: `id`, `status`. 404 for a task that does not exist. |
| `GET` | `/actors/{public_id}/featured` | `public_id`, `total`, `items` (`{kind, id}`: pinned `public`/`unlisted` notes with `kind="note"` followed by featured public objects with `kind="object"`, contracts 1.30 and 1.42). |
| `GET` | `/actors/{public_id}/featured-tags` | `public_id`, `total`, `items` (`{name, href}` for public note hashtags linking to `/tags/{tag}`, contract 1.30). |
| `GET` | `/objects/{object_public_id}` | Object record: `public_id`, `actor_public_id`, `type` (`Article`), `name`, `summary`, `content`, `name_language`, `content_language`, `tags` (contract 1.27), `url`, `published_at`, `updated_at`, `likes`, `shares` (contract 1.19), plus rendition and +1 fields. 404, or 410 `{"error": "gone", "gone_at": ...}` for a deleted object. 404 when the personal KB or document is private or hidden. |
| `GET` | `/objects/{public_id}/collections/{name}` | For `replies`, `likes`, `shares` (contract 1.30): structured `{items, total, prev_cursor, next_cursor}` paginated with `?cursor=` (20 items per page on `replies`; `400 invalid_request` on `?page=`). For `renditions` and `plus-ones` (Lane B): `{"document"}`. |
| `GET` | `/objects/{public_id}/body/translations/{lang}?signer=...` | Contract `1.41` (`FNU6` Lane B): verifies signed server-actor access (`collection_access`) and returns `{"document"}` (`claire:RenditionBodyTranslation`) when a `source_hash`-valid `stored_translations` `part="body"` row exists for `lang` (never translates on demand; `404` otherwise). |
| `POST` | `/authorize-object` | Contract `1.41` (`FNU6`): validates canonical actor ID match (`{ object_public_id, signer_actor_iri }` -> `{ allowed, public }`) for non-public `Note` and `QuoteAuthorization` fetches. |
| `POST` | `/kb-inbox-events` | Contract `1.41` (`FNU6` Decision 2B): validates `/ap/kb/{number}/inbox` `Create`/`Update`/`Delete` (`visibility="kb"`, active `kb_memberships` or `kf_grants`, OIP-verified), writes `federation_timeline_items` for active local `kb_memberships`, and returns `{ accepted, reason, relay_recipients }` (remote `kf_grants` excluding sender). |
| `GET` | `/opinion-tasks` | `tasks`: each with `id`, `object_iri`, `own`, `start`, `quotes`, `ancestor_start` (contract 1.28), `max_items`, `max_depth`, `lease_until`. Query: `limit` (1 to 10, default 2). The request gives a lease on each fetch that it returns (Section 4.7, contracts 1.23 and 1.28). |
| `POST` | `/opinion-objects` | Request: `task_id`, `objects` (`OpinionObject`: the normal form of the timeline `TimelineObject` plus `role`: `"opinion"` or `"ancestor"`, 100 at most, contract 1.28), `gone`, `done`. Response: `decision` (`accepted`), `stored`. 404 for a fetch that does not wait (Section 4.7). |
| `GET` | `/fill-tasks` | `tasks`: each with `id`, `actor_public_id`, `actor_iri`, `max_items`, `lease_until`. Query: `limit` (1 to 10, default 2). The request gives a lease on each fill that it returns (Section 17.1, contract 1.24). |
| `POST` | `/fill-objects` | Request: `task_id`, `objects` (the normal form of the timeline, 100 at most), `done`. Response: `decision` (`accepted`), `stored`. 404 for a fill that does not wait (Section 17.1). |
| `GET` | `/server-rules` | `suspended`, `unavailable`, `reject_media`, `purged` (contract 1.29, in place of `/domain-blocks`; Section 29.8), and `private_allowlist` (contract 1.39; Section 39). The response has no `ETag` header. |
| `POST` | `/private-blocked` | Deduplicated blocked-subdomain events from the sidecar (contract 1.39, 1 to 50 items; Section 39). Response: `stored`, `skipped`. |
| `POST` | `/server-contacts`, `/delivery-results`, `/delivery-gone` | The reports of the sidecar about other servers (contract 1.29, Section 29.8) |

- Actor record: `public_id` (decimal string), `username`, `display_name`, `activated_at`, `updated_at`, `profile_url`, `discoverable` (boolean, `bool(accounts.profile_public)`, contract 1.15). The record has no field from `auth.db`.
- `federated_actors` is the number of accounts that agree with the actor rule (Section 3): each `active` account with a USERNAME, regardless of `profile_public`.
- `/config` answers on every server (there is no federation switch).
- The sidecar does not use `trusted_proxies`.
- `limits.inbox_body_bytes` is 1048576 (`INBOX_BODY_LIMIT_BYTES`). It is the largest body of a public inbox request that the sidecar must read (unit FP2-3).
- `server_rules_etag` is the entity tag of the `/server-rules` response (`src/claire/store/federation.py::server_rules_etag`). The sidecar reads `config` at short intervals and can thus see a change of the lists without a second request.
- `/server-rules` answers on every server (there is no federation switch).
- `next_max_id` is the `id` of the last item when the page is full. If not, it is null. `id` is `federation_followers.public_id` as a decimal string.
- Heartbeat record: Claire writes the request and `received_at` to `{data_dir}/run/federation_heartbeat.json` (temporary file, then `os.replace`). A heartbeat with a different major version is not recorded.

### 5.4 Contract Version

- Version 1.42 ([`FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md`](../design/FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md) `FNU7`, 2026-12-17, Section 43) bumps `CONTRACT_VERSION` to `"1.42"` (`src/claire/api/federation_routes.py::CONTRACT_VERSION`, `sidecar/fedify/src/internal_api.ts`), extends `Visibility` (`"public"`, `"unlisted"`, `"followers"`, `"direct"`, `"kb"`) on `NoteRecord` and `TimelineObject`, and adds `gateways` (`list[str]`, max 16) to `src/claire/api/federation_routes.py::TimelineActor` and `src/claire/api/federation_routes.py::InboxActorProfile` so `hl:` hashlink failover records remote gateway origins.
- Version 1.41 ([`FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md`](../design/FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md) `FNU6`, 2026-12-16, Section 42) bumps `CONTRACT_VERSION` to `"1.41"` (`src/claire/api/federation_routes.py::CONTRACT_VERSION`, `sidecar/fedify/src/internal_api.ts`), adds `PublishedTranslation` (`src/claire/api/federation_routes.py::PublishedTranslation`) and `ReceivedTranslation` (`src/claire/api/federation_routes.py::ReceivedTranslation`), extends `NoteRecord` (`visibility`, `target_kb_iri`, `direct_recipients`, `kb_recipients`, `kb_relay_inbox`, `translations`), `ObjectRecord` (`translations`), `TimelineObject` (`visibility`, `target_kb_iri`, `direct_recipients`, `translations`), and `TimelineEventRequest` (`relayed_by_kb_iri`), adds `POST /authorize-object`, `POST /kb-inbox-events`, and `GET /objects/{public_id}/body/translations/{lang}?signer=...`, and adds sidecar `GET /internal/remote-body-translation?body_iri=...&lang=...`.
- Version 1.39 ([`PRIVATE_NETWORK_FEDERATION_DESIGN.md`](../design/PRIVATE_NETWORK_FEDERATION_DESIGN.md), 2026-12-10, Section 39) adds `private_allowlist` (`list[PrivateAllowlistRule]`) to `GET /server-rules`, adds sealed `POST /private-blocked` (`PrivateBlockedRequest` / `PrivateBlockedResponse`), and adds HMAC-signed `GET /internal/discover-hosts` on the sidecar for bounded Related Host Discovery.
- Version 1.30 ([`FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md`](../design/FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md) `FN5`, `FN6`, `FNU1`, 2026-12-09) adds `local_posts` and `local_comments` to `/config`, adds `GET /actors/{public_id}/featured` and `GET /actors/{public_id}/featured-tags`, converts `/objects/{public_id}/collections/{replies,likes,shares}` to structured `{items, total, prev_cursor, next_cursor}` with `?cursor=` pagination for Fedify `setOrderedCollectionDispatcher`, adds HMAC-signed `GET /internal/webfinger` on the sidecar (`ctx.lookupWebFinger`), FEP-3b86 + OStatus `setWebFingerLinksDispatcher`, `mapAlias` (`/@{username}`), public `GET`/`HEAD /tags/{tag}`, `Collection-Synchronization` (`syncCollection: true`) + signed `?base-url=` followers filtering, and Lane B `doubleKnock`.
- Version 1.29 ([`FEDERATED_SERVER_MANAGEMENT_DESIGN.md`](../design/FEDERATED_SERVER_MANAGEMENT_DESIGN.md), 2026-12-08, Section 29) replaces `GET /domain-blocks` with `GET /server-rules` and `domain_blocks_etag` of `config` with `server_rules_etag`, adds `POST /server-contacts`, `POST /delivery-results`, and `POST /delivery-gone`, adds the decision reason `reports_rejected` of `inbox-events`, the field `user_count` of `POST /knowledge-server-reads` (and `server_actor` null for a server that is not a Claire server), and the error code `server_unavailable` of client, note, and interaction tasks.
- Version 1.28 ([`USER_HOME_THREADS_DESIGN.md`](../design/USER_HOME_THREADS_DESIGN.md), 2026-12-03) adds `ancestor_start` (nullable string) to `OpinionTaskItem` (`GET /opinion-tasks`) and `role` (`"opinion"` or `"ancestor"`) to `OpinionObject` (`POST /opinion-objects`) so the sidecar walks public `inReplyTo` parent chains of own reply notes (`walkAncestors`, Section 4.7). `TimelineObject`, `federation_timeline_items`, and Section 22.5 automatic notices do not change (`RD11` public-only storage stays unchanged).
- Version 1.27 adds `name_language`, `content_language`, and `tags` to `ObjectRecord` (`GET /objects/{object_public_id}`) so the sidecar writes W3C ActivityStreams 2.0 language maps (`nameMap`, `summaryMap`, `contentMap`) and `Hashtag` objects on `Article` (Section 4.4).
- Version 1.26 adds the necessary field `diagnostics` to `POST /heartbeat` (Section 7.2). Claire refuses a heartbeat of version 1.25 (400 `invalid_request`). No other route changed.
- Version 1.25 ([`PUBLISH_VIEW_AND_PREVIEW_DESIGN.md`](../design/PUBLISH_VIEW_AND_PREVIEW_DESIGN.md) PV2 and PV5, 2026-12-02) adds `summary` to the object record, and `name` becomes the title of the rendition body (Section 4.4).
- Version 1.24 (phase E10a of [`DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md`](../design/DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md), 2026-11-26) adds the endpoints `GET /fill-tasks` and `POST /fill-objects` (Section 17.1).
- Version 1.23 (phase E7a of [`DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md`](../design/DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md), 2026-11-26) adds the endpoints `GET /opinion-tasks` and `POST /opinion-objects` (Section 4.7).
- Version 1.22 (phase E9a of [`DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md`](../design/DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md), 2026-11-26) adds `plus_ones`, `plus_one_servers`, and `plus_one_score` to the object record and the collection name `plus-ones` (Section 4.6).
- Version 1.21 (phase E5a of [`DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md`](../design/DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md), 2026-11-26) adds the endpoint `GET /sources/{source_key}` (Section 4.6). The body route records its reader.
- Version 1.20 (phase E4b of [`DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md`](../design/DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md), 2026-11-26) adds `rendition_of`, `template`, `template_version`, `body_hash`, `source_key`, and `source_id_version` to the object record, the collection name `renditions`, and the endpoint `GET /objects/{public_id}/body` (Section 4.6).
- Version 1.19 (phase E6 of [`DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md`](../design/DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md), 2026-11-26) adds `likes` and `shares` (integers) to the object record and to the note record, and the endpoint `GET /objects/{public_id}/collections/{name}` (Section 4.5).
- Version 1.18 (phase E1 of [`DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md`](../design/DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md), 2026-11-26) removes `quote_policy` from the object record (`/objects/{id}`): a published document is always quotable, and the sidecar writes `canQuote` with automatic approval for the public collection. The note record keeps `quote_policy`.
- `CONTRACT_VERSION` is `"1.42"` on the two sides (`src/claire/api/federation_routes.py::CONTRACT_VERSION`, `sidecar/fedify/src/internal_api.ts`).
- Version 1.16 adds nullable `summary` (`str | None`) to `ActorRecord`, mapped to `Person.summary` as escaped `<p>...</p>` HTML when non-empty.
- Version 1.17 adds nullable `url` (`str | None`) to `NoteRecord`: the permalink of the note (`{origin}/silvercord/{token}`). The sidecar sets `Note.url` to it, or to the object ID when it is null. With it, the sidecar answers a request to `/ap/objects/{id}` that does not accept ActivityPub with 303 to the `url` of the object (`#permalinkOf`, `onNotAcceptable`).
- Version 1.15 adds `discoverable` (`bool`) to `ActorRecord`, mapped to `Person.discoverable` (`bool(accounts.profile_public)`). A sidecar of version 1.14 refuses `1.15` actor records, because the shapes are sealed; Claire and the sidecar must come from the same commit.
- Version 1.14 (federation has no switch) removed `federation` from the answers of `config` and `heartbeat` and the reason `federation_off` from the decisions of `inbox-events`, `timeline-events`, `context-objects`, and `quote-events`. A sidecar of version 1.13 refuses the `config` answer, because the shapes are sealed.
- Version 1.13 (units GL1 and GL2 of [`FEDERATION_GO_LIVE_DESIGN.md`](../design/FEDERATION_GO_LIVE_DESIGN.md)) changed `POST /heartbeat` (Section 7.2): new necessary fields `marker`, `public_host`, and `traffic`; `self_check.answer`; `knowledge_self_check.answers`; and `knowledge_self_check.signed` is an object with one result for each signature form (`draft_cavage`, `rfc9421`). Claire refuses a heartbeat of version 1.12 (400 `invalid_request`), records nothing, and GF2 fails. No other route changed.
- Version 1.12 (unit KF6 of the knowledge federation) added `knowledge_self_check` and `loops` to `POST /heartbeat` ([`KNOWLEDGE_FEDERATION.md`](KNOWLEDGE_FEDERATION.md) Section 17). No other route changed.
- Version 1.11 (unit KF4 of the knowledge federation) added one value of `signer` of a task of `knowledge-outbox-tasks`: `account:` and the public ID of an account actor, for the `Offer` of a contribution ([`KNOWLEDGE_FEDERATION.md`](KNOWLEDGE_FEDERATION.md) Section 13.6). In the same version the mode is no longer a condition of the internal routes and of the sidecar: the server actor, the account actors, and the knowledge federation work in single mode too (KNOWLEDGE_FEDERATION_DESIGN.md Section 15 rule 5, KD2; version 1.14 later removed the `federation` switch). No shape that existed changed.
- Version 1.10 (unit KF3 of the knowledge federation) added the routes `knowledge-kb-actors`, `knowledge-outbox-tasks`, and `knowledge-remote-reads` ([`KNOWLEDGE_FEDERATION.md`](KNOWLEDGE_FEDERATION.md) Section 12.5). No shape that existed changed.
- Version 1.9 (unit KF2 of the knowledge federation) added `GET` and `POST /knowledge-kb-reads` and changed the answer of `GET /knowledge-collections/{name}` (`document` in place of `items`). The sidecar calls the routes of the knowledge federation from this version ([`KNOWLEDGE_FEDERATION.md`](KNOWLEDGE_FEDERATION.md) Sections 10.4, 10.6, and 11.4).
- Claire refuses a heartbeat with a different major version (409). The sidecar refuses a `config` answer with a different major version (`ContractError`).
- The sidecar checks each response against a sealed shape. An absent field, an extra field, or a wrong type is an error.
- Unit FP3-2 added four endpoints and changed no shape that existed. The version stayed 1.1.
- Unit FP4-3 added `GET /client-tasks`, `POST /client-tasks/{id}/ack`, `GET /actors/{public_id}/following`, and the decisions for `Accept` and `Reject` of a follow of this server. The version is 1.3. No shape that existed changed.
- Unit FP4-4 added `POST /timeline-events` and `GET /timeline-interest` (Section 18). The version stayed 1.3: no shape that existed changed.
- Unit FP4-8 changed the shapes of the timeline event and of the two decisions (Section 22.1). The version is 1.4.
- Unit FP4-6 added `GET /context-tasks` and `POST /context-objects` (Section 24.1). The version is 1.5. No shape that existed changed.
- Unit FP4-9 added `GET /notes/{public_id}`, `GET /interaction-tasks`, and `POST /interaction-tasks/{id}/ack` (Section 25.1). The version is 1.6. No shape that existed changed.
- Unit FP4-9Q added `POST /quote-events` and `GET /quote-authorizations/{id}`, and changed four shapes (Section 26.1): `quote` in the normal form of an object, `quote_policy` in the object record, `quote_policy`, `quote`, and `quote_authorization` in the note record, and the quote kinds with `quote` in an interaction task. The version is 1.7.
- Version 1.8 added `allow_private_addresses` to the config. It is true only when the environment is `development` and `CLAIRE_ALLOW_PRIVATE_NETWORKS` is on (`federation_routes.allow_private_addresses`); the sidecar then makes Fedify with `allowPrivateAddress`, so that it can read the documents of a test server at a private address (Section 27). In production the value is always false, and Fedify refuses each address that is not public.
- Unit FP3-4 added the answer 410 to `/actors/{public_id}`. The version was 1.2. A sidecar of version 1.1 gets an error for a purged actor and answers 503, not 410.
- Version 1.1 (unit FP2-2) added `limits` and `domain_blocks_etag` to `config`, and the three endpoints of phase FP2. Because the shapes are sealed, a sidecar of version 1.0 refuses the `config` answer of version 1.1. Claire and the sidecar must come from the same commit.

- The Fediverse lookup (unit `FNU1a`, 2026-12-09, Section 30) adds the HMAC-signed `GET /internal/lookup` on the sidecar. The version stays 1.30: the route is on the sidecar, as `GET /internal/webfinger`, and no shape of `/internal/federation/v1` changes.

### 5.5 Contract Fixtures

- Directory: `tests/fixtures/federation_contract/`. Each JSON file is one call, with the keys `request`, `status`, and `response`.
- The Python test `tests/test_federation_routes.py` and the Deno tests in `sidecar/fedify/tests/` read the same files. Each side has a test that fails when a fixture file has no test.
- The key pairs in `actor_keys.json` and `server_actor_keys.json` are test keys.

### 5.6 Follower Data (`claire.db` Version 17)

- Tables: `federation_followers` (key `(account_id, actor_iri)`, `public_id` is the time-ordered cursor number), `federation_tombstones`, `federation_domain_blocks` (since version 76 `federation_domain_moderation`, Section 29.5). The definitions are in [`SCHEMA_VERSIONING.md`](SCHEMA_VERSIONING.md).
- Store functions: `src/claire/store/federation.py`. No function there commits.
- Domain form: lowercase ASCII (punycode) without a trailing dot. An IPv4 address is permitted, for development servers. `normalize_domain` refuses a scheme, a port, a path, and a space.
- A block of a domain (a rule `suspend`) also applies to its subdomains (`blocking_domain`). An IP address has an exact comparison only. The port has no effect.
- The entity tag of the server rules is the first 32 hexadecimal characters of the SHA-256 of the JSON of `server_rules` (sorted keys), in double quotation marks.

### 5.7 Inbox Event Contract

Request body of `POST /inbox-events` (all fields are necessary; a field that can be null is marked):

| Field | Value |
| :--- | :--- |
| `event_id` | ID of the activity. Claire writes nothing with it. |
| `type` | Type of the activity, for example `Follow` |
| `object_type` | Null, or the type of the object. For an `Undo` it is the type of the activity that is undone. |
| `recipient_public_id` | Public ID of the actor whose inbox got the activity. Null for the shared inbox. |
| `actor` | `iri`, `inbox`, `shared_inbox` (can be null) of the remote actor |
| `object_iri` | Null, or the ID of the object. For an `Undo` it is the object of the activity that is undone. |
| `verified_by` | `http-signature`, `ld-signature`, or `object-integrity-proof` |

Response: `decision` (`accepted`, `rejected`, `ignored`), `reply` (`accept` or null), `reason` (a code or null). A body outside the model gets 400 `invalid_request`.

Claire makes the decision in this sequence:

1. An address of the remote actor is not permitted: `rejected`, reason `invalid_actor`. The scheme must be `https`. `http` is permitted only when the canonical origin of the server uses `http` (development). An address with credentials, without a valid host, or on the origin of this server is not permitted. The rule applies to `iri`, `inbox`, and `shared_inbox`.
2. The host of one of these addresses is blocked (a rule `suspend`): `rejected`, reason `blocked_domain`. This check comes before the type check. Each event that passes item 1 records a contact with the server of the actor (Section 29.1).
3. The type is outside the v1 set: `ignored`, reason `unsupported_type`. A `Flag` of an actor on a domain with the option "reject reports" is `rejected` with `reports_rejected` (contract 1.29). The v1 set is `Follow`; `Undo` with `object_type` `Follow`; `Delete` with `object_iri` equal to `actor.iri`; `Update` with `object_iri` equal to `actor.iri`.
4. `Delete` of the remote actor: Claire deletes the actor from the followers of all accounts. `accepted`.
5. `Update` of the remote actor: Claire replaces the inbox addresses in all rows of the actor. `accepted`.
6. `Follow` and `Undo(Follow)`: `object_iri` must be `{canonical_origin}/ap/actors/{public_id}`. If not: `rejected`, reason `not_an_actor`. If `recipient_public_id` is not null and is a different ID: `rejected`, reason `recipient_mismatch`.
7. `Follow`: the account must agree with the actor rule (Section 3). If not: `rejected`, reason `not_an_actor`. Claire stores the follower. `accepted` with `reply` `accept`. A repeated `Follow` keeps the row and its number, replaces the inbox addresses if they are different, and gives the same decision.
8. `Undo(Follow)`: the account must exist. Claire deletes the row, also for an account that is not an actor now. `accepted`. A repeated `Undo` gives the same decision.

Claire writes one log line for each event with the type, the decision, and the reason. The line has no address.

### 5.8 Outbox Tasks and Objects (Unit FP3-2)

**Tasks.**

- A task is ready when its status is `pending` and it has no lease, or its lease ended (`lease_until` is not after the time of the request).
- `GET /outbox-tasks` returns the oldest ready tasks and sets `lease_until` to the time of the request plus 300 seconds (`OUTBOX_LEASE_SECONDS`). A second request in that time does not get the same task. The request changes data, although the method is `GET`.
- A task that the sidecar does not acknowledge stays `pending`, and Claire gives it again after its lease.
- Claire gives only the tasks of accounts that are actors now. A task of another account waits, because the sidecar cannot get the key of that account. All outbox task kinds (`update_actor`, `create`, `update`, `delete`, and `delete_actor`) proceed for every federation actor regardless of `profile_public` (decision GD8, Section 3.1).
- `POST /outbox-tasks/{id}/ack` with `handed_off` sets the status and `handed_off_at`. `rejected` sets the status and `error_code`: the sidecar uses it for a task that it cannot convert, and Claire does not give the task again. A task that has a result does not change: a second acknowledgement returns the first result.
- The task has IDs only. The sidecar reads the object with `/objects/{id}` when it converts the task.

**Objects.**

- A tombstone of kind `object` gives 410 with `gone_at`. This check comes first.
- The record is given only while the account of the object is an actor (Section 3.1), the KB is public (`knowledge_bases.is_public` 1), and the document exists and is not hidden. All other conditions give the same 404. A withdrawn object (Section 7.6) gets its record under the same conditions, with the values of Section 4.4 ("Record of a withdrawn object").
- `content` is the summary of the latest extraction (else the document title; at most 500 characters, cut at a word end with `"…"`) as one paragraph and a paragraph with the link to the share page (`_published_object_content`, cleaned with `nh3.clean`), never the body of the document (`detail` or `detail_html`) (RD21, Section 4.4). `name` is the document title.
- `url` is the permalink of the document, `{origin}/silvercord/{token}` ([`PERMALINKS.md`](PERMALINKS.md)), or null when the document has no row in the permalink registry. The publish route does the share action (link access 1), which makes the row.
- For published KB documents, the outbox collection counts and lists only objects of KBs that are public now, together with own notes, for all actors regardless of `profile_public` (Section 4.4, Section 25.1).

## 6. Keys

- Table `actor_keys` in `auth.db` (version 5, see [`SCHEMA_VERSIONING.md`](SCHEMA_VERSIONING.md)). Primary key `(account_id, alg)`. `account_id` 0 is the server actor.
- Each actor has two key pairs: `rsa2048` (RSA 2048, public exponent 65537, for HTTP Signatures) and `ed25519` (for Object Integrity Proofs). The `cryptography` package generates them.
- The public key is a JWK in plaintext (`public_jwk`). The private key is a JWK that `SecretService` encrypts (AES-256-GCM) with the additional authenticated data `actor_key|{account_id}|{alg}`. A ciphertext that is moved to a different account or algorithm does not decrypt.
- Lazy generation: Claire generates the keys at the first `GET /actors/{public_id}/keys` request for an actor. A later request returns the same keys. The `profile_public` change does not generate keys.
- `ensure_actor_keys` does not replace an existing key. There is no key rotation function.
- The sidecar keeps imported keys in memory for 60 seconds at most (`KEY_CACHE_SECONDS`). After that time it requests the keys again.
- `ActorKeyPair` hides the private JWK in its `repr`. The end-to-end test examines the sidecar log for private key fields.
- Sidecar database: `data/fedify/fedify.db` (Fedify `SqliteKvStore` and role-split `SqliteMessageQueue` tables `fedify_msg_inbox`, `fedify_msg_outbox`, `fedify_msg_fanout`, and `fedify_msg_task`, WAL mode; `fedify_msg_outbox` runs with `ParallelMessageQueue` worker concurrency 4, and any legacy `fedify_message` table migrates by JSON message type and drops at startup). The sidecar makes the file with mode 0600 and sets the mode again at each start. A Fedify queue message for a delivery contains the private keys of the sender (a Fedify behavior), thus the file is a secret store. A key in a queued message stays until the delivery completes or the retry policy of Fedify stops.

## 7. Federation Without a Switch, and the Readiness Checks

### 7.1 No Switch

Federation is a function of each server ([`FEDERATION_GO_LIVE_DESIGN.md`](../design/FEDERATION_GO_LIVE_DESIGN.md)). It cannot be turned off.

- There is no server setting `federation`. `AccountStore` has no method that reads or sets it, and no route changes it. A row `federation` that an older version stored in `server_settings` stays in the database and is not read.
- There is no container switch `CB_FEDERATION`. The service `fedify` starts with the other services (Section 9.1). A value `CB_FEDERATION` in an env file is not read.
- The readiness checks are a report of the state of the server. They do not gate a change (the gate of decision KD13 has no object). When the external edge or proxy of a server does not send requests to `edge` with the `Host` header preserved (or in development, does not send the federation paths to the sidecar), the paths give 404 from Claire, and the report tells it.
- Which account is an actor is the rule of Section 3. An account cannot stop its own actor. With `profile_public` 0 it hides the account from discovery (`/directory` and `Person.discoverable`) and search indexing (`noindex, nofollow` and `/sitemap.xml` exclusion), while personal KB visibility stays controlled by `knowledge_bases.is_public` (decision GD8, Section 3.1).
- The switch `kb_auto_contribution` of the knowledge federation stays ([`KNOWLEDGE_FEDERATION.md`](KNOWLEDGE_FEDERATION.md) Section 15).

### 7.2 Checks GF1 to GF20

`check_federation_readiness` in `src/claire/accounts/federation_readiness.py` does all checks. The checks do not change data. Unit KF6 added GF8 to GF17, item fields (`group`, `level`, `applies`, `code`, `values`), the system trust store helper (`_system_ssl_context()`, `SSL_CERT_FILE`), and a shared 20-second deadline for concurrent request checks ([`KNOWLEDGE_FEDERATION.md`](KNOWLEDGE_FEDERATION.md) Section 17). Units GL1 and GL2 added the answer attribution (Section 7.2.1), the requests in the form of a request of another server (Section 7.2.2), and GF18 to GF20 (design: [`FEDERATION_GO_LIVE_DESIGN.md`](../design/FEDERATION_GO_LIVE_DESIGN.md)).

| ID | Passes when |
| :--- | :--- |
| GF1 | The server mode is `network`, or the mode is `single` and the first setup is complete (the admin account is `active` and has a USERNAME; KNOWLEDGE_FEDERATION_DESIGN.md Section 15 rules 1 and 5). |
| GF2 | `{data_dir}/run/federation_heartbeat.json` has a `received_at` time that is 0 to 120 seconds old (`HEARTBEAT_MAX_AGE_SECONDS`), and its contract major version is that of Claire. A time that is later than the clock fails. |
| GF3 | `{data_dir}/auth/fedify_service.key` is a regular file with mode 0600 and 32 bytes. |
| GF4 | `SecretService` can load the master key (`CLAIRE_SECRET_KEY` or `{data_dir}/auth/master.key`). The check does not make a key file. |
| GF5 | The environment is not `production`, or the canonical origin starts with `https://`. A runtime configuration that is not valid fails. |
| GF6 | The heartbeat is recent and its `self_check.ok` is `true`: the WebFinger request of the sidecar came back to the same sidecar process, with its path and its `Host`. |
| GF7 | One `GET {public origin}/.well-known/oauth-protected-resource` gets an answer of Claire (header `X-Claire-Server`) with status 200 and a JSON object whose `resource` is `{public origin}/mcp`. Timeout 5 seconds, no redirects, no environment proxy settings, uses `_system_ssl_context()`, 65536 bytes at most. |
| GF8–GF17 | Knowledge federation readiness checks (`group="knowledge"`). All apply on each server, and GF15 needs a shared KB. They check paths, `/ap/self-check`, inbox bodies, sidecar loops, keys, settings, first-contact docs, KB actor, unsigned reads, and `/ns/v1`–`/ns/v3` + `/ns` (warning). See [`KNOWLEDGE_FEDERATION.md`](KNOWLEDGE_FEDERATION.md) Section 17. |
| GF18 | Warning, production only. Each address of the public host is a public address, for Claire (`resolve_host`, the system resolver) and for the sidecar (`public_host` of the heartbeat, `Deno.resolveDns`). A loopback or private address fails (`public_host_private`): the checks then do not cross the public edge. The passed item lists the addresses with their class (`cloudflare` for an address in `CLOUDFLARE_NETWORKS`) and tells if an answer of a request check had the header `cf-ray`. |
| GF19 | Warning. `traffic.inbound_verified.count` of a recent heartbeat is 1 or more: a request of another server had a signature that verified. |
| GF20 | Warning. Does not apply when the heartbeat has no delivery. Passes when `traffic.deliveries.succeeded` is 1 or more; fails when there are only failed tries, with the most frequent class (`dns`, `tls`, `timeout`, `http_4xx`, `http_5xx`, `other`). |

- Each item has `group` (`"account"` for GF1 to GF7, `"knowledge"` for GF8 to GF17, `"operation"` for GF18 to GF20), `level` (`"required"` for GF1 to GF16, `"warning"` for GF17 to GF20), `applies` (`bool`), `passed` (`bool`), `code`, `detail`, and `values`. `report.passed` is true when all required items pass; a failing `warning` item does not make `report.passed` false.
- The sidecar sends a heartbeat at its start and then each 30 seconds.
- Each answer of the sidecar has the header `X-Claire-Fedify-Server` with a random value of that sidecar process (the marker). Each answer of the public listener of Claire has the header `X-Claire-Server: api` (`ServerMarkerMiddleware` in `src/claire/api/security.py`). The header values show no server data.
- Public self-check of the sidecar (`Sidecar.publicSelfCheck`): `GET {origin}/.well-known/webfinger?resource=acct:claire@{handle_host}`, no redirects, timeout 10 seconds. The status of the answer is not important.
- Each self-check request of the sidecar (GF6, GF8, GF9) has the header `X-Claire-Self-Check` with a nonce. The sidecar records the path with the query and the `Host` of a request with a known nonce, before the routing, in memory, for 60 seconds. A self-check request passes when: the answer has the marker of this process; this process got the request (else `answer_not_live`: a cache gave an old answer, or an intermediary removed the header); the path and the query parameters did not change (else `path_changed`); and the `Host` is the authority of the public origin (else `host_changed`).
- The sidecar does the self-check and knowledge self-check at each heartbeat, in the two server modes. `tests/test_fedify_sidecar.py` does this with a real Claire process and a real sidecar process.
- GF7 shows that the reverse proxy still sends `/.well-known/oauth-protected-resource` to Claire. The process that does the check (the `api` process or the CLI process) sends the request.
- The traffic counters are in the memory of the sidecar process, for the last 24 hours, in buckets of one hour (`TrafficCounters` in `sidecar/fedify/src/probes.ts`). They start at zero when the sidecar starts. `inbound_verified` counts each inbox activity that Fedify verified and each request whose signature the sidecar verified (knowledge inbox and collections), without the requests of this server; `hosts` is the number of different hosts. `inbound_rejected` counts the signed requests that did not verify. `deliveries.succeeded` comes from the counter `activitypub.delivery.sent` of Fedify (a small meter provider that reads only this counter) and from the deliveries of the knowledge federation; `deliveries.failed` has the class of each failed try (`onOutboxError` of Fedify, and the result of a knowledge delivery).
- Diagnostic records (contract 1.26; `FederationDiagnostics` in `sidecar/fedify/src/diagnostics.ts`): in the memory of the sidecar process for the last 24 hours, newest first, with a limit of entries and of JSON size for each list. A restart starts with empty records. The heartbeat has them in `diagnostics`; the admin status view leaves them out (`_HEARTBEAT_KEYS`), and the Support Bundle reads them ([`TELEMETRY.md`](TELEMETRY.md) Sections 3.8 and 4: `federation/summary.json` and the trail of a document). A record has no body, key, token, or header value; a remote server is its host only, and an address (activity, actor, object) is in a record only when it is an address of this server.
  - `deliveries` (500 at most): one record for each outbound delivery outcome, collected natively from Fedify `federationMeterProvider`, `onOutboxError`, and `circuitBreaker.onActivityDrop` (and `recordKnowledgeDelivery` for knowledge outbox tasks) without `globalThis.fetch` wrapping. Fields: `at`, `host`, `inbox` (`shared` when the URL matches a shared inbox seen in a follower page or an actor document, else `personal`), `kind` (`account` or `knowledge`), `type`, `activity_id`, `actor`, `object_id`, `signature` (`null` on native Fedify outcomes under contract 1.26), `status` (HTTP status such as `202` or `SendActivityError.statusCode`) or `error` (`timeout`, `dns`, `tls`, `connect`, `not_permitted`, `other`), and fixed compatibility fields `knock: 1` and `attempt: 1`.
  - `inbound_rejections` (200 at most) and `inbound_rejected_by` (the counts by `host`, `reason`, and `type`, 200 at most, largest first): one record for each inbox request that got 401. `host` is the host of the `keyId`, else of the actor; `type` is the activity type when the body is JSON. `reason`: `no_signature`, `invalid_signature`, `time_window` (the signature time is more than one hour from the clock), `digest_mismatch`, `key_fetch_failed:{status}` or `key_fetch_failed:{error class}`, `key_address_refused` (the address check of Fedify refused the key host: Section 4.3), `key_owner_mismatch`, `digest_not_signed` (enforced uniformly for RFC 9421 POSTs on both standard and knowledge inboxes), `signer_actor_mismatch`, `origin_mismatch`, `proof_invalid`, `unauthorized`. Standard AP inbox rejections come natively from Fedify `.onRequestFinished` (no regex parsing on 401 bodies), and knowledge inbox rejections come from `verifyRequestDetailed`; time-window and digest hints come from a sidecar check. Typed inbox handlers (`.on(...)` per Activity class with `.withIdempotency("per-inbox")`) replace catch-all `.on(Activity)`. The answer stays 401.
  - `inbound_decisions` (200 at most): a verified inbound activity that the sidecar dropped (`dropped`) or blocked (`blocked`), or that Claire did not accept (`rejected`, `ignored`, `refused`, `failed`), with `host`, `inbox`, `type`, `reason`, `recipient` (the public ID of a personal inbox), and `object_id` (an address of this server only).
  - Each delivery and each inbound rejection also gives one log line with the host, the inbox kind, the signature form, the status or the reason, and the activity ID (INFO for a 2xx delivery, else WARNING): the log sink of the sidecar does not write the properties of a record of Fedify.

#### 7.2.1 Answer Attribution

A request check tells which party answered. `classify_response` (Claire) and `classifyAnswer` (sidecar) use the first rule that matches:

| Party | Rule |
| :--- | :--- |
| `none` | No answer. The class of the error is `dns`, `tls`, `connect`, `timeout`, or `other` |
| `sidecar` | `X-Claire-Fedify-Server` has the marker of the sidecar (for Claire: the `marker` of a recent heartbeat) |
| `sidecar_other` | `X-Claire-Fedify-Server` has another value |
| `sidecar_unverified` | Claire only: `X-Claire-Fedify-Server` is present, and there is no recent heartbeat with a marker |
| `claire` | `X-Claire-Server` is present |
| `cdn_challenge`, `cdn_block` | `cf-mitigated` is `challenge`, or another value |
| `cdn_error` | `cf-ray` is present and the status is 520 to 530 |
| `intermediary` | Each other answer |

A check that expects the sidecar (GF6, GF8, GF9, GF10, GF14, GF15, GF16) or Claire (GF7, GF17) fails with the code of the party when another party answered. The values have `path`, `party`, `source` (`sidecar` or `Claire`: the process that sent the request), and the values of the text.

| Code | Meaning |
| :--- | :--- |
| `answered_by_claire`, `answered_by_sidecar` | The public origin sends the path to the wrong upstream |
| `cdn_challenge`, `cdn_block` (`value`), `cdn_error` (`status`) | The CDN answered itself |
| `intermediary` (`status`, `server`) | An answer without a marker header of Claire or of the sidecar: a WAF, a login page, another proxy |
| `sidecar_other` | The marker of another sidecar process: a cache with an old answer, or two sidecars |
| `sidecar_unverified` | No recent heartbeat to compare the marker with |
| `path_changed` (`received`), `host_changed` (`received`), `answer_not_live` | Self-checks of the sidecar: what the sidecar got is not what it sent |
| `signed_signature_invalid` | GF9: the signature did not verify after the reverse proxy |
| `dns_error`, `tls_error`, `connect_error`, `probe_timeout`, `request_failed` (`error`) | No answer |

GF8 takes the code of the first failed path and gives all failed paths in `values.paths`. GF9 gives the failed signature forms in `values.forms`. GF10 gives the media type of the failed request in `values.media_type`. The heartbeat has the answer record of each failed self-check request (`self_check.answer`, `knowledge_self_check.answers` with 8 records at most, `knowledge_self_check.signed.{form}.answer`): `path`, `problem`, `party`, `status`, `error`, `via_cdn`, `server`, `media_type`, `mitigation` (the value of `cf-mitigated`), and `received`. A header value in a record has only printable ASCII and 64 characters at most.

#### 7.2.2 Requests in the Form of a Request of Another Server

| Check | Request |
| :--- | :--- |
| GF6, GF8, GF9 (sidecar) | `User-Agent` of the deliveries of the sidecar (`getUserAgent` of Fedify). GF8: `Accept: application/activity+json, application/ld+json; profile="https://www.w3.org/ns/activitystreams"` for the paths below `/ap/`, `application/json` for NodeInfo |
| GF9 | Two `POST /ap/self-check` requests with `Content-Type: application/activity+json` and a body in the form of an activity: one signed in the draft-cavage form and one in the RFC 9421 form (`signRequest` of Fedify, the self-check key). The check passes only when the two forms verify |
| GF10 | One `POST /ap/inbox` of 1040384 bytes with `application/activity+json`, and one small `POST` with `application/ld+json; profile="https://www.w3.org/ns/activitystreams"`. Each answer must come from the sidecar of the heartbeat, without status 413 |
| GF14 | The server actor is read two times, with each of the two media types in `Accept` |
| GF7, GF10, GF14 to GF17 (Claire) | `User-Agent: claire-bible/{version} (+{origin}/)` |

The same headers do not make sure that a CDN decides the same for a request of another server. The outside probe covers that case.

#### 7.2.3 Outside Probe

`ops/federation_outside_probe.sh {origin}` is a POSIX shell script that needs only `curl`. The operator runs it on a computer on another network. It sends the unsigned requests of GF6, GF7, GF8, GF10, GF14, GF16, and GF17 (12 requests) and prints one line for each: `OK` or `FAIL`, the method, the path, the status, the party that answered, the expected party, and the values of `cf-mitigated` and `Server`. The last line is `outside probe: PASS` or `outside probe: FAIL ({n} paths)`. Exit codes: 0 passed, 1 failed, 2 wrong argument. The script writes no file and sends requests to the given origin only.

### 7.3 Admin API

The route is for the admin only (`ROUTE_POLICY`: `_system("admin")`). Other principals get 404.

`GET /api/admin/federation` returns, with `Cache-Control: no-store`:

```json
{
  "mode": "network",
  "readiness": {"items": [{"id": "GF1", "name": "...", "group": "account", "level": "required", "applies": true, "passed": true, "code": "mode_network", "detail": "...", "values": {}}], "passed": false},
  "heartbeat": {"received_at": 1800000300.0, "contract_version": "1.15", "sidecar_version": "0.1.0", "queue_depth": 0, "marker": "5b1f6f0e-3c56-4d0a-9d55-0c1a2b3c4d5e", "public_host": {"host": "claire.example.com", "addresses": [{"address": "203.0.113.5", "class": "global"}], "error": null}, "self_check": {"ok": null, "checked_at": null, "answer": null}, "knowledge_self_check": {"checked_at": 1800000300.0, "failed_paths": [], "answers": [], "signed": {"draft_cavage": {"result": "ok", "answer": null}, "rfc9421": {"result": "ok", "answer": null}}}, "loops": {"knowledge_reads": {"running": false, "progress_at": 1800000290.0, "error": null, "error_at": null}, "knowledge_exchange": {"running": false, "progress_at": 1800000299.0, "error": null, "error_at": null}}, "traffic": {"window_seconds": 86400, "inbound_verified": {"count": 0, "hosts": 0, "last_at": null}, "inbound_rejected": {"count": 0, "last_at": null}, "deliveries": {"succeeded": 0, "failed": {"dns": 0, "tls": 0, "timeout": 0, "http_4xx": 0, "http_5xx": 0, "other": 0}, "last_success_at": null}}}
}
```

- `heartbeat` is `null` when there is no record.
- Each request does all checks again, GF7, GF10, GF14 to GF17 with their network requests also. The result is not cached.

There is no `POST /api/admin/federation`: federation has no switch (Section 7.1).

### 7.4 CLI

```bash
uv run claire server check --federation --json
```

```bash
./cb-manuscript app server check --federation --json
```

- The JSON output is `{"check": "federation", "items": [...], "passed": true}`. Without `--json` the command prints one line for each check and a summary line.
- The exit code is 0 only when all checks pass.
- `--network` and `--federation` are mutually exclusive, and one of them is necessary.

**Recovery after the loss of the sidecar database** (unit FP3-5):

```bash
uv run claire federation requeue --max-age-hours 72
```

```bash
uv run claire federation requeue --max-age-hours 72 --apply
```

- If `data/fedify/fedify.db` is lost, the deliveries in its queue are lost. Claire has the tasks with the status `handed_off` and cannot see which deliveries were completed.
- Without `--apply` the command counts the tasks with the status `handed_off` and a handoff time in the last `--max-age-hours` hours (default 72, more than 0, 720 at most). It changes no data.
- With `--apply` it sets those tasks to `pending` again and removes the handoff time. The sidecar takes them at its next poll and sends the same activities with the same IDs (Section 4.4). A remote server that has an activity makes no second object.
- The admin starts this command. Claire does not start it automatically. `--json` gives `applied`, `max_age_hours`, and `tasks`.
- A task of a `delete_actor` kind that is set to `pending` again is rejected by the sidecar with `no_actor_key`, because Claire deleted the keys at the first acknowledgement. `Delete(Person)` cannot be sent again.
- The command is `./cb-manuscript app federation requeue ...` in a Compose installation.

### 7.5 Console and Account Routes (Unit FP2-4)

**Account routes.** All `/api/federation/*` owner and write routes work in both server modes (`ROUTE_POLICY` in `src/claire/api/security.py`: `_any("owner")` for account, client, note, and quote routes; `_any("write", "write")` for publish and withdraw; `KNOWLEDGE_FEDERATION_DESIGN.md` Section 15 rule 5). The routes use the account of the credential. No route reads an account from the request.

`GET /api/federation/status` returns, with `Cache-Control: no-store`:

```json
{"handle": "@alice@claire.example.com", "actor_id": "https://claire.example.com/ap/actors/116412345678901234", "is_actor": true, "actor_state": "active", "discoverable": true, "followers": {"total": 2, "servers": 1, "claire_servers": 1}, "pending_tasks": 0}
```

- `actor_state` is `active`, or the first condition of the actor rule (Section 3) that fails, in this sequence: `account_not_active`, `no_username`. The answer has no field `federation`.
- `discoverable` is true when the account profile is public (`accounts.profile_public` is 1: `Person.discoverable` is true, the account is listed in `/directory`, and personal KB pages are indexed by search engines; decision GD8, Section 3.1). Publishing, notes, favourites, boosts, quotes, and Knowledge Federation work for every federation actor regardless of `discoverable`.
- `handle` and `actor_id` are null only when the account has no USERNAME.
- `pending_tasks` is the number of outbox tasks of the account with the status `pending` (unit FP3-1).
- `followers.servers` and `followers.claire_servers` (PV3 of [`PUBLISH_VIEW_AND_PREVIEW_DESIGN.md`](../design/PUBLISH_VIEW_AND_PREVIEW_DESIGN.md)): the number of distinct actor hosts of the followers that get a delivery, and the number of those hosts that are Claire servers. A follower is not counted when the host of its actor, inbox, or shared inbox is blocked (the rule of `Sidecar.deliveryRecipients`). A Claire server is this server or a known server (`federation_known_servers`) whose `software_name` is `claire-bible`; a Claire server that this server does not know yet counts only in `servers` (`federation_store.follower_servers`).

`GET /api/federation/followers` returns one cursor page, newest first: `total`, `items` (`id`, `actor_iri`, `created_at`), `next_max_id`. Query parameters: `limit` (1 to 80, default 20) and one of `max_id`, `min_id`, `since_id`. A query that is not valid gets 400 `invalid_request`. The inbox addresses are not in the response.

`DELETE /api/federation/followers` with the body `{"actor_iri": "..."}`:

| Condition | Response |
| :--- | :--- |
| Cookie request that is not from the same origin | 403 (`AuthenticationMiddleware`) |
| The body is not an object with the one field `actor_iri` (string, 1 to 2048 characters) | 400 `invalid_request` |
| The account of the caller has no follower with this address | 404 `follower_not_found` |
| Row deleted | 200 `{"removed": true, "followers": {"total": n}}` |

- The delete key is `(account of the caller, actor_iri)`. The route cannot delete a follower of a different account.
- The route needs no recent authentication and writes no audit row.
- The route deletes the row and commits. Then it makes a `reject_follow` task in `client.db` (a second transaction, because the files are different), and the sidecar sends `Reject(Follow)` (Section 17). The remote server can send `Follow` again, and Claire stores the follower again.

**Domain blocks.** Since unit FS7 a domain block is a moderation rule with the severity `suspend`. The routes `/api/admin/federation/domain-blocks` and their audit actions `federation.domain_block_add` and `federation.domain_block_remove` are removed. The admin sets and removes a rule with `PUT` and `DELETE /api/admin/federation/servers/{domain}/moderation`; a save of a rule with `suspend` deletes the followers, the follows, and the other data of the domain (Sections 29.5 and 29.7). The sidecar reads the new lists when the entity tag in `config` changes, after 5 seconds at most.

**Console sections.**

- `/account/federation` (owner): handle, actor ID, actor state, the `discoverable` row (`console.federation.actor.discoverable`, showing `discoverable`), follower count, and the follower list with actor avatar (with monogram fallback), display name, canonical `@handle` (or host fallback), and a remove control (`console_account.js`, `console_federation_panels.py`). The section is the same in both server modes.
- `/admin/federation` (admin): the state card (federation is always on; the card has no control for it), the readiness checks GF1 to GF20 in three groups (`account`, `knowledge`, and `operation`) with level, status, and "Does not apply", the last heartbeat of the sidecar with the loop states (`knowledge_reads`, `knowledge_exchange`), the addresses of the public host, and the traffic counters (`console_admin.js`). The page has three tabs: "스위치 · 준비 상태", "알려진 서버" (the known servers and their moderation rules, Section 29.9), and "수신 저널". The tab of the domain blocks is removed. The page gets the checks from `GET /api/admin/federation` after it loads, because checks GF7, GF10, and GF14 to GF17 send network requests. When a change gets 401 `reauth_required`, the shared reauth dialog of the console opens and the change is sent again.
- A member response has no `/admin/` link and no `console_admin.js`. The pages have no inline event handlers.

### 7.6 Publishing Routes (Unit FP3-1)

The routes need the scope `write` or `owner`, in both server modes (`ROUTE_POLICY`: `_any("write", "write")`). A `readonly` credential cannot call them. The principal must have an account, and the knowledge base must be the personal knowledge base of that account (`_own_theme`): the admin cannot publish for a member, and a document of a shared knowledge base cannot be published (SHARED_KNOWLEDGE_BASES_AND_THEMES_DESIGN.md Section 6.6).

`POST /api/federation/publish` with the body `{"kb": "<personal KB number>", "document_id": "..."}`:

| Condition | Response |
| :--- | :--- |
| The body is not this object (`kb` is a decimal string, `document_id` has 1 to 200 characters) | 400 `invalid_request` |
| No personal KB with this number that the caller can use | 404 `theme_not_found` |
| The account is not an actor (Section 3) | 409 `not_an_actor` with `actor_state` |
| The personal KB is not public | 409 `theme_not_public` |
| No document with this ID in the personal KB | 404 `document_not_found` |
| The document is hidden | 409 `document_not_public` |
| The document is not extracted (`extraction_status` is not `extracted`) | 409 `document_not_extracted` |
| The document has no body (`detail` and `detail_html` are empty) | 409 `document_has_no_body` |
| Published | 202 with `object` (`id`, `url`, `published_at`, `updated_at`), `task` (`id`, `kind`), `created` |

- The first publish of a document makes the `federation_objects` row and a `create` task. A later publish changes `updated_at` and makes an `update` task. The object ID stays. A publish of a withdrawn document is such a later publish: it clears `withdrawn_at`, stores the digest, makes the rendition objects match, and the same object (the same ID and `published_at`, `created` false) shows what a first post shows.
- A new summary (a new row of `extractions`), a new title of the 대표 정리본 body, or a new share link of a published document makes an `update` task without an action of the owner (`store.federation.sync_object_content`, called from `dbm.log_extraction`, `dbm.set_document_detail`, and `dbm.create_doc_share`). `federation_objects.content_digest` (`claire.db` version 23) has the digest of the first line (Section 4.4), the summary in its paragraphs (`store.federation.summary_paragraphs`, so that a change of the paragraph breaks or the line breaks also makes a task; else the first line), and the share token that the followers got last. Another change of the body makes no task, and a withdrawn object gets no task. An object whose digest was made before contract 1.25 gets an `update` at the next comparison, because the first line is a new part of the digest. An object from before version 23 has no digest: the first comparison stores the digest and sends nothing. A share that expires makes no task; the object then has no link until the next publish or update (design Section 5.5 rule 3).
- The object row and the task row are in one transaction. If the task insert fails, the object row is not stored.
- Before that transaction the route makes sure that the document has link access and an address token (`permalinks`, [`PERMALINKS.md`](PERMALINKS.md)). That page is the public page of the document.
- `object.url` is `{origin}/ap/objects/{id}`. The sidecar serves that path (Section 4.4).
- The account of the task and `published_by_account_id` are the account of the caller. No function has a default account (`tests/test_federation_publish.py` reads the federation modules for this).

`POST /api/federation/withdraw` with the body `{"object_id": "<decimal>"}` is the 발행 취소 of the owner ([`PUBLISH_VIEW_AND_PREVIEW_DESIGN.md`](../design/PUBLISH_VIEW_AND_PREVIEW_DESIGN.md)). A withdraw is an edit, not an ActivityPub delete: the exchange of opinions on the publication must continue, and no opinion must lose its post.

- An object that does not exist, or is of a different account, or is in a theme that the caller cannot use, or is withdrawn, gets 404 `object_not_found`. A second withdraw thus changes nothing and makes no task.
- If not, one transaction (`store.federation.withdraw_object`) sets `withdrawn_at` and `updated_at`, gives the readers of each body the mark for the `Delete` of the knowledge outbox (Section 4.6), and makes an `update` task. The response is 202 with `withdrawn` (true), `object_id`, and `task` (`id`, `kind` `update`).
- The object row, the rendition object rows, the +1 marks, the reactions, the quote records, and the opinions stay. The object ID gives the `Article` with the record of a withdrawn object (Section 4.4), and the followers get it as an `Update`. The permalink of the document and its 의견 tab do not change.
- The object is not a publication while it is withdrawn: it is not in the outbox collection, the timeline of the User Home, `GET /api/federation/objects`, the source index, and the list of renditions of the same source; its body is not offered; the publish preview has `published` false and `object_id` null.
- A new publish of the same document gives the same object its content again (above).
- A withdraw is permitted when the account is not an actor now. The task waits until the account is an actor again (Section 5.8). Publishing and withdrawing work for every federation actor regardless of `profile_public` (decision GD8, Section 3.1).
- The route `POST /api/federation/retract` (a removal with a tombstone and a `Delete`) does not exist since 2026-12-02, also `POST /api/v1/federation/retract`: the two paths give 404. A removal (`retract_object`) is only for the privacy triggers (Section 8.5). `POST /api/v1/federation/withdraw` has the same rules.

`GET /api/federation/publish-preview?kb=<personal KB number>&document_id=...` (PV1 of [`PUBLISH_VIEW_AND_PREVIEW_DESIGN.md`](../design/PUBLISH_VIEW_AND_PREVIEW_DESIGN.md)): what a publish of the document sends. The route has the same callers as the publish route (`ROUTE_POLICY`: `_any("write", "none")`) and changes nothing.

| Condition | Response |
| :--- | :--- |
| The query has other parameters, or `kb` is not a decimal number | 400 `invalid_request` |
| No personal KB with this number of the caller | 404 `theme_not_found` |
| No document with this ID in the personal KB | 404 `document_not_found` |
| Else | 200 with `name` (the first line, Section 4.4), `summary` (the abstract as plain text, or null), `text` (the abstract, else the first line, as plain text: the text of `content` before the link paragraph), both with two line breaks between paragraphs and one line break for a single break in a paragraph, `url` (the permalink, or null when the document has no permalink yet: the publish makes it), `card` (`title`, `description`, `image`, `large`: the Open Graph values of the share page, from `bible.web.metadata.link_preview_card` through the port `WebUIRendererPort.link_preview_card`), `renditions` (the templates of the document), `published` (false for a withdrawn document), and `object_id` (the number of the published object for a withdraw, or null) |

A cookie request that is not from the same origin gets 403 (`AuthenticationMiddleware`). The routes need no recent authentication.

### 7.7 Publish View of `/syndication` (Unit FP3-5, PV1)

Publishing to the followers (ActivityPub) is independent of the cross-theme dispatch. The knowledge base view of `/syndication` (`src/bible/static/js/syndication_live.js`) has two functions with two dialogs:

- **Publication** (`synd.kb.publish.action`, "발행"): the object is addressed to the public (`to: as:Public`) and delivered also to the followers (`cc`). The label is only "발행", with no words about the audience. The button `[data-open-publish]` in the action bar of the reader, the key `p`, and the command `publish` of the article menu and of the context menu. It opens the publish view in place of the document list (not a dialog).
- **Send to another theme** (`synd.kb.dispatch.action`, "다른 테마로 적재 전달", icon `folder-arrow`): the button `[data-open-dispatch]`, the row button `[data-quick-dispatch]`, the key `d`, and the command `dispatch`. It opens `#modal-dispatch`, whose targets are the themes other than the current theme. These controls show only when the account has more than one theme. The dialog has no publish control.

Rules of the publish button and view:

- The page reads `GET /api/federation/status` at its start. Until the answer comes, or when the page cannot read it, the reader has no publish button. The rule is the same in both server modes and does not depend on `profile_public` or `discoverable`.
- The button is disabled, with the reason as its title, for a document of a shared knowledge base (`synd.kb.publish.blocked.shared`), for an account that is not an actor (`synd.kb.publish.blocked.no_username`, `synd.kb.publish.blocked.account_not_active`), and for a document of a private theme (`synd.kb.publish.private_note`).
- A published document has no manual update: Claire sends an `update` itself when the first line, the abstract, or the share link changes (Section 7.6). For a published document the control is `synd.kb.publish.withdraw_action` ("발행 취소", English "Withdraw"), also in the two menus (`synd.kb.publish.withdraw_menu`). It is active also when a new publish is blocked.
- The view (`[data-publish-view]` in `#headlines-container`, `syndication_live.js` `openPublishView`) replaces the document list of the stream column. The tree and the reader stay; the reader shows the same document. In the two-panel layout the view takes the full height and the reader is hidden while the view is open (`body[data-publish-view]`).
- Content, top to bottom: the head row ("← 목록", the title `#synd-pv-title`, the document title); the facts (the handle `[data-publish-handle]`, the recipients `[data-publish-recipients]` from `followers` of the status, the rendition chips `#publish-renditions`); "어떻게 보이나" with three tabs (`role="tablist"`, arrow keys, Home, End): "Mastodon 등" (a post with the first line, the abstract, the permalink, and the link card), "클레어바이블 서버" (the item of the client view and the hint about the reader), "공개 주소" (the permalink page, and the notice that anyone can read the full text there). The tab labels have the server counts (`servers - claire_servers`, `claire_servers`) when the account has followers. Then the notice in three lines (who sees it, what goes out, removal), with a fourth line for an update; then the footer with `#publish-msg` (`role="status"`), "취소", and `#btn-confirm-publish`.
- The previews come from `GET /api/federation/publish-preview` (Section 7.6). The view reads the status again when it opens, so that the recipient numbers are current. A remote card image shows only when its address is `https` or of this origin (the page allows no other image source).
- The open view adds `publish={document ID}` to the address with `history.pushState`. "← 목록", "취소", `Esc`, and the browser back button close it; the list, the selected row, and the scroll position come back, and the focus goes to the row. A load of the page with the parameter opens the view when the document is in the current theme and the publish rules permit it; else the parameter is removed. A change of the stage or of the theme closes the view. The keys of the list do nothing while the view is open.
- The button sends `POST /api/federation/publish` with the personal KB number (`kb`) and the document ID (Section 7.6). The answer 202 closes the view and reads the published documents again. An error code stays in the footer of the view.
- The action "publish" of an item of the client view (Section 19.3) opens stage 2 with the document and then the publish view.
- Withdraw (PV7): the view of a published document (`data-publish-mode="withdraw"`) shows the post as it is now ("지금 이렇게 보입니다"), three notice lines (`synd.kb.publish.notice.auto_update`; `notice.withdraw_effect`: the post changes to "발행을 취소했습니다" with masked text on the servers that have it, and its opinions, likes, and boosts stay because it is not a deletion; `notice.withdraw_keeps`: the document and its permalink stay, and a new publish gives the same post its content back), "닫기", and `#btn-confirm-withdraw`. The button sends `POST /api/federation/withdraw` with `object_id` of the preview (Section 7.6) and reads `withdrawn` in the answer. The answer 202 closes the view, removes the published badge, and reads the published documents again: the document shows as not published, with the button "발행". An error stays in the footer.
- The route `/prototype/syndication` is removed (RD20) and gives 404. The static prototype is on the `prototype` host role: `prototype.` + the registrable domain of `CLAIRE_FQDN`, and `http://127.0.0.1:8769/` in development ([EXTERNAL_ACCESS.md](EXTERNAL_ACCESS.md)). It has mock data only and sends nothing to a server.

## 8. Account Effects

### 8.1 The Profile Switch Needs No Confirmation of Identity (GD6)

`PATCH /api/me` changes `profile_public` in the two directions with no recent authentication ([`FEDERATION_GO_LIVE_DESIGN.md`](../design/FEDERATION_GO_LIVE_DESIGN.md) decision GD6, 2026-11-22). The step-up rule FD11 is withdrawn: the account is an actor in the two states, and under decision GD8 the switch only changes `Person.discoverable`, public directory inclusion (`/directory`), `noindex, nofollow` robots directives on `/@{username}/` HTML pages, and `/sitemap.xml` exclusion (Section 3.1).

- A session with an old sign-in and a bearer credential that can call `PATCH /api/me` make the change. The other fields of the same request are written.
- When `profile_public` changes on an active actor with a USERNAME, `AccountStore.update_profile_public` enqueues an `update_actor` task in the same transaction so `Update(Person)` sends the new `discoverable` value to remote followers (decision GD7, Section 8.5).
- `/account/profile`: the switch (`#pref-profile-public`) has no attribute `data-step-up`, and `console_account.js` sends the change at once, with no dialog. The hint paragraph (`data-federation-hint`) explains that other servers find and follow the account in both states and states the discovery and search indexing effect of `profile_public`.
- Details of the account routes: [`ACCOUNTS.md`](ACCOUNTS.md) §5.3 and §5.5.

### 8.2 Alternate Link on the Profile Page

When the account is a federation actor, `GET`/`HEAD /@{username}/` (not a pinned KB page) has:

- `<link rel="alternate" type="application/activity+json" href="{origin}/ap/actors/{public_id}">` in the `head`.
- The header `Link: <{origin}/ap/actors/{public_id}>; rel="alternate"; type="application/activity+json"`.

The page keeps its HTML format for all `Accept` values. The path has no content negotiation. Single mode `/@{username}/` for the admin also emits the `<link rel="alternate">` element and the `Link` header. In network mode, `/@{username}/...` resolves for every `active` account with a USERNAME regardless of `profile_public` (decision GD8; existence-hiding rule `N1` is withdrawn, and active `username_tombstones` return `410 Gone`). When `profile_public` is 0 in network mode, HTML responses under `/@{username}/` (`GET`/`HEAD /@{username}/` and HTML `GET /@{username}/kb`) include `<meta name="robots" content="noindex, nofollow"/>` and `X-Robots-Tag: noindex, nofollow`, and `/sitemap.xml` excludes that account's personal KB. Whether `GET`/`HEAD /@{username}/` renders the workspace or the basic profile card is decided solely by `knowledge_bases.is_public` (not `profile_public`): if `is_public` is 1 (or the caller is the owner), Claire renders the workspace with the alternate link; if `is_public` is 0 and the caller is not the owner, Claire renders the HTTP 200 basic profile card (`src/claire/api/templates/private_profile.html`) with `<link rel="alternate">`, the `Link` header, `Cache-Control: no-store`, and a notice that the personal KB is private, while personal KB subpaths (`/@{username}/graph`, `/@{username}/documents`, and other subpaths), `/kb/{number}/`, and write routes return 404 to non-owners (Section 3.1).

### 8.3 Mode Change Refusal

Withdrawn (KNOWLEDGE_FEDERATION_DESIGN.md Section 15 rule 6, unit KF4): federation works in single mode, so `POST /api/admin/server/mode` changes from `network` to `single` with no condition of federation. A change to single mode still needs no members.

### 8.4 An Account That Stops Being an Actor

A suspension, and the start of the deletion of an account, make the actor paths return 404. Claire sends no activity for these events: such a state is reversible, and a `Delete(Person)` is not. The keys stay in `actor_keys`, so the actor has the same keys when it is available again.

A change of `profile_public` to 0 is not such an event (decisions GD5, GD7, and GD8; FD10 is changed): the actor stays and continues to use publishing, notes, favourites, boosts, quotes, and Knowledge Federation, while `Person.discoverable` becomes false, the account is omitted from `/directory` and `/sitemap.xml`, and HTML responses under `/@{username}/` emit `noindex, nofollow` (Section 3.1).

### 8.5 Lifecycle Tasks and Privacy Triggers (Unit FP3-4)

**Privacy triggers.** Each trigger calls `retract_objects` (`src/claire/store/federation.py`): for each object, published or withdrawn, it writes the tombstone, deletes the object row, and makes a `delete` task. The sidecar sends `Delete` to the followers (Section 4.4), and the object ID gives 410. A privacy trigger is a removal (a retract) and did not change with PV7: the 발행 취소 of the owner (a withdraw, Section 7.6) is an edit that keeps the object, but content that must not be public stays a real `Delete`, and the opinions of the gone object go away (Section 4.7).

| Event | Code | Transaction |
| :--- | :--- | :--- |
| A theme changes from public to private | `KnowledgeBaseManager.update_kb` | The same transaction as the `is_public` change and the `visibility_epoch` increment. If a task insert fails, the theme stays public. |
| A theme is deleted | `KnowledgeBaseManager.delete_kb`, with and without `purge` | The same transaction as the delete of the theme row |
| A document is purged | `purge_document_cascade` | The same transaction as the delete of the document rows. The report has `federation_delete_tasks`. A dry run makes no task. |

- A theme that changes back to public does not publish its documents again. The owner publishes them again, and each gets a new object ID (the old one is a tombstone; only a withdraw keeps the object ID).
- A hidden document makes no task. Claire does not show the object while the document is hidden (Section 5.8).
- A task of an account that is not an actor now waits (Section 5.8).

**Display name, USERNAME, and profile visibility (`discoverable`).** `AccountStore.update_display_name`, `AccountStore.change_username`, and `AccountStore.update_profile_public` enqueue an `update_actor` task in the transaction of the change when the value changes and the account is an actor (Section 3), with `profile_public` 1 or 0. The sidecar keeps the immutable actor ID (`/ap/actors/{public_id}`) and sends `Update(Person)` with the updated `preferredUsername`, `name`, `url`, and `discoverable`. For full USERNAME renames, the previous handle is held in `username_tombstones` for 7 days (`reusable_after`), while WebFinger immediately resolves the new handle and rejects the old one; active `username_tombstones` (while unreleased and unexpired) return `410 Gone` at `/@{old_username}/...` regardless of `profile_public` (decision GD8).

**Purge.** `AccountStore.purge` calls `purge_account_federation` in the transaction of the purge, before the themes of the account are deleted:

1. Each published object of the account gets a tombstone. There is no `delete` task for an object: the `Delete` of the actor removes the objects on a remote server.
2. Each `pending` task of the account gets the result `rejected` with the code `account_purged`.
3. An account that has a USERNAME was an actor (Section 3), and it gets an actor tombstone. From then on `/actors/{public_id}` gives 410, and the sidecar answers the actor ID with 410 and a native Fedify `Tombstone` (`formerType` `as:Person`). An account without a USERNAME was never an actor: it gets no tombstone and stays 404.
4. If the account has one follower or more, the purge makes a `delete_actor` task. The followers and the keys stay until the sidecar acknowledges that task. In that time Claire gives the task, the keys, and the followers of the purged account to the sidecar. No other endpoint shows the account.
5. The acknowledgement (`handed_off` or `rejected`) deletes the followers in `claire.db` and the keys in `auth.db`. If there is no `delete_actor` task, the purge deletes the followers, and the admin route deletes the keys, immediately.
6. If the account row is gone when the sidecar asks for tasks (the USERNAME was released), Claire sets the task to `rejected` with the code `account_missing`.

**Purge while the sidecar is not available.** `PATCH /api/admin/accounts` with `action` `purge`: when the purge needs a `delete_actor` task (item 4) and the last heartbeat is older than 120 seconds, the answer is 409 `federation_sidecar_unavailable`. The account keeps its status, so the admin sees that the purge waits. The request field `skip_federated_delete: true` continues without the task: the followers and the keys are deleted, the actor ID gives 410, and no remote server gets `Delete(Person)`. Claire records `federation.purge_skip_delete` in `admin_audit`. The console has no control for this field.

## 9. Deployment

### 9.1 Compose

- Service `fedify` in `docker-compose.yml`. It has no Compose profile: it starts with the other services (Section 7.1). In `production`, `fedify` and `api` open no host ports (`fedify:8790` stays internal on the Compose network for `edge`, and `api:${CB_API_PORT}` stays internal for `bot`).
- `CB_FEDIFY_PORT` is the development-only host port of the sidecar on `CB_API_BIND` (`.env.dev.example` uses `8791`). The container port is always `8790`. In `development`, `docker-compose.dev.yml` publishes `CB_API_BIND:CB_FEDIFY_PORT` to `8790` directly and `cb-manuscript` refuses a `CB_FEDIFY_PORT` that is equal to `CB_API_PORT` or a role host port. In `production`, `fedify` exposes no host port and `CB_FEDIFY_PORT` is not used.
- `CB_FEDIFY_IMAGE` is the image name (default `claire-bible-fedify`). The tag is `CB_IMAGE_TAG`. The build context is `sidecar/fedify/`.
- The service starts after `api` is healthy (`depends_on`).
- The service has no `env_file`. The values of `.env` do not go into this container.
- User: `CB_UID:CB_GID`, the same as the Claire services. Thus the process can read the service key (0600), connect to the socket (0660), and write `data/fedify/`.

Mounts of the `fedify` container (no other mount is permitted: `scripts/ci.sh` and `tests/test_federation_compose.py` examine this):

| Host path | Container path | Mode |
| :--- | :--- | :--- |
| `{data}/run` | `/data/run` | read and write |
| `{data}/fedify` | `/data/fedify` | read and write |
| `{data}/auth/fedify_service.key` | `/data/auth/fedify_service.key` | read-only |

- The container does not mount `data/auth/` as a directory, the data directory, or `claire.db`.
- `create_host_path: false` stops the start when a source path does not exist. `cb-manuscript` makes `{data}/run` (mode 0770) and `{data}/fedify` (mode 0700) before each start and before the migration. `claire migrate` makes the service key file.

### 9.2 Sidecar Environment Variables

`docker-compose.yml` sets these values. The defaults are in `sidecar/fedify/src/main.ts`.

| Variable | Default | Function |
| :--- | :--- | :--- |
| `CLAIRE_FEDIFY_SOCKET` | `/data/run/federation.sock` | Unix socket of the internal API |
| `CLAIRE_FEDIFY_SERVICE_KEY_FILE` | `/data/auth/fedify_service.key` | Service key file |
| `CLAIRE_FEDIFY_DB` | `/data/fedify/fedify.db` | Sidecar database |
| `CLAIRE_FEDIFY_HOST` | `0.0.0.0` | Listen address |
| `CLAIRE_FEDIFY_PORT` | `8790` | Listen port |
| `CLAIRE_FEDIFY_LOG_FILE` | None | Log file of the sidecar (`sidecar/fedify/src/log.ts`). Each log line also goes to this file. At the first line after 00:00 UTC, the file gets the name `<file>.<YYYY-MM-DD>` with the UTC day of its lines, and a new file starts. Without the variable, the sidecar writes no file and writes one `WARNING` line about it. A write error of the file goes to the standard error one time and does not stop the sidecar |

### 9.3 Image and Deno Permission Flags

- Base image `denoland/deno:2.9.8`. The build caches the dependencies with the frozen lock file `deno.lock`. `deno.json` pins the Fedify minor version (`~2.4.7`, released on 2026-12-20; `deno.lock` resolves all `@fedify` packages to 2.4.7). `deno.json` also pins `@logtape/logtape` (`~2.4.3`, the latest release on JSR on 2026-12-01) for the log configuration in `main.ts`; `deno.lock` resolves the LogTape dependency of Fedify to the same version.
- The image keeps the license files of the npm dependencies in `/app/licenses/` and the file `/app/THIRD_PARTY_LICENSES.md`.
- Command of the image:

```text
deno run --frozen --cached-only --allow-net --allow-read=/data,/app --allow-read=/logs --allow-write=/data/fedify,/data/run/federation.sock --allow-write=/logs --allow-env=CLAIRE_FEDIFY_SOCKET,CLAIRE_FEDIFY_SERVICE_KEY_FILE,CLAIRE_FEDIFY_DB,CLAIRE_FEDIFY_HOST,CLAIRE_FEDIFY_PORT,CLAIRE_FEDIFY_LOG_FILE src/main.ts
```

- `--allow-net` has no host list in the image. Deno requires write access to a Unix socket to connect to it, so the socket path is in `--allow-write`.
- The flags contain the default paths. A different `CLAIRE_FEDIFY_SOCKET` or `CLAIRE_FEDIFY_DB` value needs different flags.
- `/logs` is the log directory of the sidecar. The daily change of the log file reads and renames the file, thus `/logs` has read and write permission. Deno adds the paths of two flags with the same name.
- Each log line has the form `<time> <LEVEL> [<logger>] <message>` (time: RFC 3339 in UTC with `Z` and milliseconds; level: `INFO`, `WARNING`, or `ERROR`). The code of the sidecar writes with the logger `fedify.sidecar`. `main.ts` configures LogTape, the log library of Fedify: the records of the category `fedify` from level `warning` get the same form, with the category as the logger name.

### 9.4 Start Sequence

1. In `production`, `edge` always starts on `CB_API_BIND:CB_API_PORT`, and `api` and `fedify` open no host ports (Section 10.1). In `development`, set `CB_FEDIFY_PORT` in `.env.dev` if the default (`8791`) is not free.
2. Run `./cb-manuscript update` (or `install` on a new server). `claire migrate`, a step of the two commands, makes the service key; the sidecar cannot start without it, so `./cb-manuscript up` alone on a data directory that was never migrated fails at the mount of the key file.
3. Configure the external reverse proxy: in `production`, use one upstream rule that sends all hosts and all paths to `http://CB_API_BIND:CB_API_PORT` with `Host` preserved (Section 10.1); `edge` runs the four federation path rules of Section 10 internally.
4. Run `./cb-manuscript app server check --federation --json` and repair what the report tells ([`EXTERNAL_ACCESS.md`](EXTERNAL_ACCESS.md)). There is no step that turns federation on: when the report passes, other servers can reach the actors of this server.

## 10. Reverse Proxy Rules

In `production`, the `edge` service executes these rules inside the Compose stack (`ops/edge/claire/routes.conf`), so the external reverse proxy does not need a four-path split and sends all requests to `CB_API_BIND:CB_API_PORT`. In `development`, `edge` does not run and `fedify` is reachable directly on `CB_API_BIND:CB_FEDIFY_PORT`. [`EXTERNAL_ACCESS.md`](EXTERNAL_ACCESS.md) has the external Nginx example and operational details.

| Match | Path | Destination |
| :--- | :--- | :--- |
| Exact | `/.well-known/webfinger` | Sidecar (`fedify:8790` via `edge` in production; `CB_FEDIFY_PORT` in development) |
| Exact | `/.well-known/nodeinfo` | Sidecar |
| Prefix | `/nodeinfo/` | Sidecar |
| Prefix | `/ap/` | Sidecar |
| All other paths | | Claire (`data/run/edge.sock` via `edge` in production; `CB_API_PORT` in development) |

- Do not send the prefix `/.well-known/` to the sidecar. `/.well-known/oauth-protected-resource` must stay on Claire. GF7 examines this.
- Wrong rules fail closed: Claire returns 404 for the federation paths, and the sidecar returns 404 for the paths of Claire. GF6 and GF7 show the two directions.
- The rules apply to the app host only (`CLAIRE_FQDN`).
- The inbox paths get `POST` requests from remote servers. The proxy must send the body and the headers `Signature`, `Signature-Input`, `Digest`, `Content-Digest`, `Date`, and `Host` without a change. The `Host` value must be the app host, because the signature includes it.
- The sidecar has no request rate limit. A rate limit is a function of the reverse proxy.

### 10.1 Edge Service (Unit GL3, Always-On in Production)

The edge service is always active in `production`. It has the rules of Section 10 in the repository, so the external reverse proxy needs only one upstream rule. Design: [`FEDERATION_GO_LIVE_DESIGN.md`](../design/FEDERATION_GO_LIVE_DESIGN.md) Section 8 (without `CB_EDGE` or an edge overlay).

```mermaid
flowchart LR
    P["External reverse proxy (TLS)"] -->|"all hosts, all paths: CB_API_BIND:CB_API_PORT"| E["edge (nginx, port 8080)"]
    E -->|"federation paths of the app host"| S["fedify:8790"]
    E -->|"all other requests: Unix socket data/run/edge.sock"| A["Claire api (edge listener)"]
```

**Production always-on, development excluded (no switch).** There is no `CB_EDGE` switch and no edge Compose overlay (any legacy `CB_EDGE` value left in an old `.env` is ignored by `cb-manuscript`). In `production`, `cb-manuscript` loads `docker-compose.yml` only, passes the authority of the public origin in `CB_EDGE_APP_HOST` (derived from `CLAIRE_FQDN`, or from `CLAIRE_PUBLIC_URL` of an old env file) and the ActivityPub handle domain in `CB_EDGE_HANDLE_HOST` (`CLAIRE_SITE_DOMAIN`, or `CB_EDGE_APP_HOST`), and runs `edge` on `CB_API_BIND:CB_API_PORT`. In `development`, `cb-manuscript` loads `docker-compose.yml` and `docker-compose.dev.yml`, which sets `CLAIRE_EDGE_LISTENER=0` on `api`, puts `edge` in `profiles: ["production-only"]` with `ports: !reset []` so `edge` never starts, and publishes direct host ports on `api` (`CB_API_PORT`, `CB_USERCONTENT_PORT`, `CB_MEDIA_PORT`, `8769`) and `fedify` (`CB_FEDIFY_PORT`) for the role hosts and the static prototype role.

**Compose.**

- Service `edge` in `docker-compose.yml` (no profile in `production`). Image `CB_EDGE_IMAGE` (default `claire-bible-edge`) with the tag `CB_IMAGE_TAG`; build context `ops/edge/`; base image `nginx:1.30.7-alpine` (the stable release on 2026-11-22; license BSD 2-clause). The service starts after `api` is healthy.
- In `production`, `edge` publishes `CB_API_BIND:CB_API_PORT` to its port 8080, `api` sets `CLAIRE_EDGE_LISTENER: "1"` and opens no host ports (internal `api:${CB_API_PORT}` stays on the Compose network for `bot`), and `fedify` opens no host ports (internal `fedify:8790` only).
- User `CB_UID:CB_GID`, as `fedify`. The only mount is `{data}/run` at `/data/run` (`create_host_path: false`). `/tmp` is a `tmpfs`: the process writes its configuration, its PID file, and its temporary files there. The service has no `env_file`.

**Rules of the edge** (`ops/edge/claire/routes.conf`, the one reference file of the rules of this section; `tests/test_edge_listener.py` reads it):

- The four federation rules of the table above go to `fedify:8790` when the `Host` of the request is the authority of the public origin (`CLAIRE_EDGE_APP_HOST`). When a split handle host (`CLAIRE_EDGE_HANDLE_HOST`, from `CLAIRE_SITE_DOMAIN`) differs from `CLAIRE_EDGE_APP_HOST`, `/.well-known/webfinger` on `CLAIRE_EDGE_HANDLE_HOST` also goes to `fedify:8790`. For each other host, the federation paths go to Claire, which gives 404. All other paths go to Claire.
- The edge sends the path, the query, the `Host`, the body, and the `Authorization` header without a change (`proxy_pass` has no URI part). It strips spoofable internal identity headers (`X-Session`, `X-User-Id`, `X-Account-Id`, `X-Remote-User`, `X-Forwarded-User`) on both `api_location.conf` and `federation_location.conf`, disables proxy response caching (`proxy_no_cache 1;` on `api_location.conf`), and adds `X-Claire-Edge-Peer` with the address of its peer. On the federation paths it removes `Forwarded` and the `X-Forwarded-*` headers and has a body limit of 1 MiB (`INBOX_BODY_LIMIT_BYTES`); a larger body gets 413 from the edge.
- On the paths of Claire the body limit of the edge is the limit of Claire (`security.py::MAX_REQUEST_BODY`, 1 MiB; `BodyLimitMiddleware`: 104 MiB for the media upload paths `/api/federation/media`, `/api/v1/media`, `/api/v2/media`, and 4 MiB for `/api/account/profile/avatar` and `/api/account/profile/header`; `tests/test_edge_listener.py` compares the values). The edge reads the whole request body before it sends the request to Claire, except on these five upload paths, where it sends the body while it reads it. It does not buffer answers (NDJSON, event streams) and has a read timeout of 300 seconds. The forwarded headers of the external reverse proxy go to Claire without a change.
- Slow clients (security review EDGE-1, `ops/edge/templates/edge.conf.template`): `client_header_timeout` and `client_body_timeout` are 15 seconds. `limit_conn` allows 32 requests in progress for one client (the key is the peer address and the last address of `X-Forwarded-For`) and 256 for one peer address (behind one external reverse proxy, all clients together); more gets 429.
- The edge writes no access log (Claire writes the safe access log), has no cache, no rate limit for each time unit, and no TLS. It resolves the name `fedify` at each request with the resolver of Docker, so a new sidecar container needs no restart of the edge.

**Edge listener of Claire** (`src/claire/api/edge_listener.py`, `CLAIRE_EDGE_LISTENER=1`):

- The `api` process opens a third listener on `{data_dir}/run/edge.sock` (mode 0660). A bind failure stops the start, because the edge has no other way to Claire.
- A connection on a Unix socket has no peer address. `EdgePeerMiddleware` selects the requests of this listener by the socket that accepted the connection (ASGI `scope["server"]`), puts the address of `X-Claire-Edge-Peer` in the ASGI `client` value, and removes the header. It is outside all other middleware of the public application. Thus the Cloudflare filter, the trusted proxies of the login rate limits, and the access log read the address that the edge saw: the same address as without the edge.
- A request on the edge listener without exactly one valid address in the header gets 400. On each other listener the header is not read.
- A request that Claire makes itself from a public request (the workspace answer of the Silvercord route, `_dispatch_workspace`) goes to the public application (`src/claire/api/security.py::wrap_public_web_app`), not through the listener wrappers (`wrap_listeners`), because the header is no longer in it.

**External reverse proxy with the edge.** One rule: all requests of all hosts of the server go to `http://CB_API_BIND:CB_API_PORT`, with the `Host` of the request preserved (for split-domain handles where `CLAIRE_SITE_DOMAIN` differs from `CLAIRE_FQDN`, the external reverse proxy must also route `https://{CLAIRE_SITE_DOMAIN}/.well-known/webfinger` to `http://CB_API_BIND:CB_API_PORT` with `Host: {CLAIRE_SITE_DOMAIN}`). The rules for the body, the signature headers, and the cache (above) still apply to it, and so do the faults of a CDN or a WAF (Section 7.2.1): the edge removes the four-path split from the work of the operator.

**Upgrading a server that used earlier 4-path rules.** Run `./cb-manuscript update` (any legacy `CB_EDGE` value left in `.env` is ignored); in the same window, replace the path rules of the external reverse proxy with the one upstream rule to `http://CB_API_BIND:CB_API_PORT` (the host port of the sidecar is closed in production, so an old path rule to it returns 502).

**Limits.** The edge is one more hop for each request of each user. It was run with a real Claire process and a real sidecar process on one host (`tests/test_edge_listener.py`, gate `CB_EDGE_TEST=1`), not through `cb-manuscript` on a production host, and not behind a CDN.

## 11. Security Notes

These statements are true for the code now.

- The internal API has no network exposure: it is on a Unix socket, the listener selects it, and each request needs a signature with a 60-second window.
- The service key gives access to the internal API only. It is not a `Principal` and cannot call a `ROUTE_POLICY` route.
- `GET /actors/{public_id}/keys` returns private keys in plaintext on the internal socket. This is the only path that does so.
- The sidecar container has no access to `claire.db`, `auth.db`, `master.key`, or the `.env` values.
- The sidecar sets the Fedify option `allowPrivateAddress` in one place only (`sidecar/fedify/src/sidecar.ts`), derived strictly from `config.allow_private_addresses || (this.#ssrfGuardInstalled && rules.privateAllowlist.length > 0)` (contract 1.8 and contract 1.39, Sections 5.4 and 39). Claire sets `allow_private_addresses` to true only in the environment `development` with `CLAIRE_ALLOW_PRIVATE_NETWORKS` on. In production, `sidecar/fedify/src/main.ts` wraps `realFetch` with `ssrfGuardFetch` beneath `loopbackFetch` and passes `ssrfGuardInstalled: true`, so every outbound request and redirect hop enforces the 3-way IP classifier and FQDN allowlist; loopback and IMDS/link-local addresses are always blocked even for allowlisted FQDNs. A sidecar test (`sidecar/fedify/tests/sidecar_test.ts`, rule `FS1`) reads the source directory and fails if `allowPrivateAddress` has a constant value, appears in a second file, or omits the `ssrfGuardFetch` / `ssrfGuardInstalled` interlock.
- No external identity value (`iss`, `sub`, email, provider ID) is in an internal API response. `tests/test_federation_routes.py` puts values in `account_identities` and searches all responses.
- Rule S9 is withdrawn (KNOWLEDGE_FEDERATION_DESIGN.md Section 15): single mode serves the admin at `/@{username}/`. Since contract 1.11 the mode is not a condition: the server actor and the account actor of the admin federate in single mode with the rules of network mode (the actor rule of Section 3; Section 15 rule 5, KD2). `tests/test_fedify_sidecar.py` examines this with a real Claire process.
- All non-actor states (unknown account, no USERNAME, suspended, in deletion, purged without a prior actor, or invalid public ID) give the same 404, so a remote server cannot distinguish them. For `active` accounts with a USERNAME, existence-hiding rule `N1` is withdrawn (decision GD8): `/@{username}/...` resolves in network mode regardless of `profile_public`, shared KB member views (`/kb/{kb}/members`, `/kb/{kb}/membership`, `/kb/{kb}/members/{account}`) include `username` in network mode regardless of `profile_public`, active `username_tombstones` return `410 Gone` regardless of `profile_public`, and private-profile actors exist as actors with `discoverable: false` (decisions GD5, GD7, and GD8, Section 3).
- A signature made with the key of one actor is not valid for a different actor (`sidecar/fedify/tests/discovery_e2e_test.ts`).

## 12. Known Limits

1. A new rule `suspend` deletes the followers and the follows of the domain and sends no `Undo(Follow)` (Section 29.5): the other server keeps its own follow records.
2. `GET /api/admin/federation` has no cache. Each request sends the GF7 request to the public origin from the `api` process (timeout 5 seconds). The check runs in a thread, not in the event loop.
3. Unix socket path limit: Linux permits about 107 bytes for a socket path. On a host run with a long data directory path the bind fails, and the internal listener does not start (Section 5.1). The Compose path `/app/data/run/federation.sock` is short.
4. A socket file can stay after the process stops on a signal. The next start replaces it.
5. The middleware keeps the service key in memory. A replaced key file has no effect until the `api` process and the sidecar start again.
6. An account that was purged before unit FP3-4 has no actor tombstone. Its actor ID returns 404.
7. The keys of an account that was purged before unit FP3-4 are not deleted. The admin purge route deletes the keys; `AccountStore.purge` alone (for example from a script) does not.
8. The sidecar does not use `trusted_proxies`. It removes all `X-Forwarded-*` headers.
9. `./cb-manuscript backup` leaves out `data/run/`, `data/fedify/`, `data/auth/fedify_service.key`, `data/auth/media_service.key`, and `data/auth/bot_service.key`. After a restore, `claire migrate` makes a new service key and the sidecar starts with an empty database: deliveries that were in the queue are lost. The admin can send them again with `claire federation requeue` (Section 7.4). The storage scan of the support bundle skips `data/fedify/` and `data/run/` ([`OPERATIONS.md`](OPERATIONS.md)).
10. Followers of a remote actor that is gone can stay: most servers sign `Delete(Person)` with a key that is not available after the removal, so the signature check fails (401) and Claire gets no event. Since contract 1.29, an inbox that answers 404 or 410 to a delivery removes its followers (Section 29.4).
11. An inbound `Follow` gets `Reject(Follow)` in one condition only (Section 4.3). A `Follow` of an account that is not an actor gets no reply. A follower removal by the owner sends `Reject(Follow)` (Section 17).
12. The inbox counters of the sidecar are in memory only. Claire gets only the traffic counters and the diagnostic records of the heartbeat (Section 7.2): the number of signed requests of other servers that verified and that did not verify, and the rejected requests with their reasons, for the last 24 hours. They start at zero when the sidecar starts.
13. A development server on a private address cannot follow without the development switch: Fedify refuses private and loopback addresses for the key fetch (FS1). With the environment `development` and `CLAIRE_ALLOW_PRIVATE_NETWORKS` on, the config gives `allow_private_addresses` and the sidecar permits them (contract 1.8).
14. `claire.db` has no record of the event IDs. Idempotency comes from the follower key only.
15. The follower page has 80 items at most. A delivery to many followers needs one request for each page, for each task.
16. A delivery starts 5 seconds at most after the publish request, when the sidecar runs. Claire has no record of the result for each inbox: a task is `handed_off` when Fedify has the activity. The outbox counters of the sidecar are in memory only; the heartbeat has the number of deliveries that succeeded and the failed tries by class for the last 24 hours (Section 7.2, GF20), and the delivery journal (contract 1.26) with the host and the result of each of the last 500 inbox POSTs.
17. A `Delete` is a request. A remote server can ignore it and keep its copy.
18. A `delete_actor` task waits while the sidecar does not take it: the task, the followers, and the keys of the purged account stay until the sidecar acknowledges the task.
19. A block of a domain after the handoff does not remove a delivery that is in the queue of the sidecar.
20. The outbox collection has `Create` items only. It does not list `Update` and `Delete` activities.
21. License items for the owner are in `sidecar/fedify/THIRD_PARTY_LICENSES.md`: `tslib` has the license 0BSD, which the design list does not name, and the JSR packages publish no license file.

## 13. Choices Made in the Code (Phases FP1 to FP3)

These facts are true for the code now. They are choices that the implementation made where the first design was different or did not decide. The other sections give the details.

- `actor_keys` is in `auth.db` version 5 (Section 6). Version 4 was used by the per-account features before FP1.
- `GET /api/admin/federation` shows the health (Section 7.3). The known servers and their moderation rules have their own routes, `/api/admin/federation/servers*` (Section 29.7).
- `GET /api/federation/status` has the follower count and the pending task count. The follower list is a second route, `GET /api/federation/followers` (Section 7.5).
- The end-to-end follow test has the remote server in the test process (`sidecar/fedify/e2e/follow_e2e.ts`), with a real Claire process. The end-to-end test with a separate remote server is the DrFed test stack (Section 27).
- Keys are generated at the first keys request of the sidecar, not at the `profile_public` change (Section 6).
- `/actors/{public_id}` gives 410 for an account that was an actor at its purge, and 404 for an account that was never an actor (Section 8.5).
- A purge that needs a `delete_actor` task while the sidecar is not available gets 409, and the account keeps its status. There is no separate waiting status (Section 8.5).
- A document purge does not change `visibility_epoch`. Its `delete` tasks are in the transaction that deletes the document rows (Section 8.5).
- The sidecar removes all `X-Forwarded-*` headers and reads none (Section 4).
- The outbox collection items are `Create` activities that refer to the objects by ID (Section 4.4).
- The `Tombstone` of a deleted object, purged actor, or revoked quote authorization is returned natively from Fedify dispatchers (`new Tombstone({ id, formerType, deleted })`), producing HTTP 410 with JSON-LD CURIE `formerType` (`as:Article`, `as:Note`, `as:Person`, or `https://w3id.org/fep/044f#QuoteAuthorization`).
- The sidecar sends `Reject` for a rejected `Follow` only for the reason `recipient_mismatch` (Section 4.3).
- An `ignored` activity increments a counter in the memory of the sidecar and writes a log line. It does not go to the telemetry store (Section 4.3).
- `claire.db` version 17 has the three tables of FP2 and the index `idx_federation_followers_actor`. Version 18 has the two tables of FP3 and the index `idx_federation_objects_account` ([`SCHEMA_VERSIONING.md`](SCHEMA_VERSIONING.md)).
- The inbox event has `object_type`, to identify `Undo(Follow)`. `recipient_public_id` and `object_iri` can be null. The decision has `reason` (Section 5.7).
- `rejected` is also the decision for an address that is not permitted, a blocked domain, and a recipient that is not the object of the `Follow` (Section 5.7).
- `/config` has one limit, `inbox_body_bytes`, and also `federated_actors` (Section 5.3).
- The Deno flags are `--allow-read=/data,/app` and `--allow-net` without a host list (Section 9.3).

## 14. Tests

| File | Scope |
| :--- | :--- |
| `tests/test_federation_internal.py` | Service key file, signature, time window, body limit, listener selection, socket mode, internal paths on the socket only |
| `tests/test_actor_keys.py` | `auth.db` version 5 migration, key generation, encryption with the additional authenticated data |
| `tests/test_schema_v17.py` | `claire.db` version 17 migration, follower key, cursor pages, tombstones, domain form and subdomain rule |
| `tests/test_federation_routes.py` | Internal endpoints against the fixtures, actor rule, sealed models, no identity field, inbox event decisions, follower pages, the entity tag of the server rules and the reports of contract 1.29, outbox task lease and acknowledgement, object record and its public conditions, outbox collection, and two end-to-end runs with a real `api` process: follow events through the socket, and publish on the public listener with the handoff on the socket |
| `tests/test_federation_profile_switch.py` | The profile switch needs no recent authentication (session and bearer credential), switch markup, alternate link, and the switch in a browser with no dialog |
| `tests/test_federation_readiness.py` | GF1 to GF20, answer attribution, admin API, CLI |
| `tests/test_edge_listener.py` | Unit GL3: the edge listener with a real Claire process (the peer address of `X-Claire-Edge-Peer` reaches the Cloudflare filter; 400 without one valid address; no meaning on the TCP listener), `cb-manuscript` edge host derivation and legacy `CB_EDGE` ignore, the rule files, the always-on production Compose model and `docker-compose.dev.yml` exclusion, and with `CB_EDGE_TEST=1` the edge image in front of a real Claire process and a real sidecar process: GF1 to GF20, the federation paths of another host, 413 at the edge, and the outside probe |
| `tests/test_federation_go_live.py` | Units GL1 and GL2 end to end: a real Claire process and a real sidecar process behind an intermediary in the test process (the public origin). Each fault of the intermediary gives its code in `claire server check --federation --json`: a CDN challenge, a CDN block of the `profile` parameter, a WAF that refuses `application/activity+json`, a removed path prefix, a path to the wrong upstream, a changed `Host`, and a cache with an old answer. The outside probe script runs against the same origin |
| `sidecar/fedify/tests/probes_test.ts` | Address classes, the path record, the traffic counters with their 24-hour window, the meter provider |
| `sidecar/fedify/tests/diagnostics_test.ts` | Contract 1.26: delivery journal (`recordDeliverySuccess`, `outboxError` with `UrlError` and `SendActivityError`, `recordKnowledgeDelivery`, `recordCircuitBreakerDrop`, double-knock single final outcome), 24-hour window, `.onRequestFinished` inbound rejections (including `digest_not_signed` on standard inbox), and decision records |
| `sidecar/fedify/tests/queues_test.ts` | Role-split SQLite queues (`fedify_msg_*`, `ParallelMessageQueue(4)`), `getDepth()`, legacy `fedify_message` migration, `AbortController` listener cleanup on `Federation` rebuild and `Sidecar.close()`, and `.withIdempotency("per-inbox")` |
| `tests/test_federation_compose.py` | Mounts, profile, user, Dockerfile flags, license table |
| `tests/test_fedify_sidecar.py` | Runs the Deno tests, and two end-to-end runs with a real Claire process and a real sidecar process: discovery, an account with a private profile (found with `discoverable: false`, while published KB documents and own notes stay served) and the other actors in single mode, the followers total, the inbox answers 405, 401, 413, and 404, and the outbox poller of the process; and the self-checks on a new server without an actor. Also the runs of the two files in `sidecar/fedify/e2e/`. |
| `tests/test_federation_lifecycle.py` | Privacy triggers with their transactions, `update_actor` task, purge with tombstones, `delete_actor` task, keys and followers until the acknowledgement, the admin purge route with the sidecar check and the skip option, requeue of handed-off tasks, the CLI command `federation requeue` |
| `sidecar/fedify/e2e/lifecycle_e2e.ts` (run by `tests/test_fedify_sidecar.py`) | Unit FP3-4 end to end: a theme change to private and a display name change through the public API of a real Claire process, `Delete` (for the published object and for the withdrawn object) and `Update(Person)` at a test inbox with a signature check, 410 for the two objects |
| `tests/test_federation_publish.py` | `claire.db` version 18 migration, lease and acknowledgement of outbox tasks, publish and withdraw rules (the object stays, `update` task, the same object after a new publish, the old `retract` paths give 404), one transaction for the object and the task, no default account, and one end-to-end run in a browser: publish, 발행 취소, and a new publish in the publish view of `/syndication` |
| `tests/test_federation_withdraw.py` | PV7 on the interface of the store and the internal API: `withdraw_object` keeps the rows, the +1 marks, and the opinions; the record of a withdrawn object in `ko` and `en`; no list, source index, or body for it; its collections and inbound reactions; `purge_gone_objects` and the daily refresh; a new publish; a privacy trigger on a withdrawn object; the migration of `claire.db` version 67 |
| `tests/test_federation_console.py` | Status and actor state, follower pages, follower removal for the own account only, single mode, the two console sections with the three tabs of `/admin/federation`, and one end-to-end run in a browser |
| `sidecar/fedify/e2e/follow_e2e.ts` (run by `tests/test_fedify_sidecar.py`) | Phase FP2 end to end: signed `Follow` through the sidecar code to a real Claire process, `Accept` with a signature check, shared inbox, blocked domain, `Undo(Follow)`, and the follower rows in `claire.db` |
| `sidecar/fedify/e2e/publish_e2e.ts` (run by `tests/test_fedify_sidecar.py`) | Unit FP3-3 end to end: documents that were published through the public API of a real Claire process, one of them retracted (the store function of the privacy triggers) and one withdrawn (the public API), the handoff through the sidecar code, `Create`, `Delete`, and the `Update` of the withdraw (the masked `Article` in Korean) at a test inbox with a signature check, no delivery to a blocked domain, the object path with 200 (also for the withdrawn object, without a body and with an empty `renditions` collection) and 410, the outbox collection, and the task rows in `claire.db` |
| `sidecar/fedify/tests/outbox_test.ts` | Task conversion to `Create`, `Update`, and `Delete`, signature check of the deliveries, stable IDs at a second handoff, rejected tasks, errors without an acknowledgement, blocked domains, object path, outbox collection |
| `sidecar/fedify/tests/mastodon_signature_test.ts` | Deliveries signed as Mastodon 5.0.0-rc.3 signs them, through the request path of `edge` (plain HTTP, `Host` of the request): a draft-cavage `Follow` on the personal inbox and on the shared inbox (the `Accept` goes to the inbox of the follower), an `Undo` on the shared inbox, RFC 9421, a key host at a private address on both inboxes (401 without a key fetch, one warning line; 202 with `allow_private_addresses`), and the rules of the warning (no line for a failed DNS lookup, a new line after one hour) |
| `sidecar/fedify/tests/inbox_test.ts` | Signed `Follow` to `Accept` with a signature check of the delivery, 401, 403 for a blocked domain, block list in memory, event fields against the fixtures, `Reject` rule, internal API failure, body limit, followers collection |
| `sidecar/fedify/tests/` | Internal API client, public paths, discovery end-to-end with a signed fetch |

```bash
uv run pytest tests/test_federation_internal.py tests/test_actor_keys.py tests/test_federation_routes.py tests/test_federation_profile_switch.py tests/test_federation_readiness.py tests/test_federation_compose.py tests/test_fedify_sidecar.py -q
```

Run the Deno commands from `sidecar/fedify/`:

```bash
deno task test
```

```bash
deno task check
```

- `tests/test_fedify_sidecar.py` and the sidecar step of `scripts/ci.sh` are skipped when `deno` is not installed.
- No test calls a public server. All servers are local.

### 14.1 Debugging with DrFed

DrFed is an ActivityPub debugging platform of the Fedify team. It shows objects and activities and helps to find where a delivery fails. It is a tool of the developer only: it is not in the repository, not in CI, and not part of the service. Run it separately (it needs Node.js 26 or newer) and point it at a development server. Do not point it at the production server.

## 15. Account Feeds (Units FP4-F1 and FP4-F2)

Design: [`FEDERATION_REMOTE_READING_DESIGN.md`](../design/FEDERATION_REMOTE_READING_DESIGN.md) Section 1.3 rule 7 (RD13, RD15). Feeds are first collection of the account. They need no actor, and they work in single mode (the single account) and in network mode (each account). Collection is not ingestion: an item never enters a theme without an action of the owner.

### 15.1 Code

| Part | Module |
| :--- | :--- |
| Tables `feed_subscriptions` and `feed_items` in `client.db` version 1 (moved from `claire.db` version 21 by version 22, RD27) | `store/client_db.py`, `store/db.py` (`_migrate_v22_move_feed_tables`), [`SCHEMA_VERSIONING.md`](SCHEMA_VERSIONING.md) "v22" and "`client.db`" |
| Store functions (each query has the account of the caller) | `store/feeds.py` |
| Parsers: RSS 2.0 (also RSS 1.0), Atom 1.0, JSON Feed 1.0 and 1.1 | `feeds/parse.py` (`lxml` without entities, DTD, or network) |
| Fetch with conditional `GET` and the private address check | `feeds/fetch.py` |
| Poller, backoff, scheduler | `feeds/poller.py` |
| OPML import and export | `feeds/opml.py` |
| Routes | `api/accounts_routes/feeds.py` |

### 15.2 Poll Rules

1. A poll sends `If-None-Match` and `If-Modified-Since` with the stored `ETag` and `Last-Modified`. `304` stores nothing. `200` replaces the stored values.
2. Each hop (the first request and each redirect, at most 5) gets the private address check of the other fetchers (`check_ip_safety` with `CLAIRE_ALLOW_PRIVATE_NETWORKS` and `CLAIRE_PRIVATE_NETWORK_ALLOWLIST`). Cloud metadata and link-local addresses are always refused; loopback only with an entry of `CLAIRE_PRIVATE_NETWORK_ALLOWLIST`. The connection goes only to an address that passed the same check (`PinnedTransport`, no DNS rebinding). The body limit is 25 MiB of decoded bytes (`src/claire/feeds/fetch.py::MAX_BODY_BYTES`, `read_limited`), the timeout 20 seconds for each operation, and the total deadline of one fetch 60 seconds. The account routes run a poll on demand and a discovery in the outbound thread pool (`run_outbound`).
3. Success: next poll in 1 hour, failure count 0. Failure (`429`, `5xx`, other HTTP status, network error, blocked address, body that is not a feed): failure count + 1, next poll in `1 hour × 2^failures`, at most 24 hours, and not before `Retry-After` (at most 7 days).
4. An item has a stable key in its feed: the GUID or `id` of the feed, else the item URL, else a SHA-256 hash of title, time, and summary. A known key is not stored again; its changed fields are updated, and its read and star state stays. At most 2000 items (`src/claire/feeds/parse.py::MAX_ITEMS`) are read from one body.
5. HTML of an item is stored as it is. A client must render it on the `usercontent` origin only (K10, Section 23.2). `<category>` values (Atom `term`, JSON Feed `tags`) stay raw tags in `categories`.
6. WebSub: the poll stores the hub (`websub_hub`) and the topic (`websub_topic`, the `self` link). This unit does not subscribe to the hub; the poll schedule applies to all feeds.
7. The `api` process polls the due feeds (at most 100 for each cycle, 4 in parallel) every 5 minutes, the first time 2 minutes after the start. The command `claire feeds poll` does the same on demand ([`COMMANDS.md`](COMMANDS.md)).
8. Each account has at most 1000 feeds.

### 15.3 Routes

All routes are `_any("owner")` in both modes: the owner of the account only, other principals get 404. A cookie request that changes state must come from the same origin (`AuthenticationMiddleware`). The routes are in [`API_HTTP_CONTRACT.md`](API_HTTP_CONTRACT.md) §3 and `openapi.yaml`.

| Method | Path | Function |
| :--- | :--- | :--- |
| `GET` | `/api/feeds` | Feeds with folder, cache and poll state, item and unread counts; the folder list |
| `POST` | `/api/feeds` | Subscribe (`url`, optional `title`, `folder`). A known URL is not added again (200, `created: false`) |
| `DELETE` | `/api/feeds` | Unsubscribe (`feed_id`). The items are deleted; a linked document stays |
| `POST` | `/api/feeds/poll` | Poll now: all feeds (at most 50, oldest poll first) or one feed (`feed_id`). A feed in backoff is not fetched (`backoff`) |
| `GET` | `/api/feeds/opml` | OPML 2.0 export |
| `POST` | `/api/feeds/opml` | OPML import (`opml`: the document as text, at most 1 MiB) |
| `GET` | `/api/feeds/items` | Items, newest first; filters `feed_id`, `folder`, `unread`, `starred`; cursor `before_id`; `content=1` adds the HTML body |
| `PATCH` | `/api/feeds/items` | `item_ids` with `unread` and or `starred`, or `feed_id` with `unread` (mark all) |

### 15.4 OPML

Import: each `outline` with `xmlUrl` (any case) is a feed; `title`, else `text`, is its title. An outline without `xmlUrl` that contains a feed is a category; nested category names are joined with ` › ` into one folder level. An outline that contains no feed (for example `tt-rss-prefs`, `tt-rss-labels`, `tt-rss-filters` of a Tiny Tiny RSS export) is skipped as one entry. A URL that the account has, or that comes again in the file, is a duplicate. A URL that is not `http` or `https`, or a feed above the limit, is failed. The report has `counts` (`added`, `skipped`, `duplicate`, `failed`) and the lists (at most 500 entries each). The import does not poll.

Export: OPML 2.0. A feed with a folder is in a category outline of that name; other feeds are at the top level. An import of the export adds nothing.

### 15.5 Data Deletion

The account purge (`AccountStore.purge`) deletes the client data of the account in `client.db` (feeds, feed items, follows, reading settings, client outbox) with `store.client_db.purge_account_of_claire_db`, in its own transaction (no transaction crosses files, RD27). No feed action deletes a document (design Section 10 rule 5): `linked_kb_id` and `linked_doc_id` are values only.

### 15.6 Known Limits

- The feed view, the feed discovery, the ingest of one item, and the merge with the timeline by URL are in Section 23 (unit FP4-F3).
- No WebSub subscription, no auto-ingest rule, no retention run for feed items.
- No route to rename a feed or to move it to a different folder.
- A permanent redirect does not change the stored feed URL.

### 15.7 Tests

`tests/test_e2e_account_feeds.py` (single mode: subscribe, poll, read, mark, poll with `304`, Tiny Tiny RSS style OPML import, export, unsubscribe; network mode: account isolation and purge), `tests/test_feeds_fetch.py`, `tests/test_feeds_parse.py`, `tests/test_feeds_opml.py`, `tests/test_client_db.py`. All servers are local.


## 16. Reading Settings (Unit FP4-2)

Design: [`FEDERATION_REMOTE_READING_DESIGN.md`](../design/FEDERATION_REMOTE_READING_DESIGN.md) Section 10; files: [`DATA_STORE_LAYOUT_DESIGN.md`](../design/DATA_STORE_LAYOUT_DESIGN.md) (RD27).

| Part | Where |
| :--- | :--- |
| Server values (Section 10 table) | `claire.db`, `server_settings` key `federation_reading` (JSON with the values that differ from the default). `store/federation_client.py` (`READING_DEFAULTS`, `validate_reading_update`, `get_reading_settings`, `set_reading_settings`) |
| Retention of received posts | Only the server value `retention_days`: a right of the server admin. An account has no retention value; `client.db` version 8 removed `federation_account_settings` |
| Follows and client tasks (FP4-3 uses them) | `client.db`, `federation_following` and `federation_client_outbox` (`add_following`, `add_client_task`) |

Routes:

| Method | Path | Access | Body and answer |
| :--- | :--- | :--- | :--- |
| `GET` | `/api/admin/federation/reading` | admin | `{"settings": {...}, "defaults": {...}}` |
| `PUT` | `/api/admin/federation/reading` | admin, same origin, recent authentication | A partial object of known keys in range; 400 for an unknown key or a value outside its range. An audit record `federation.reading.update`. |

Console fields (FP4-5): `/admin/federation` has the form "Reading settings of the server" with one field for each key (the two size limits in MiB); `console_admin.js` sends only the changed values. `/account/federation` has no retention field; the old route `/api/federation/settings` is gone (404). Tests: `tests/test_e2e_federation_reading_settings.py`, `tests/test_client_db.py`.


## 17. Follows of an Account (Unit FP4-3)

Design: [`FEDERATION_REMOTE_READING_DESIGN.md`](../design/FEDERATION_REMOTE_READING_DESIGN.md) Sections 5.1 to 5.3. Data: `client.db` (`federation_following`, `federation_client_outbox`).

Flow:

1. `POST /api/federation/following` with `{"target": "@name@host"}` or an actor IRI. Only an account that is an actor can follow (409 `not_actor`), regardless of `profile_public` (Section 3.1). A target on a blocked domain is 400 `blocked_domain`; a value that is not a handle or an IRI is 400 `invalid_target`; at `following_limit` the answer is 409 `following_limit`. It resolves any local active actor or cached `federation_remote_actors` entry to return `locked` (`true`/`false`/`null`) and store the canonical actor IRI on `federation_client_outbox.target_iri` (keeping `federation_following.actor_iri` unset until ack). A new follow is `pending` and gets a `follow` task in the same transaction (202), followed by a non-blocking HMAC-signed `POST /internal/wake` to the sidecar. The same request again gives the same follow (200).
2. The sidecar takes the task (`GET /client-tasks`, which returns `following.actor_iri or task.target_iri or following.request` so cached/local targets skip WebFinger), resolves the target with WebFinger or a fetch signed by the actor, refuses an actor on a blocked domain (`blocked_domain`) or an actor of an unknown type, sends `Follow` with the ID `{actor}#follows/{following_id}`, and acknowledges with the resolved actor. Claire checks the domain blocks and the availability again and stores the actor; a second follow of the same actor is rejected (`already_following`), and a follow of an actor on an `unavailable` server is rejected (`server_unavailable`, Section 29.4).
3. An `Accept` or a `Reject` whose `object_iri` is that follow ID, from the same actor, changes the state to `accepted` or `rejected` (RT1: the sidecar does not fetch the object). An answer to another activity is ignored.
4. `DELETE /api/federation/following/{id}` deletes the follow and makes an `undo_follow` task when the remote server got the `Follow`. The sidecar sends `Undo` with the ID `{actor}#follows/{id}/undo`. Received items stay.
5. A new rule `suspend` deletes the follows of the domain and its subdomains and makes no `undo_follow` task (Section 29.5).
6. `DELETE /api/federation/followers` (removal of a follower) makes a `reject_follow` task; the sidecar sends `Reject(Follow)` to that actor.
7. The actor document exposes `followers` and `following`. Each collection returns paginated items when `accounts.hide_collections` is `false`, or `totalItems` only when `hide_collections` is `true` (signed `?base-url=` requests on `followers` still return origin-filtered items).

The internal API gives a client task only for an account that is an actor now; the task of another account waits. Only the kinds of contract 1.3 (`follow`, `undo_follow`, `reject_follow`) are given.

| Method | Path | Access | Answer |
| :--- | :--- | :--- | :--- |
| `GET` | `/api/federation/following` | owner, both modes | `{"total", "limit", "items": [{"id", "request", "actor_iri", "actor_type", "display_name", "name", "handle", "host", "software", "mutual", "state", "created_at", "updated_at"}], "next_max_id"}`; query `limit` (1 to 80, default 40), `max_id`, optional `state` (`pending`, `accepted`, `rejected`) |
| `POST` | `/api/federation/following` | owner, both modes | 202 `{"following", "created": true}` or 200 `{"following", "created": false}` |
| `DELETE` | `/api/federation/following/{id}` | owner, both modes | `{"removed": true}`; 404 `following_not_found` |

Tests: `tests/test_e2e_federation_following.py`, `tests/test_federation_routes.py` (contract fixtures), `sidecar/fedify/tests/client_test.ts`, `sidecar/fedify/tests/internal_api_test.ts`.

### 17.1 Fill of Recent Posts After a Follow (Phase E10)

Design: [`DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md`](../design/DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md) Section 5.13. Code: `src/claire/store/federation_fills.py`, `src/claire/api/federation_fill_routes.py`, `sidecar/fedify/src/fills.ts`. Data: `client.db` version 13 (`federation_fills`, and the column `filled` of `federation_timeline_items`). Contract: 1.24.

1. **Trigger.** When an `Accept` changes a follow to `accepted` (rule 3 above), Claire asks for one fill of the account and the actor (`request_fill`). A new follow of the same actor fills again only when the last fill of the account is older than 24 hours. A `Reject` or a follow that waits makes no fill.
2. **Copy.** When another account of this server filled the same actor in the last hour, Claire copies the filled items of that account (status `copied`) and the sidecar reads nothing.
3. **Queue.** `GET /fill-tasks?limit=` (1 to 10, default 2) gives `id`, `actor_public_id` (the account), `actor_iri`, `max_items` (20), and `lease_until` (120 seconds). A fill of an account that is not an actor waits. At most 30 fills of one remote domain start in one hour; the others wait. After 3 leases without an end, a fill is `failed`. The queue is its own table, not a kind of the client outbox: the kinds of the outbox are a `CHECK` of its table.
4. **Sidecar.** With the key of the account, the sidecar reads the actor document, the first page of its `featured` collection (the pinned posts), and the first page of its `outbox` (the objects of its `Create` activities; an `Announce` is skipped). Both collections and each post must be on the origin of the actor. Limits: 60 requests and 30 seconds; no request to this server, to a blocked domain, or to a private address. Only the public posts of the actor go to Claire, in the normal form, with `POST /fill-objects` (`task_id`, `objects`, `done`).
5. **Store.** Claire applies the rules of a `Create` (`object_refusal`), and then: the author is the actor of the fill; `published` is in the retention of the timeline; a reply stays only when it replies to the actor or to an actor that the account follows (the reply target is under the address of that actor, or it is an item of the account with that author); 20 posts at most. A new item has `in_timeline` 0, `filled` 1, and `unread` 0. An item that the account has already keeps its place and gets no mark.
6. **View.** `GET /api/federation/timeline?author={actor IRI}` (Section 19.1) gives the posts of that actor, also the filled ones, newest first by `published`. In `/syndication`, an accepted follow in the follow list is a button that opens this view ("{name}의 글"); a filled post has the badge "팔로우 전 글". Each item of the API has `filled`.
7. **Retention.** Filled items follow the retention run of the timeline items (Section 27.4).

Tests: `tests/test_federation_fills.py` (contract fixtures `fill_tasks.json` and `fill_objects.json`, the trigger, the copy, the domain limit), `tests/test_e2e_federation_client.py` (`?author=`), `sidecar/fedify/tests/context_test.ts` (the reads of `featured` and `outbox`, the task), `sidecar/fedify/tests/internal_api_test.ts`, the phase `fill` of `sidecar/fedify/e2e/renditions_exchange_e2e.ts` run by `tests/test_renditions_exchange.py` (A reads the outbox of an account of B with the key of its account), and `e2e/federation_client.spec.js` (the view).


## 18. Inbound Posts (Unit FP4-4)

Design: [`FEDERATION_REMOTE_READING_DESIGN.md`](../design/FEDERATION_REMOTE_READING_DESIGN.md) Sections 6.1 to 6.5 and 7.1. Data: `client.db` version 2 (`federation_timeline_items`, key `(account_id, object_iri)`).

Flow:

1. The sidecar gets a verified activity. A `Create`, an `Update`, or an `Announce` of a `Note`, `Article`, `Page`, or `Question`, a `Delete` of an object that is not the actor, and an `Undo(Announce)` are timeline events. All other activities stay inbox events (Section 5).
2. For a `Create` and an `Announce`, the sidecar first asks `GET /timeline-interest?actor={iri}`. When no account that is an actor follows the actor, the sidecar fetches nothing and sends the activity as an inbox event (Claire ignores it). An `Update` has its object in the activity and changes only an item that exists, so it asks no interest.
3. The sidecar makes the normal form (`sidecar/fedify/src/timeline.ts`): the object of a `Create` or an `Update` must have the actor as its author; the object of an `Announce` and its author are fetched with a signed request. An object without the public collection in `to` or `cc` goes to Claire with `public: false` and without content. An attachment that is not in the object document is not fetched.
4. For a reply, the sidecar fetches the parents with `inReplyTo`, nearest first, `context_depth` levels at most, when `context_fetch` is `on`. The chain stops at a parent that is not a public post, has no author, is on this server, is on a blocked domain, or is not available.
5. `POST /timeline-events`: Claire checks the actor, the domain blocks (actor, author, host of the object IRI), and the limits, and makes one item for each account that is an actor and has an accepted follow of the actor (the author of a `Create`, the announcer of an `Announce`). Each parent is an item with `in_timeline` = 0.
6. Timeline rule: an item has `in_timeline` = 1 when it is not a reply, or when the parent author is the author, the account itself (its actor or a published object of the account), or a followed actor. When Claire does not know the parent (no parent in the event and no item with that IRI), the value is 0.

| Method | Path | Answer |
| :--- | :--- | :--- |
| `GET` | `/timeline-interest?actor={iri}` | `{"followed", "context_fetch", "context_depth"}` |
| `POST` | `/timeline-events` | `{"decision", "reason", "items"}`. `items` is the number of items that the event made, changed, or deleted for all accounts (parents are not counted). |

Request of `timeline-events`: `event_id`, `type` (`Create`, `Update`, `Delete`, `Announce`, `Undo`), `recipient_public_id`, `actor`, `announced_by` (profile of the announcer, or null), `object_iri`, `public` (null for `Delete` and `Undo`), `object` (normal form or null), `parents`, `verified_by`.

| Event | Effect | Reasons without an effect |
| :--- | :--- | :--- |
| `Create`, `Announce` | New items. An item that exists keeps its content, its announcer, and its owner state; only `in_timeline` can change from 0 to 1. | `not_followed` (ignored), `not_public` (ignored), `blocked_domain`, `invalid_object`, `too_large` (rejected) |
| `Update` | The content of all items with the same object IRI and author. An `Update` with `public: false` deletes those items. | `no_item` (ignored) |
| `Delete` | Deletes all items with the same object IRI and author. | `no_item` (ignored) |
| `Undo` | Deletes the items that this announcer brought, for each account that does not follow the author. A starred or ingested item stays. | `no_item` (ignored) |

Limits (Section 6.3): `content_html` at most 262144 bytes (256 KiB, `src/claire/store/federation_client.py::TIMELINE_CONTENT_MAX_BYTES`) and 8 attachments. The sidecar sends no object with more content and keeps the first 8 attachments; Claire refuses a larger event (`too_large`).

Differences from the design:

- The times of the normal form (`published_at`, `updated_at`) are Unix seconds, as in the other shapes of the contract, not ISO 8601 text.
- The normal form has `in_reply_to`, which the example of design Section 6.3 does not show. `announced_by` is a field of the event, not of the object. `blurhash` is always null (the Fedify vocabulary has no such property).
- The handle of an author is `@preferredUsername@host` of the actor ID. The sidecar makes no WebFinger request for it.
- An item stores the first announcer only. Thus `Undo(Announce)` cannot know if another followed actor also announced the object; it deletes the item when the announcer is the stored one and the account does not follow the author.

Tests: `tests/test_e2e_federation_timeline.py`, `tests/test_federation_routes.py` (contract fixtures), `tests/test_client_db.py`, `sidecar/fedify/tests/timeline_test.ts`, `sidecar/fedify/tests/internal_api_test.ts`.


## 19. Federation Client in `/syndication` (Unit FP4-5)

Design: [`FEDERATION_REMOTE_READING_DESIGN.md`](../design/FEDERATION_REMOTE_READING_DESIGN.md) Sections 1.3, 4.4, 5.3, and 8.

### 19.1 Routes

All routes are for the owner of the account, in both server modes. An item of another account gives 404.

| Method | Path | Answer |
| :--- | :--- | :--- |
| `GET` | `/api/federation/timeline` | `{"items", "next_max_id", "counts"}`. Query: `limit` (1 to 80, default 40), `max_id` (cursor: the items with a lower ID), `author` (since phase E10: the posts of one actor, also those outside the home stream, newest first by `published`, one page, without `max_id` and filters; Section 17.1), and the filters `unread=1`, `starred=1`, `mention=1`. Only items with `in_timeline` = 1, newest first. |
| `GET` | `/api/federation/timeline/{item_id}` | `{"item", "thread"}`. `thread` has all stored items of the thread, oldest first, also those with `in_timeline` = 0. Each entry has `render_url` and `segments` (the paragraphs of the body after the lead mentions: plain text and `http`/`https` links only, `opinions.text_segments`). |
| `PATCH` | `/api/federation/timeline/{item_id}` | Body: `unread` and `starred` (booleans, one or both). Answer `{"item", "counts"}`. |
| `POST` | `/api/federation/timeline/{item_id}/ingest` | Body: `theme` (a theme reference, as for `POST /ingest`; `kb_id` is the same value). Starts the URL ingest of the item `url` (or `object_iri`) into a theme of the caller. The answer is the ingest report with `linked` (`kb_id`, `document_id`). The item stays in the timeline. |
| `GET` | `/api/federation/objects` | `{"total", "items": [{"id", "kb_id", "document_id", "published_at", "updated_at"}], "next_max_id"}`: the published documents of the caller, for the list of stage 3 and the badges of stage 2. |
| `GET` | `/render/remote/{item_id}?t={token}` | The body of one item. On the `usercontent` host; on the app origin only when the server has no `usercontent` host. |

- An item of the list has `id`, `object_iri`, `url`, `type`, `author`, `announced_by`, `name`, `summary`, `sensitive`, `text`, `lead_mentions` (the mentions at the start of the first paragraph, Section 25.7; `text` then starts after them; also for an item with a content warning), `language`, `attachments` (a number), `in_reply_to`, `in_timeline`, `published_at`, `updated_at`, `received_at`, `unread`, `starred`, `mention`, and `linked`. A reply has `reply_to`: `iri`, `author` (`null` when the account has no item of the parent), `text` (the first 200 characters of the parent, empty for a parent with a content warning), and `summary` (the content warning of such a parent). `text` is plain text (the tags are removed on the server, 600 characters at most). It is empty for an item with a content warning. The `summary` of an item of the type `Article` is its abstract, not a content warning: such an item keeps its `text` unless it is `sensitive` (PV4 of [`PUBLISH_VIEW_AND_PREVIEW_DESIGN.md`](../design/PUBLISH_VIEW_AND_PREVIEW_DESIGN.md); `warningText` in `syndication_client.js`). The list has no remote HTML.
- `counts`: `total`, `unread`, `starred`, `mentions`, `unread_mentions`, `ingested` (items of the timeline), and `published` (published documents of the account).
- The thread of an item is the set of stored items that the reply links and the `context` join to it, 200 items at most. The fetch of a thread from the remote server is unit FP4-6.

### 19.2 Rendering

1. `render_url` has a viewing token of the kind `remote`. The token binds `(account_id, item_id, exp)` (HMAC, one hour). A document token is not valid for an item, and the reverse. A token that is absent, expired, or of another item or account gets the same 404 as an item that does not exist.
2. The page has the HTML after `sanitize_remote_html` (the `nh3` allowlist without `picture`, `source`, `audio`, `video`, `track`, `map`, and `area`; no `style` and no `id`; links with `rel="nofollow noopener noreferrer"` and `target="_blank"`) and the attachments. An `img` stays only with the address of the media proxy in place of its remote address (Section 21); without a media proxy address the element becomes its `alt` text.
3. Policy of the page: `default-src 'none'; img-src {media}; media-src {media}; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'; frame-ancestors {app origin}; sandbox allow-popups allow-popups-to-escape-sandbox`. `{media}` is the origin of the media host, or `'self'` for the page on the app origin of a server without a media host. No script runs, and no resource loads from a remote server. The client puts the page in an `iframe` with the same `sandbox` value.
4. With a `usercontent` host the body renders on that origin only: the path on the app origin gives 404. Without one (development), the path on the app origin needs the session of the owner of the item and the token, and `frame-ancestors` is `'self'`.
5. The page has one fixed light surface. It cannot read the theme of the page around it, because its origin is opaque.

### 19.3 View

- The page `/syndication` has a stage bar for the owner: 1 interaction (교류), 2 ingestion (적재), 3 publication (발행), each with its counts. Stage 1 shows the client view (`#panel-client`); stages 2 and 3 show the knowledge base view (`#panel-kb`). The two views are in one page. `?stage=collect|ingest|publish` selects the stage; without it the page opens stage 2.
- Client view: streams (home, unread, mentions, starred), follows (follow a handle or an address, unfollow), the list, and the reader with the thread. The list reads again each 30 seconds while the tab is visible, and when the tab becomes visible again (RD18).
- Since 2026-12-10 the list and the thread use the card and thread form of the User Home (Section 28.6):
  - A row has the avatar, the author, the time, an unread dot, the reply context, the text, the link chips of the body, and the bar of Section 28.4 with a "⋯" menu. A selected row has an accent bar.
  - The thread shows the ancestors, the focus post, the replies in tree order with their depth, and the other posts of the thread in a closed `details` element. A parent that is not stored shows a placeholder while the thread fetch runs.
  - A body shows as plain paragraphs (`segments`). The sandboxed frame opens only after a click on its button, and not while a content warning is closed.
  - The focus post has the ingest row: "take into knowledge base" (the ingest dialog with the themes of the owner), or, for an item with a document, "open document" and "publish" (stage 2 with that document and the publish view of Section 7.7). An own note has edit and delete; a post of another author has block and report.
  - The "⋯" menu (`popover`, `role="menu"`) has the original address, copy link, read or unread, and the edit, delete, block, and report commands. Delete asks for a confirmation in the menu.
  - Keys: `j` and `k` select the next or previous row and open its thread, `s` toggles the bookmark, `u` toggles unread, and Escape closes the thread (not while a compose panel or a panel of the bar is open).
  - `?item={id}` follows the open thread (`replaceState`) and opens it when the page loads.
  - At a width of 720 px or less the thread replaces the list (`#panel-client[data-thread-open]`), and "← timeline" goes back to the same scroll position.
- Stage 2 lists all documents of the theme. A row has no "ingested" badge (each row is an ingested document); a published document has the badge `synd.kb.publish.published_badge` ("발행됨").
- Stage 3 lists only the published documents and has no filter (unpublished documents are in stage 2). With no published document it shows `synd.kb.publish.empty` and a button to stage 2. Its count on the stage bar is the number of published documents only. The published documents come from `GET /api/federation/objects`.
- Knowledge base view: the context menu (right click) of a document has "open original", "Markdown export" (`GET /document/export`, MD-3), "publish", "send to another theme" (only with more than one theme), and "toggle star". The article menu of the reader has the same publish and dispatch commands and the Markdown export.
- The reader shows the summary and the ingested body (`detail_html`) of a document via the shared document view (`src/bible/static/css/doc_view.css` and `src/bible/static/js/doc_view.js` `ClaireDocView`, unified across Workspace, Silvercord, `/syndication`, and static `src/claire/api/usercontent.py::create_usercontent_app` `/render/doc/{id}` pages which include `doc_view.css`; [`DOCUMENT_FORMAT.md`](DOCUMENT_FORMAT.md) §3.2). It has no "collected source text" view ([`SOURCE_TEXT_VIEW_IDEAS.md`](../ideas/SOURCE_TEXT_VIEW_IDEAS.md)); the key `v` and the setting "first tab of the content view" of `/settings/reader` do not exist.
- In the two-panel layout (list above, reader below) the reader card is a centered column of at most 920 px; its header, action bar, text, and entity bar have the same width.
- The page has the command palette of the workspace (`command_palette.js`, Ctrl+K) with the three stages and the Fediverse lookup (Section 30).
- Stage 1 is the same in both server modes and regardless of `profile_public`: every active account with a USERNAME is an actor in `/syndication`. An account that is not an actor gets the notice `synd.client.not_actor`, and the timeline has only the stored items.
- The stage strip of the home page (HW-8) shows the counts of the timeline (`GET /api/federation/timeline?limit=1`) and its three links go to the three stages.
- Code: `src/bible/static/js/syndication_client.js` (stage bar and client view), `syndication_live.js` (knowledge base view; the object `window.ClaireSyndication` joins the two), `src/bible/templates/syndication.html` (which loads `src/bible/static/css/doc_view.css` and `src/bible/static/js/doc_view.js` alongside `renderers/doc_content.js`). The texts of the stage bar, the client view, the context menu, and the console fields are catalog keys (`synd.*`, `console.federation.*`) in English and Korean.

### 19.4 Differences from the Design and Limits

- The client has no thread fetch (FP4-6). Reply, favourite, and boost are in Section 25. Mentions of actors that are not followed are in Section 22.
- `GET /api/federation/timeline/{item_id}` and `GET /api/federation/objects` are not in the route table of design Section 5.3. The thread view and the list of stage 3 need them.
- The texts of the knowledge base view that existed before this unit are not catalog keys yet. I18N design ID5 gives that work to the rebuild of the page; this unit did it for the new parts only.

Tests: `tests/test_e2e_federation_client.py` (routes, render on the two origins, ingest), `tests/test_e2e_federation_reading_settings.py` (console fields), `e2e/federation_client.spec.js` (view in a browser), `e2e/syndication_stream_thread.spec.js` (row and thread form, keys, menu, narrow screen, `?item=`), `e2e/syndication_publish.spec.js` (publish view and dispatch dialog as two functions, the previews, the recipients, the close by Escape and by the back button, no source text view, badges of stage 2, list of stage 3, two-panel reader), `tests/test_federation_publish.py` (publish view and preview route), `e2e/workspace.spec.js` (stage strip of the home page).

## 20. Media Storage Backends (Unit FP4-1)

Design: [`FEDERATION_REMOTE_READING_DESIGN.md`](../design/FEDERATION_REMOTE_READING_DESIGN.md) Sections 7.3 and 9.1.1 to 9.3. Operation: [`OPERATIONS.md`](OPERATIONS.md) "미디어 저장소". Code: `src/claire/store/media.py`, `src/claire/store/media_storage.py`, `src/claire/api/accounts_routes/storage.py`, `src/claire/api/media.py`.

### 20.1 Stores

| Item | Value |
| :--- | :--- |
| Default | `LocalMediaStore` under `data/media`; legacy files under `data/images`. No setting is necessary. |
| Object storage | `S3MediaStore`: `PutObject`, `GetObject` with `Range`, `HeadObject`, `DeleteObject`; SigV4 with `x-amz-content-sha256`; path-style addressing. A network failure or an answer that is not a success is a `MediaStoreError`. |
| Store of the process | `get_media_store`: the admin settings with the mode `s3`, else local storage. No environment variable sets the store. With object storage the store is `FallbackMediaStore`: writes go to the bucket, and a key that is not in the bucket is read from local storage. |
| Keys | An object key has only `[A-Za-z0-9/_.-]` (`is_object_storage_key`). `S3MediaStore` refuses another key before a request goes out, so the signed path and the sent path are the same (RT5). |
| Media host | A legacy image that the migration moved has the object key `images/{name}`; the media host looks for it after the key of the URL and the local file. When the object store is not available and the key is not local, the answer is 503 with `Retry-After: 60`. |
| Settings | `claire.db` `server_settings`: `media_storage` (the fields; the secret key as AES-256-GCM ciphertext with the additional authenticated data `media_storage:s3`), `media_storage_test` (the last test), `media_storage_migration` (the last migration run with `--apply`). A stored setting that cannot be read (for example another master key) is logged and gives local storage; the process starts. |

### 20.2 Routes

All routes are for the admin. A change and the test need the same origin and a recent authentication.

| Method | Path | Answer |
| :--- | :--- | :--- |
| `GET` | `/api/admin/storage` | `{"storage"}`: `mode`, `endpoint`, `bucket`, `region`, `access_key`, `secret_key_set`, `public_url_base`, `last_test`, `last_migration`. The secret key is never in an answer. |
| `PUT` | `/api/admin/storage` | A partial update: `mode` (`local`, `s3`), `endpoint`, `bucket`, `region`, `access_key`, `secret_key`, `public_url_base`, `clear_secret_key`. Answer `{"storage", "restart_required": true}`. 400 `invalid_request` with `field` and `detail`. The mode `s3` needs the endpoint, the bucket, the access key, and the secret key. The endpoint is `https`; `http` is possible only for a private address when `allow_private_networks` is on. The audit action is `storage.update` (the names of the changed fields, never the secret). |
| `POST` | `/api/admin/storage/test` | `{"test": {"ok", "failed_operation", "detail", "tested_at"}}`. The test uses the stored fields with any mode. It writes, reads with a byte range, heads, and deletes one object `claire-probe/{random}.bin`. 409 `storage_not_configured` when the fields are not complete. The audit action is `storage.test`. |

The console section `/admin/storage` shows the store for new media, the state of the last test, the form (Garage defaults as placeholders: region `garage`, port 3900), and the result of the last migration run. Its texts are catalog keys (`console.storage.*`) in English and Korean.

### 20.3 Migration

`claire media migrate --to object-storage` ([`COMMANDS.md`](COMMANDS.md)). Scope: the files of `data/media` (the relative path is the key) and of `data/images` (key `images/{name}`). For each file: when the bucket has the key with the same SHA-256, skip; else upload, read back, and compare the SHA-256. Without `--apply` the run only counts. `--delete-source` deletes the local files only when all files passed, and is refused without a media host (`CLAIRE_MEDIA_FQDN`).

### 20.4 Differences from the Design and Limits

- RT10: the Garage defaults of design Section 9.1.1 rule 5 (path-style addressing, region `garage`, port 3900) are confirmed against Garage v2.1.0 in Docker (Section 20.5). That test group runs only with `CB_GARAGE_TEST=1`. The test `test_garage_accepts_the_four_operations` starts a local Garage server and is skipped when the `garage` binary is not installed. The other object storage tests use a local S3-compatible server in the test process that checks the SigV4 signature.
- Design Section 9.2 rule 3 said that the environment variables `CLAIRE_MEDIA_S3_*` win over the admin settings and lock the console. The rule changed on 2026-11-15: the console is the only place for the settings, the same as for the provider models. A process imports the old variables one time, when all four necessary variables are set and the admin settings were never saved (`_import_legacy_environment`); the log has a warning, and the variables have no effect after that.
- The ingest writes document images to `data/images` with any mode. A later run of the migration command moves them into the bucket.
- The public URL base is stored and given to `S3MediaStore`, but no route sends media of public themes to it.
- The app route `/image` (a server without a media host) reads the local disk only.

Tests: `tests/test_media_storage.py` (S3 client, settings, media host fallback and 503, migration, probe, Garage), `tests/test_e2e_media_object_storage.py` (admin routes, console section, migration command), `tests/s3_test_server.py` (the local S3-compatible server).

### 20.5 Garage Test Stack in Docker (Development Test Only)

`tests/garage/docker-compose.yml` and `tests/garage_stack.py` start a Garage server as a model of object storage on an external host. The stack is not a part of a deployment.

| Part | Rule |
| :--- | :--- |
| Networks | Garage is on the internal network `storage` and has no published port. A TLS gateway (nginx) is on `storage` and on `edge`. A client on `edge` reaches only the S3 port 3900 of the gateway; the admin API (3903) and the RPC port (3901) of Garage are not there. |
| Address | The host name is `garage.storage.test` (an alias on `edge`). The tests on the host map this name to the address of the gateway on the Docker network. The gateway also has a loopback port on the host (`127.0.0.1`, a free port) for manual work. |
| TLS | Each start makes a private certificate authority and a server certificate for `garage.storage.test`, `localhost`, and `127.0.0.1`. The key of the authority is not kept. `tls/ca-bundle.crt` (the public authorities and the private one) is the value of `SSL_CERT_FILE` for a process on the host. A container gets the authority as a file in `certs/` (`/extra-certs`). |
| Secrets | The RPC secret, the admin token, and the access keys are random for each start. They are in the run directory only (mode 0700; manual work: `.dev/garage-test`, which Git ignores). |
| Keys | `rw` (read and write on the bucket `claire-media`), `ro` (read), `none` (no bucket), `other` (owner of the bucket `other-tenant`). |

Manual work: `python -m tests.garage_stack up` shows the endpoint, the access key, and the secret key for the console section `/admin/storage`, and the value of `SSL_CERT_FILE`; `info` shows them again; `down` removes the containers, the networks, and the run directory.

Scenarios of `tests/test_garage_docker.py` (`CB_GARAGE_TEST=1 pytest tests/test_garage_docker.py`):

| Group | Scenario |
| :--- | :--- |
| Transport | An unknown certificate authority and a connection by address (the name is not in the certificate) stop before a request goes out. The gateway refuses a request without TLS, and the settings refuse `http` for an external host, also in development. |
| Network | A container on `edge` reaches port 3900 only. The only published port is on the loopback address of the host. |
| Service | The connection test with the Garage defaults; put, head, get with a byte range, a range that is not possible, a 12 MiB object, delete; a wrong region fails. |
| Server access control | A wrong secret, a read-only key, a key without a bucket, a key of a different bucket, a different bucket, and an unknown key fail at `put` with HTTP 403, and the result has no secret. The read-only key reads only. |
| Signature | Anonymous requests get 403. A signature is for one method, one path, and one body. A signature from two days before is refused. A presigned address gives one object; a change of the path, the method, or the time is refused. |
| Application | The admin saves the settings and tests the connection (no trust, trust, wrong secret). No answer, audit record, log line, or database file has a secret as plain text. The migration command moves the files; the media host reads the bucket and the local directory. When the gateway stops: a local file is served, a bucket file gives 503 with `Retry-After: 60`, and the connection test fails. After the gateway starts again, the application continues without a restart. |
| Media proxy | A remote file goes to the bucket as `remote/{url_hash}`, the second request reads the bucket, the public media route gives 404 for the object, and the cleanup deletes the object. |

Results that are properties of Garage v2.1.0, not of Claire Bible: Garage accepts a header signature with a date as old as one hour and with a date two days in the future. TLS on the way to the storage host is thus the protection against a replay of a recorded request.

The first run of the Garage tests found that `S3MediaStore.presign` signed a query that was not percent-encoded; Garage refused the address. The query is now percent-encoded. No route uses `presign` at this time.

## 21. Media Proxy (Unit FP4-7)

Design: [`FEDERATION_REMOTE_READING_DESIGN.md`](../design/FEDERATION_REMOTE_READING_DESIGN.md) Sections 7.2, 8, and 9.1. Code: `src/claire/federation/media_proxy.py` (fetch, proxy, cleanup, token), `src/claire/store/federation_media.py` (records), `src/claire/api/media.py` (route on the media host), `src/claire/api/accounts_routes/federation.py` (route on the app origin), `src/claire/api/usercontent.py` (render).

### 21.1 Records

`client.db` version 3 has `federation_media_cache` with the columns of design Section 7.2. One row is one remote URL, for all accounts (`url_hash` is the SHA-256 of the URL). The file is in the media store under `remote/{url_hash}` (Section 20), thus in local storage or in the bucket.

| State | Meaning |
| :--- | :--- |
| `new` | The render made the entry. No fetch yet. |
| `stored` | The file is in the media store. `media_type` and `byte_size` are those of the fetch. |
| `failed` | The fetch failed: a blocked address, a status that is not 200, a timeout, more than 3 redirects, or a type that is not allowed. A new fetch is possible after one hour. |
| `too_large` | The file is above the admin limit. A new fetch is possible after 24 hours. |

### 21.2 Render

1. The render of an item (Section 19.2) makes the entries of its media URLs: the attachments with an allowed media type, and the `src` of each `img` of the content. It makes no request to the remote server.
2. Each such URL gets the address `{media}/media/remote/{url_hash}?t={token}`. The token is `{account_id}.{exp}.{signature}` (HMAC, one hour) and binds `(account_id, url_hash, exp)`.
3. An attachment with the type `image/*` (not `image/svg+xml`), `video/mp4`, `video/webm`, or `audio/*` is an `img`, `video`, or `audio` element (`preload="none"`). Each attachment has a link to its remote address; the viewer contacts the remote server only by a click (RS3). Another attachment is the link only.
4. A URL with the state `failed` or `too_large` has no element in a later render, only the link. A URL of a host with the option "reject media files" or under `suspend` gets no entry and no proxy address: only the link (Section 29.5).
5. A server with a `usercontent` host and no `media` host has no media in the body (the page on the `usercontent` host has no cookie for the app origin). A server without the two hosts (development) uses the app origin for the two.

### 21.3 Proxy Route

| Host | Path | Rule |
| :--- | :--- | :--- |
| `media` | `GET /media/remote/{url_hash}?t={token}` | No cookie. A token that is absent, expired, or of another URL gets 404, as a URL without an entry. |
| app (only without a `media` host) | `GET /media/remote/{url_hash}?t={token}` | The caller is the owner of the account of the token, in the two modes (Section 23.1). With a `media` host this path gives 404. |

- The first request fetches the URL, puts the file in the media store, and records the result. Later requests read the store. One fetch runs at a time for one URL in a process.
- Fetch rules: each request and redirect hop passes through `src/claire/federation/private_network.py::check_media_address` (honoring admin-managed `private_allowlist` entries from `claire.db` for RFC 1918, CGNAT, and IPv6 ULA addresses while always blocking loopback and IMDS/link-local for admin entries, alongside legacy `allow_private_networks` and `private_network_allowlist` (loopback only with an entry of `private_network_allowlist`; `allow_private_networks` does not permit it), and recording blocked-subdomain notices with `source="media_proxy"` and `context="media_proxy"`; Section 39); the connection goes only to an address that passed the same rule (`check_media_host_addresses` in `PinnedTransport`); 3 redirects at most; timeout 15 seconds for each operation and a total deadline of 300 seconds; the fetch runs in the outbound thread pool (`run_outbound`); no cookie (each hop has a new client) and no credential; `User-Agent: ClaireBible-MediaProxy/1.0 (+{public URL})`. For remote `hl:` hashlink URLs (`FNU7`, Section 43.1), `src/claire/federation/media_proxy.py::MediaFetcher.fetch` verifies the SHA-256 multibase digest and fails over across up to 4 deduplicated gateway candidates (`federation_media_cache.fallback_gateways_json`, `client.db` v26) after moderation filtering in `src/claire/federation/media_proxy.py::MediaProxy.serve`.
- Types and sizes: the type is the `Content-Type` of the answer, not the type that the post declared. The limits are the reading settings `media_image_max_bytes` and `media_av_max_bytes` (Section 16), checked against `Content-Length` and against the decoded bytes that arrive (`read_limited`).
- Answers: 200 or 206 (byte range) with the file; 404; 403 `media_rejected` for a host with the option "reject media files" or under `suspend` (no fetch, Section 29.5); 413 for `too_large`; 502 for `failed`; 503 with `Retry-After: 60` when the media store is not available; 416 for a range that is not possible.
- Headers of 200 and 206: `Content-Type` of the record, `X-Content-Type-Options: nosniff`, `Content-Security-Policy: sandbox; default-src 'none'`, `Cross-Origin-Resource-Policy: cross-origin`, `Cache-Control: private`, `Accept-Ranges: bytes`.
- The public media route `/media/{key}` gives 404 for the keys `remote/...` and `claire-probe/...`: the cache is reached only with a media token.

### 21.4 Cleanup

- A `Delete`, an `Undo(Announce)`, and an `Update` to not public that removed items delete the entries that no item uses, and their files, in the same request of the internal API.
- The `api` process runs the media cleanup one time each day (the first run 5 minutes after the start): the entries without an access in `media_evict_days`, then the entries that no item uses. `claire federation prune` does the same from the command line ([`COMMANDS.md`](COMMANDS.md)); without `--apply` it only counts.
- `last_access_at` changes at most one time each hour for one entry.
- The account purge deletes the items of the account. The media entries that no item uses after it go at the next cleanup.

### 21.5 Differences from the Design and Limits

- `Cross-Origin-Resource-Policy` is `cross-origin`, not `same-site` (design Section 9.1 rule 5). The body is in a sandbox frame with an opaque origin, and Chromium refuses a `same-site` resource for an opaque origin (confirmed with a test in a real browser). The media token is the access control.
- The token has the account ID in its text (`{account_id}.{exp}.{signature}`), because the media host has no session.
- `claire federation prune` also does the retention run of the items from unit FP4-10 (Section 27.4).
- An `Update` that changes the media of an item leaves the old entries until the next cleanup.
- The table has no column for the reason of a failed fetch. The log of the process has the reason.
- The timeline list has no thumbnail: media shows in the body only.

Tests: `tests/test_media_proxy.py` (fetch rules with a local HTTP server, token, records, migration of `client.db`), `tests/test_e2e_federation_media.py` (the proxy on the app origin and on the role hosts, limits, token, delete, cleanup command), `tests/test_federation_media_browser.py` (a real Chromium over three local hosts; skipped without a Playwright Chromium).

## 22. Inbound Interactions (Unit FP4-8)

Design: [`FEDERATION_REMOTE_READING_DESIGN.md`](../design/FEDERATION_REMOTE_READING_DESIGN.md) Sections 6.2 rule 4, 6.6 rules 1 to 4 and 6, 7.1, and 10. Data: `client.db` version 4. Contract: 1.4. Quote requests (Section 6.6 rule 5) are unit FP4-9Q. Own notes and their counters are unit FP4-9.

### 22.1 Routes

This unit adds no route. It changes these answers:

| Method | Path | Change |
| :--- | :--- | :--- |
| `GET` | `/api/federation/timeline` | The filter `mention=1` now has items. `counts` has `private_messages`: the number of non-public messages that the account got (Section 22.5). |
| `GET` | `/api/federation/objects` | Each item has `likes` and `announces`: the counters of the published document. Since 2026-11-26 also `plus_ones`: `[{"template", "score"}]` for the 대표 정리본 (the document object) and each rendition object, in the template order (design Section 5.12 rule 13); the knowledge base view of `/syndication` shows "+1" and each rendition with a score. |
| `POST` | `/internal/federation/v1/timeline-events` | Request: `actor_type` (`Person`, `Group`, `Service`, `Application`, `Organization`, or null), `mentioned` (actor IRIs of this server, 16 at most), `in_reply_to` (the reply target of the object, also when `object` is null). Response: the reason `rate_limited`, and `notices` (a list of `actor_public_id`, `content`, `language`). |
| `POST` | `/internal/federation/v1/inbox-events` | `Like`, `Announce`, and `Undo` of them for an object path of this server get a decision (Section 22.4). New reason: `no_object`. No shape of the request changed. |

Contract 1.4 changed the shapes of the timeline event and of the two decisions. The shapes are sealed: Claire and the sidecar must come from the same commit.

### 22.2 Tables (`client.db` Version 4)

- `federation_object_reactions`: key `(object_public_id, kind, actor_iri)`, with `account_id` (the owner of the object), `activity_iri`, and `received_at`. `kind` is `like` or `announce` (the `CHECK` also permits `quote` for unit FP4-9Q, as in the design). `object_public_id` is the number of the object; the number space of published documents and notes is the same (RT7), so the notes of unit FP4-9 can use this table without a change.
- `federation_auto_replies`: key `(account_id, sender_iri)`, with `last_sent_at` and `count`. No content of a message is stored.
- The migration adds the two tables at the start of the process. The account purge deletes the rows of the account in the two tables (`client_db.purge_account`).

### 22.3 Mentions and Replies (Section 6.6 Rules 1, 2, and 6)

1. The sidecar asks `timeline-interest` for the actor of a `Create`, as before. When no account follows the actor, the sidecar reads only the object that is in the activity, with a loader that refuses each fetch. The activity becomes a timeline event only when the object has a `Mention` tag with an actor of this server, has such an actor in `to` or `cc`, or has `inReplyTo` on this server. If not, it stays an inbox event, and Claire ignores it. The sidecar fetches no parent for an actor that no account follows.
2. `mentioned` is read for each `Create`, also from a followed actor. An `Announce` has an empty list.
3. Claire makes one item for each account that is an actor and that follows the actor, is in `mentioned`, or owns the published document in `in_reply_to` of the object. An item of the last two groups has `mention` = 1 and `in_timeline` = 1. An item that exists changes `mention` from 0 to 1 only.
4. The domain blocks and the limits of Section 18 apply. A mention that is not public is not stored (`not_public`).
5. Rate limit: for an account that does not follow the author, Claire counts the mention items of the account from the domain of the author in the last hour. At `mention_rate_per_hour` (reading settings, default 100) the account gets no item. When all accounts of the event are at the limit, the decision is `ignored` with the reason `rate_limited`. A followed author has no limit.

### 22.4 Reactions to Own Objects (Section 6.6 Rules 3 and 4)

1. A `Like`, an `Announce` whose object is on this server, and an `Undo` of one stay inbox events. The sidecar does not fetch the object. For an `Undo`, `object_type` is the type of the activity that is undone, and that activity must be in the `Undo`.
2. Claire applies the event when `object_iri` is `{origin}/ap/objects/{public_id}`. A new reaction needs a published document whose account is an actor (regardless of `profile_public`, decision GD8, Section 3.1) and whose theme is public; Claire stores the actor one time for each object and kind. An `Undo` deletes the row of the same actor in all states of the object. A repeated activity and a repeated `Undo` give `accepted` and change nothing.
3. An object path without an object gives `ignored` with the reason `no_object`. An object of another server gives `unsupported_type`, as before. The check of the domain blocks comes first.
4. A reaction makes no item. The counter of an object is the number of its rows; `GET /api/federation/objects` gives `likes` and `announces`.

### 22.5 Automatic Notice for a Non-Public Message (Section 6.2 Rule 4)

1. A `Create` of an object that is not public and that mentions or addresses an account goes to Claire with `public: false`, without content, with `mentioned`, `actor_type`, and `in_reply_to`.
2. For each account in `mentioned` that is an actor, Claire counts the message in `federation_auto_replies`. Claire answers with one notice for the account when the sender has no row, or when `auto_reply_hours` (reading settings, default 24) are over since the last notice.
3. Rules that stop a loop: no notice when `actor_type` is `Service`, `Application`, or null; no notice when `in_reply_to` is the ID of an automatic notice of this server (`{actor}#auto-replies/...`); no notice for a blocked domain (the event is `rejected` before this step). Such a message is not counted.
4. The text is the catalog key `federation.auto_reply.text` in the locale of the account (`en` or `ko`), else the server locale (`CLAIRE_LANG`), else English. `content` is one paragraph of escaped text.
5. The sidecar sends each notice at once: `Create` of a `Note` from the actor of the account, with the ID `{actor}#auto-replies/{digest}` (the first 16 bytes of the SHA-256 of the object ID, hexadecimal), `inReplyTo` = the object, `to` = the sender only, a `Mention` of the sender, and `content` with `contentMap`. The `Note` is not public and not in the outbox collection.

### 22.6 View

- The stream "Mentions and replies" of the client view (filter `mention=1`) shows the items of Section 22.3. An item has the badge "Mention".
- Below the streams, the client shows the number of non-public messages (`synd.client.private_messages`) when it is more than 0.
- In the knowledge base view, a published document shows its counters (`synd.kb.reactions`) in the list. The client script reads them with the published documents (`GET /api/federation/objects`).

### 22.7 Differences from the Design and Limits

- The automatic notice is not a task of the client outbox (`auto_reply` in design Section 5.2). Claire gives the notice in the decision of the event, and the sidecar sends it in the same inbox run, the same pattern as `Accept(Follow)`. Reason: the notice needs the sender and the object ID at one time, and Claire must store no data of the message other than the sender and the time. Limit: when the sidecar stops between the decision and the handoff to its queue, that notice is lost, and the sender gets the next one after `auto_reply_hours`.
- The ID of a notice is a fragment of the actor ID. A remote server cannot fetch the `Note` by its ID.
- The counters are not columns of `federation_objects` (design Section 6.6 rule 3). They are the number of rows in `federation_object_reactions`. Reason: the object table is in `claire.db`, and the reactions are in `client.db`; one file has the full state.
- `federation_object_reactions` has the column `account_id`, which design Section 7.1 does not have. The account purge needs it.
- The rows of a retracted document stay until the account purge. The object number is not used again, so no list shows them.
- An actor of this server in `to` or `cc` counts as a mention, also without a `Mention` tag.
- The mention rate limit counts stored items. An item that the author deleted is not in the count.
- `count` in `federation_auto_replies` is the number of non-public messages of the sender, also those without a notice. The client shows the sum; it has no reset. The rows have no cleanup before the account purge.
- A message from a `Service`, an `Application`, or an actor of an unknown type is not counted.
- An `Undo` that has only the ID of the undone activity is ignored: the sidecar cannot read the type.
- The counters of own notes are in Section 25.5 (unit FP4-9).

Tests: `tests/test_e2e_federation_interactions.py` (mentions, rate limit, reactions with `Undo`, automatic notice), `tests/test_federation_routes.py` (contract 1.4 fixtures), `tests/test_client_db.py` (purge), `sidecar/fedify/tests/timeline_test.ts` (the mention in the object, no fetch for an actor that is not followed, reactions as inbox events, delivery of the notice), `sidecar/fedify/tests/internal_api_test.ts`.

## 23. Feed View (Unit FP4-F3)

Design: [`FEDERATION_REMOTE_READING_DESIGN.md`](../design/FEDERATION_REMOTE_READING_DESIGN.md) Sections 1.3 rule 7, 4.4, and 8. Code: `src/bible/static/js/syndication_feeds.js` (view), `src/claire/api/accounts_routes/feeds.py` (routes), `src/claire/feeds/discover.py` (discovery), `src/claire/store/feeds.py` (store), `src/claire/api/usercontent.py` (render), `src/claire/api/server.py` (ingest of one item). The unit has no schema change: `feed_items` had `unread`, `starred`, `linked_kb_id`, and `linked_doc_id`.

### 23.1 Routes

All routes are for the owner of the account, in single mode and in network mode (`_any("owner")`). An item of another account gives 404.

| Method | Path | Answer |
| :--- | :--- | :--- |
| `GET` | `/api/feeds/items/{item_id}` | `{"item"}`: the keys of the list, `has_body`, and `render_url`. |
| `POST` | `/api/feeds/discover` | Body: `url`. `{"url", "feeds": [{"url", "title", "format", "subscribed"}], "error"}`. The address is a feed (one entry), or a page whose `<link rel="alternate">` elements with a feed type give the entries (20 at most). `error` is the reason when the address gave no body (for example `http_404`, `blocked_address`). 400 `invalid_url`. |
| `POST` | `/api/feeds/items/{item_id}/ingest` | Body: `theme` (a theme reference, as for `POST /ingest`; `kb_id` is the same value). Starts the URL ingest of the item `url` into a theme of the caller, with the rules of the timeline route (Section 19.1). The answer is the ingest report with `linked`. 409 `item_without_url` for an item without a link. |
| `GET` | `/render/feed/{item_id}?t={token}` | The body of one item. On the `usercontent` host; on the app origin only when the server has no `usercontent` host. |

Changes of the routes of Section 15.3:

- An item of `GET /api/feeds/items` has three more keys: `text` (plain text of the summary, else of the content; the tags are removed on the server, 400 characters at most), `linked` (`{"kb_id", "document_id"}` or `null`), and `timeline_item_id`.
- `PATCH /api/feeds/items` also sets the state of the timeline items with the same address (Section 23.3).
- `GET /media/remote/{url_hash}` on the app origin (Section 21.3) is open in single mode too, because the body of a feed item has media.

### 23.2 Rendering

1. Feed HTML is not trusted. No route puts it into a page of the app origin, and the view never puts it into the DOM: the list shows `text` and the title as characters.
2. The body is `content`, or `summary` when the item has no content. The render makes each relative `href` and `src` absolute (base: the item address, else the site address, else the feed address) and then uses the same functions as a remote post (Section 19.2): `sanitize_remote_html`, the media proxy addresses for `img`, and `remote_item_response` with the same policy and `sandbox`. The view puts the page in an `iframe` with the same `sandbox` value.
3. The viewing token has the kind `feed` and binds `(account_id, item_id, exp)` (one hour). A token of the kind `remote` is not valid for a feed item, and the reverse. A token that is absent, expired, or of another item gets 404.
4. With a `usercontent` host the path on the app origin gives 404. Without one, the path on the app origin needs the session of the owner of the item and the token.

### 23.3 Merge by URL with the Timeline

A feed item and a timeline item of the same account are the same post when the `url` of the feed item is the `url` or the `object_iri` of the timeline item.

- The feed item has `timeline_item_id`. The view shows the mark "in timeline" and the action "open in timeline".
- The read state and the star are one state: a change of the feed item changes the timeline item, and `PATCH /api/federation/timeline/{item_id}` changes the feed item. "Mark all as read" of a feed does the same.
- The ingest of one of the two gives the document link to the other, when the other has no document.

### 23.4 View

- The client view (stage 1) has the folder "Feeds" in its tree: "all feed items", "starred feed items", each folder with its feeds, then the feeds without a folder, each with its unread count. A feed whose last poll failed has the warning icon and the reason as its title.
- Subscribe: the form takes the address of a feed or of a site (without a scheme, `https://` is added) and an optional folder. One found feed is added at once; for more feeds the owner selects one. A new feed is polled at once. The tools are "poll all feeds now", OPML import (a file, 1 MiB at most), and OPML export.
- The list pane and the reader pane are those of the timeline. A feed scope takes them; a stream of the timeline gives them back. The list has "unread only", "mark all as read", and older items by a cursor.
- Actions of an item: star, read or unread, "share link", "take into knowledge base" (the dialog of Section 19.3 with the feed route), and, for an item with a document, "open document" and "publish". Opening an item marks it as read. The keys `j`, `k`, and `s` work as in the timeline list.
- The client view has the stream tree, the follow tree, and the feeds in both server modes. The stage bar adds the unread count of the feeds only when it is above 0.
- The texts are the catalog keys `synd.feeds.*` in English and Korean.

### 23.5 Differences from the Design and Limits

- "Share" is a new note with the link (unit FP4-9, Section 25.6). Without the compose dialog (a credential that is not `owner`) it is the share sheet of the device (a touch device) or a copy of the address to the clipboard.
- The merge keeps the two rows. The post shows in the feed list and in the timeline, with one state and one document link. The lists are not one list, thus no row is hidden.
- The merge is by exact address. Two addresses of the same post that differ (a redirect, a query part) do not merge.
- The discovery finds feeds only. It does not look for an ActivityPub actor of the same site and does not offer a follow in place of the feed.
- No route to rename a feed or to move it to a different folder, no WebSub subscription, no auto-ingest rule, no retention run for feed items (as in Section 15.6).
- The media cleanup (Section 21.4) counts only timeline items as users of an entry. An entry of a feed item goes at the daily cleanup and comes back at the next render.
- A server with a `usercontent` host and no `media` host shows no image in the body of a feed item (Section 21.2 rule 5).
- `GET /api/feeds/items/{item_id}` and `POST /api/feeds/discover` are not in the design. The reader and the subscribe form need them.

Tests: `tests/test_e2e_feed_view.py` (a local site and feed server: discovery, subscribe, poll, read with the render on the two origins, star, ingest; network mode: merge by URL and account isolation), `e2e/feed_view.spec.js` (the view in a browser), the route matrix in `tests/test_route_surface_contract.py` and `tests/test_api_security.py`.

## 24. Thread Fetch (Unit FP4-6)

Design: [`FEDERATION_REMOTE_READING_DESIGN.md`](../design/FEDERATION_REMOTE_READING_DESIGN.md) Sections 5.2 (`fetch_context`), 6.5 rules 4 to 6, 10, and 12.1 (RT6). Data: no schema change (`client.db` stays at its version; the task is a row of `federation_client_outbox`). Contract: 1.5. New sidecar dependency: `@fedify/backfill` (MIT; version in Section 9.3), in `deno.json`, `deno.lock`, and `THIRD_PARTY_LICENSES.md`.

### 24.1 Routes

| Method | Path | Function |
| :--- | :--- | :--- |
| `POST` | `/api/federation/timeline/{item_id}/context` | Owner, both server modes (`ROUTE_POLICY`). No body. Makes the `fetch_context` task for the thread of the item. Answer `{"state", "pending"}`: `queued` (a new task, status 202), `recent` (no task was made, status 200), or `off` (status 200). `pending` is true while a task of the thread waits for the sidecar. An item that the caller does not have gives 404 `item_not_found`. |
| `GET` | `/internal/federation/v1/context-tasks` | Query `limit` (1 to 50, default 2). Gives a lease (300 seconds) on the oldest `fetch_context` tasks of the accounts that are actors: `{"tasks": [{"id", "actor_public_id", "object_iri", "max_items", "max_depth", "created_at", "lease_until"}]}`. `max_items` is `context_max_items`, and `max_depth` is `context_depth`. |
| `POST` | `/internal/federation/v1/context-objects` | Body `{"task_id", "objects"}`: `objects` has 1000 normal forms at most (the shape of Section 18). Answer `{"decision", "reason", "stored", "refused"}`. 404 when `task_id` is not a `fetch_context` task that waits. |

The sidecar acknowledges a task with `POST /client-tasks/{id}/ack` (Section 17), with `actor` null.

### 24.2 Task Rules (Claire)

1. The client view asks for the fetch each time the owner opens an item (rule 4 of design Section 6.5).
2. The start object of a task is the top stored item of the reply chain of the item (`target_iri`). `ref_id` is the item.
3. No task is made (`recent`) when a `fetch_context` task of the account waits, or was made less than `context_refetch_minutes` ago, for a start object that is one of the stored items of the same thread. The task rows have the time (`created_at`): there is no other record of the last fetch. A task that was rejected counts also, so that a server that failed gets no second request in that time.
4. No task is made (`off`) when `context_fetch` is `off`, when `context_max_items` is 0, or when the account is not an actor (the sidecar takes only the tasks of actors).
5. `context-tasks` rejects a task at the lease with `context_fetch_off` when the admin set the fetch to off after the owner made the task.

### 24.3 Fetch Rules (Sidecar, `sidecar/fedify/src/context.ts`)

1. The sidecar has a loop for the thread fetches that is separate from the loop of the other tasks (`main.ts`): each 5 seconds, 2 tasks at most in one call, one call at a time.
2. Each request uses the document loader of Fedify with the key of the account. That loader refuses a private network address (Section 11). No request goes to this server or to a blocked domain.
3. The sidecar reads the FEP-7888 `context` of the start object as a collection (FEP-f228) with `@fedify/backfill` (strategy `context-auto`: objects, or `Create` activities with their objects), and the reply tree (strategy `reply-tree`): the `inReplyTo` parents and the `replies` collections with their `first` and `next` pages, `max_depth` levels at most. It merges the two results (since phase E7a, [`DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md`](../design/DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md) Section 5.11 F: Mastodon gives a `context` that is not a useful collection and a complete reply tree). Before, the reply tree was read only when the `context` gave no object.
4. Limits of one task: `max_items` objects, `3 × max_items + 20` requests, and 120 seconds. After a limit, the objects that the sidecar has go to Claire.
5. An object in a collection document is not used as it is. Each object that goes to Claire comes from a document on the origin of its own ID (the sidecar reads it again when it was in a collection of a server), is a public post (`Note`, `Article`, `Page`, `Question`), and has an author on the same origin. The author profile comes from the actor document; without it, the profile has the ID only.
6. The objects go to Claire in parts of 50 objects and 512 KiB at most (the body limit of the internal API is 1 MiB). Then the sidecar acknowledges the task: `handed_off`, or `rejected` with `object_not_found` (the start object is not an available post), `no_actor_key`, or the reason of Claire.

### 24.4 Storage Rules (Claire, `context-objects`)

1. The answer is `rejected` when the account of the task is not an actor (`not_an_actor`), or when `context_fetch` is `off` (`context_fetch_off`).
2. Claire reads `context_max_items` objects at most of one request. Each object must pass the rules of a `Create` (Section 18): a permitted remote address of the object and of the author, no blocked domain for these two hosts, and the size limits.
3. Only an object of the thread is stored: it has the `context` of a stored item of the thread, it is a reply to an object of the thread, or an object of the thread is a reply to it (also through other objects of the same request).
4. Each stored object is an item of the account that asked, with `in_timeline` = 0 and no announcer. An item that exists keeps its content and its state. The render route sanitizes the HTML, as for each item.
5. `stored` is the number of new items. `refused` is the number of objects that Claire did not take.

### 24.5 View

- After the detail of an item is in the reader, `syndication_client.js` sends the `POST`. While `pending` is true, the reader shows the note `synd.client.thread_fetching`, and the script sends the `POST` again each 3 seconds, 10 times at most. Then it reads `GET /api/federation/timeline/{item_id}` again and makes the reader again only when the thread has other items.

### 24.6 Differences from the Design and Limits

- The sidecar takes the tasks with `context-tasks`, not with `client-tasks`. Reason: the task has limits and no activity, and one fetch can make many requests; a separate call and a separate loop keep the follow tasks quick. The acknowledgement is the same call as for the other client tasks.
- The design names one internal endpoint (`context-objects`). `context-tasks` is not in the design.
- No setting `context_max_requests` (RT6 result). The request limit comes from `context_max_items`. Reason: one more value for the admin has no use before a real server shows a need.
- The reply tree runs when the context collection gives no object, also when the object has a `context` that is not a collection (the RT6 result says "no `context`"). Reason: the `context` of many servers is an address without a collection.
- The public route `POST /api/federation/timeline/{item_id}/context` is not in the route table of design Section 5.3. A `GET` of the thread makes no task.
- The limit `context_max_items` applies in the sidecar to one task. Claire applies it to each `context-objects` request, not to the sum of the requests of one task.
- An object that comes in an earlier request than the object that links it to the thread is not stored, when it has no `context` of the thread.
- A task of an account that stops being an actor waits until the account is an actor again. While it waits, no new task of that thread is made.
- The thread view shows 200 items at most (Section 19), also when the fetch stored more.
- A fetched item has `in_timeline` = 0. The retention run deletes it when it is older than the retention, unless it is the parent of an item that stays (Section 27.4).
- The Deno tests have no network permission. The remote servers of the tests are in the test process (a replaced `fetch`), as in the other sidecar tests, not a listener on a local port.

Tests: `tests/test_e2e_federation_thread_fetch.py` (a real app and the signed internal API: task, no second task in the refetch time, lease, storage rules, limits, the switch, the actor rule), `tests/test_federation_routes.py` (contract 1.5 fixtures `context_tasks.json` and `context_objects.json`), the route matrix in `tests/test_route_surface_contract.py` and `tests/test_api_security.py`, `sidecar/fedify/tests/context_test.ts` (context collection with pages, reply tree, limits, blocked domain, objects of other origins, parts), `sidecar/fedify/tests/internal_api_test.ts` (fixtures), `e2e/federation_client.spec.js` (the note and the new thread in a browser).

## 25. Outbound Interactions (Unit FP4-9)

Design: [`FEDERATION_REMOTE_READING_DESIGN.md`](../design/FEDERATION_REMOTE_READING_DESIGN.md) Sections 5.2 to 5.4, 6.6, 7.1, 8, 10, and 11 (RS10), and the results RT7 and RT8. Data: `client.db` version 5. Contract: 1.6. Quotes (Section 5.4 rules 5 and 6) are unit FP4-9Q.

Code: `src/claire/federation/notes.py` (text to HTML), `src/claire/store/federation_notes.py` (store), `src/claire/api/accounts_routes/federation_notes.py` (routes of the owner), `src/claire/api/federation_note_routes.py` (internal routes), `sidecar/fedify/src/notes.ts` (the `Note` and the handoff of the tasks), `src/bible/static/js/syndication_compose.js` (view), `src/bible/static/js/mention_field.js` and `src/claire/federation/lead_mentions.py` (the mention field and the mention row, Section 25.7).

### 25.1 Routes

All routes are for the owner of the account, in both server modes. A note, an edit, a favourite, a boost, and the removal of a favourite or a boost need an account that is an actor (`409 not_actor`), regardless of `profile_public` (decisions GD7 and GD8, Section 3.1). The delete of a note needs no actor. A note or an item of another account gives 404.

| Method | Path | Answer |
| :--- | :--- | :--- |
| `POST` | `/api/federation/notes` | Body: `content` (plain text), and optional `in_reply_to` (the ID of an item of the timeline) or `in_reply_to_object` (the address of a published object of this server, since phase E7d, or of a note of an account of this server that is not deleted, since 2026-11-26; Section 4.7), `summary` (content warning), `sensitive`, `language`. 201 `{"note", "item_id"}`. Errors: 400 `empty_content`, `content_too_long` (with `limit`), `summary_too_long`, `too_many_mentions`, `too_many_tags`, `invalid_language`, `invalid_mention`, `blocked_domain`; 404 `item_not_found`. |
| `PATCH` | `/api/federation/notes/{note_id}` | Body: one or more of `content`, `summary`, `sensitive`, `language`. 200 `{"note"}`. 404 `note_not_found`. |
| `DELETE` | `/api/federation/notes/{note_id}` | 200 `{"deleted": true, "id"}`. The account does not have to be an actor. 404 `note_not_found`. |
| `GET` | `/api/federation/mention-suggestions` | Query: `q` (the start of a handle, or of the name or a word of it; no case; 256 characters at most) and `limit` (1 to 20, default 8). 200 `{"suggestions": [{"handle", "iri", "name", "source"}]}` (Section 25.7). The account does not have to be an actor. 400 `invalid_request`. |
| `POST`, `DELETE` | `/api/federation/timeline/{item_id}/favourite` | 200 `{"item_id", "favourited", "boosted"}`. 404 `item_not_found`, 400 `blocked_domain`. An own post has the favourite and the boost too (Section 28.2 rule 6). |
| `POST`, `DELETE` | `/api/federation/timeline/{item_id}/boost` | The same answer. |

- `note`: `id`, `url` (the object ID), `in_reply_to`, `content` (the plain text), `summary`, `sensitive`, `language`, `tags`, `mentions` (handles, or the actor IRI of a mention without a handle), `published_at`, `updated_at`, `edited_at`, `likes`, `announces`.
- Each item of `GET /api/federation/timeline` and `GET /api/federation/timeline/{item_id}` has three more keys: `favourited`, `boosted`, and `note` (the own note of the item with its counters, or `null`).

Internal API (contract 1.6, prefix `/internal/federation/v1`):

| Method | Path | Answer |
| :--- | :--- | :--- |
| `GET` | `/notes/{public_id}` | Note record: `public_id`, `actor_public_id`, `type` (`Note`), `content` (HTML), `summary`, `sensitive`, `language`, `in_reply_to`, `audience`, `mentions` (`handle`, `iri`), `tags` (`name`, `href`), `published_at`, `updated_at`, `edited_at`. 404, or 410 `{"error": "gone", "gone_at"}` for a deleted note. The record is given while the account is an actor, regardless of `profile_public` (Section 3.1). |
| `GET` | `/interaction-tasks` | `tasks`: oldest first, each with `id`, `kind`, `actor_public_id`, `ref_id`, `object_iri`, `recipients`, `created_at`, `lease_until`. Query: `limit` (1 to 50, default 20). The lease rule is that of `/outbox-tasks`. |
| `POST` | `/interaction-tasks/{id}/ack` | Request: `result`, `error_code`, `mentions` (a list of `handle`, `iri`: the handles that the sidecar resolved). Response: `id`, `status`. |

- `GET /actors/{public_id}/outbox` gives the union of the published KB documents (whose personal KB is public) and the own notes that are not deleted, for all actors regardless of `profile_public`, in the sequence of the object number. Its shape did not change.
- The sidecar reads `/objects/{id}` first and `/notes/{id}` only after a 404.
- `GET /client-tasks` gives the kinds of contract 1.3 only. The seven kinds of this unit are in `/interaction-tasks`, with their own acknowledgement path.

### 25.2 Tables (`client.db` Version 5)

- `federation_notes`: key `public_id`, with `account_id`, `in_reply_to_iri`, `audience_iri`, `content_text`, `content_html`, `mentions_json`, `summary`, `sensitive`, `language`, `tags_json`, `edited_at`, `published_at`, `updated_at`, `deleted_at`. The migration adds the table and its index at the start of the process.
- The columns `favourited` and `boosted` of `federation_timeline_items` (version 2) and the task kinds of `federation_client_outbox` (version 1) were there. `federation_object_reactions` did not change.
- Number space (RT7): a note number comes from the same generator as an object number, with the label `federation_notes`. The route refuses a number that `federation_objects` or `federation_tombstones` of `claire.db` has, and takes the next one.
- A deleted note keeps its row: `deleted_at` has the time, and the text, the HTML, the content warning, and the tags are empty. The reply target, the audience, and the mentions stay for the `delete_note` task.
- The account purge deletes the notes of the account and writes a tombstone of the kind `object` for each one in `claire.db` (`purge_account_of_claire_db`), so that the object path gives 410 after the purge.

### 25.3 Notes (Section 5.4 Rules 1 to 3 and 7 to 12)

1. The owner gives plain text. `render_note` (`src/claire/federation/notes.py`) trims control characters (`\n` and `\t` stay), splits `<p>` paragraphs on blank lines (including lines with only spaces or tabs), joins single line breaks with `<br>`, escapes text, and formats links, mentions, and hashtags:
   - Links (`http://` / `https://`): strip trailing sentence punctuation while keeping balanced parentheses and brackets (`(...)`, `[...]`, `{...}`), validate dotted hosts with `urllib.parse.urlsplit`, and emit standard `<a href="..." rel="nofollow noopener noreferrer" target="_blank">...</a>`.
   - Mentions (`@name@host`): follow Microformats2 (`h-card`, `u-url mention`) and Fedify Pragmatics (`https://fedify.dev/manual/pragmatics`). Known actor IRIs emit `<span class="h-card"><a href="..." class="u-url mention" rel="nofollow noopener noreferrer">@name@host</a></span>`; unresolved mentions emit `<span class="h-card">@name@host</span>`.
   - Hashtags (`#tag` or fullwidth `＃tag`): accept Unicode word runs (`\w+`, max 100 chars) that contain at least one Unicode alphabetic character (rejecting `#123` or `#___`), preserve original casing in visible HTML `<a href="..." class="mention hashtag" rel="tag nofollow noopener noreferrer">#tag</a>` per Microformats2 / Fedify Pragmatics (`rel="tag"`), and normalize with Unicode UAX #15 NFKC lowercase (`normalize_hashtag`) for `href` (`{origin}/tags/{normalized}`) and `Hashtag` tag deduplication (Unicode UTS #58).
   - Quote inline (`quote_url`): emit `<p class="quote-inline">RE: <a href="..." rel="nofollow noopener noreferrer" target="_blank">...</a></p>`.
   - Sanitization (RS10): `nh3.clean` runs with `tags={"p", "br", "a", "span"}`, `attributes={"a": {"href", "class", "rel", "target"}, "span": {"class"}, "p": {"class"}}`, `url_schemes={"http", "https"}`, and `link_rel=None` so explicit `rel="tag ..."` values stay intact. The limit is `note_max_chars` of the reading settings; a note has 16 mentions and 32 hashtags at most; a content warning has 500 characters at most.
2. A reply has `in_reply_to_iri` = the object of the item. The mentions of a note are exactly the handles in its content (the mention line and the text). The compose dialogs start a reply with the author of the parent as the first chip (Section 25.7 rule 3); when the owner removes the chip, the author of the parent is not a mention: no `Mention` tag and no entry in `cc`. The reply still goes to the inbox of the author of the parent: the `note`, `update_note`, and `quote_request` tasks give it in `recipients` (after the author of the quoted object), and the `delete_note` task adds it to its recipients (`federation_note_routes._reply_author`: the author of the item, else the account of this server that owns the object or the note; not the own actor, not a blocked domain). This is the delivery of Mastodon to the account that a post replies to. A reply to an own note has no mention of the own account. A note from before 2026-12-02 can have a mention of the parent author without a handle; an edit removes it when the text does not have the handle.
3. A mention with an actor that Claire knows is a link: the handle that the owner gave for a follow, or the handle of the author of an item of the account. Other handles are text until the sidecar resolves them (rule 6 below). A mention on a blocked domain is refused (`blocked_domain`).
4. The group of a thread (FEP-1b12): when a `Group` that the account follows announced the parent item, the note has that group as `audience_iri`.
5. Language: the value of the request. Without one, a new note runs deterministic mechanical detection (`src/claire/translation/detect.py::detect_language`; `src/claire/api/accounts_routes/federation_notes.py::_detect_note_language`) with no preferred-language or locale fallback (`language` is `NULL` when indeterminate). On edit, an explicit `null` or `""` clears `language` to `NULL`; omitting `language` re-detects when `content` changed and otherwise keeps the note's current `language`. A content warning sets `sensitive`.
6. The note, its item of the timeline, and its `note` task are in one transaction of `client.db`. The item has the own actor as the author, `in_timeline` = 1, and `unread` = 0; the thread view shows it (rule 9). The render route sanitizes its HTML as the HTML of a remote server (Section 19.2).
7. Sidecar, task `note`: it reads the record, resolves each mention (WebFinger for a handle, a signed fetch for an IRI), and sends `Create` with the ID `{object}#create`. The `Note` has `inReplyTo`, `to` = the public collection, `cc` = the followers collection, the mentioned actors, and the group, a `Mention` tag for each resolved actor, a `Hashtag` tag for each hashtag, `summary` with `sensitive` (and `summaryMap` when the note has a language, Section 40.1), `content` with `contentMap` (RT8), and `audience`. Recipients: the followers, the mentioned actors, the group, and the actors of `recipients` of the task (the author of the parent of a reply, rule 2). A handle that does not resolve and an actor on a blocked domain get no tag and no delivery.
8. The acknowledgement gives the resolved actors to Claire. Claire refuses an actor on a blocked domain, stores the others in `mentions_json`, and makes the HTML again with their links (the note and its item).
9. Edit: `PATCH` changes the fields, sets `edited_at`, changes the item, and makes an `update_note` task. The sidecar sends `Update` with the ID `{object}#updates/{updated_at in milliseconds}`; the `Note` has `updated`. The view shows "edited".
10. Delete: `DELETE` makes the row the tombstone, deletes the item, and makes a `delete_note` task, in one transaction. The sidecar sends `Delete` with a `Tombstone` (ID `{object}#delete`) to the followers and to the actors of the mentions, the audience, the quoted object, and the parent of a reply that Claire knows. `GET /ap/objects/{id}` gives 410 with a `Tombstone` whose `formerType` is `Note`.
11. Object path: one dispatcher in the sidecar serves the published documents (`Article`) and the notes (`Note`) at `/ap/objects/{id}`. The `Note` of the path has the mentions that have an actor IRI; the path makes no request to a remote server. The outbox collection has one `Create` for each note.
12. A task of an account that is not an actor waits (rule 11 of the design). For every federation actor, regardless of `profile_public`, `lease_interaction_tasks` leases all `INTERACTION_KINDS` (`REMOVAL_KINDS` is removed; decisions GD7 and GD8, Section 3.1). A `note` or `update_note` task of a note that the owner deleted before the handoff is `rejected` (`note_removed`).
13. A reply of an account of this server to an object of another account of this server gives the author an item with `mention` 1 and the notification `ap_mention`, as a reply of another server does. Since RD30 (Section 2.1) the delivery of the note does it, not the route: the note goes to the inbox of the author of the parent (rule 2; also for `in_reply_to_object`, and also when the reply does not mention the author), the loopback delivers the `Create`, and the timeline event makes the item and the notification (a reply to an own object or note is a mention for its owner, Section 6.6 rule 1). The label of `ap_mention` is the handle of the author of the object (`actor_label`). Test: `tests/test_local_federation.py`.

### 25.4 Favourite and Boost (Section 5.4 Rule 4)

1. `POST` sets `favourited` or `boosted` of the item and makes a `like` or `announce` task with the object IRI as `target_iri` and the item ID as `ref_id`. `DELETE` clears the value and makes the `undo_like` or `undo_announce` task. A request that changes nothing makes no task.
2. The activity ID is `{actor}#likes/{n}` or `{actor}#announces/{n}`; `n` is the ID of the `like` or `announce` task. The `Undo` has `{...}/undo` and the same `n`: Claire finds the last `like` or `announce` task of the same account and object. A favourite after an undo is a new activity.
3. `Like` goes to the author of the object only. `Announce` is public and goes to the followers and the author.
4. An item that is gone, or an author or object on a blocked domain, makes the task `rejected` (`item_removed`, `blocked_domain`) before the handoff. When a `like` or `announce` task is `rejected` (also by the sidecar: `actor_not_found`), the item loses the value.
5. An own post has the favourite and the boost, as each other post (since 2026-12-01; the refusal 409 `own_item` was a decision of an agent, not of the owner, and does not exist now). The `Like` and the `Announce` go to the own inbox through the loopback (Section 2.1).

### 25.5 Counters of Own Notes (Section 6.6 Rules 1, 3, and 4)

- A `Like`, an `Announce`, and the `Undo` of one for the object path of a note use `federation_object_reactions`, as for a published document (Section 22.4). A new reaction needs a note that is not deleted and whose account is an actor, regardless of `profile_public` (unlike a published KB document, which also requires a public personal KB; Section 3.1).
- A public `Create` whose `inReplyTo` is an own note is an item with `mention` = 1 for the owner of the note, and a reply to an own note passes the timeline rule.
- `note.likes` and `note.announces` of an item are the numbers of rows.

### 25.6 View

- An item of the list and each post of the reader have the controls reply, favourite, and boost. An own note has reply, edit, and delete, and shows its counters and "edited". The controls are line icons (`comment`, `heart`, `repeat`, `edit`, `trash`); the reader shows them with their text.
- The tool bar of stage 1 has "New note". One dialog serves a new note, a reply (it starts with the author as a mention chip, Section 25.7), and an edit: the mention field, text with a character count (of the content with the mention line), content warning, and language. An error of the route shows in the dialog.
- The view never puts note HTML into the page. The list shows plain text, and the body is in the sandbox frame of the reader.
- "Share link" of the feed view (Section 23.4) opens the dialog of a new note with the title and the address of the feed item, in both server modes. Without the compose dialog it is the share sheet or the clipboard.
- The texts are the catalog keys `synd.compose.*` in English and Korean.

### 25.7 Mention Field and Mention Row

1. Form of a note: the mentions are a first paragraph of their own, then the text. The client sends `content` = the mention line (`@a@host @b@host`), two line breaks, and the text. `render_note` makes the first paragraph with the mentions only (an `h-card` link with the class `u-url mention` for a known actor, else `@name@host` text until the acknowledgement of rule 8 gives the link), and the sidecar adds a `Mention` tag for each target. Other servers show a normal post that starts with the mentions. The route has no new field: the limits and the errors of Section 25.1 apply to the whole `content` (the mention line counts for `note_max_chars`; 16 mentions at most; `invalid_mention`, `blocked_domain`). A `@name@host` typed in the text is a mention as before.
2. Why the client makes the line (and not a `mentions` field of the route): `content_text` keeps the line, so the edit gets it back from `note.content` and shows the chips again (`ClaireMentionField.splitText`: the full handles at the start of the first block, before the first empty line, are the chips, and the text starts after them; the handles can be a line of their own or the start of a line with other words; a save writes the form of rule 1), and `PATCH` needs no new field. Other clients of the route do not change.
3. The mention field (`mention_field.js`, `ClaireMentionField.create`) is above the text field of each inline compose panel: `#panel-note-compose` of `/syndication` (`syndication_compose.js`), the inline new note panel of the User Home (`#uh-inline-note-panel`, `user_home_ap.js`), the inline compose panel of `ap_interactions.js`, and the inline compose panel of the 의견 tab (`silvercord_opinions.js`). It is an ARIA combobox with a listbox and removable chips: Enter or Tab selects the active option (or a typed full handle), the arrow keys move in the list, Escape closes the list only, Backspace on an empty input removes the last chip, a space or a comma after a full handle adds it, and Enter never sends the form. A typed full handle `@name@host` is always an option (the sidecar resolves it at send time). Text in the field that is not a handle stops the send with `post.mention.invalid`. A reply starts with the author of the parent as a chip (not for a reply to an own note; in the User Home not for the owner; a reply to the object of a Silvercord page starts with `actions.author_handle`). The server adds no mention (Section 25.3 rule 2): a removed chip means no mention of the author of the parent. The texts are the keys `post.mention.*` in English and Korean; the share page gets them too (`SHARE_KEY_PREFIXES`).
4. Suggestions (`GET /api/federation/mention-suggestions`, `store.federation_notes.mention_candidates`): only data that the server has, no network request. In this sequence: the follows of the account (`following`; the handle that the owner gave, else the handle of an item author with the same actor), its followers whose handle an item author gives (`follower`), the authors of the newest 500 items of its timeline (`timeline`), then the accounts of this server that are followers (`follower`) or have a public profile (`local`; `profile_public` controls discovery, Section 3.1). An actor is in the list one time. The own account, an actor without a known handle, and a handle or actor on a blocked domain are not in the list. A handle of this server whose authority has a port (a development server) is not a valid handle and is not in the list.
5. Mention row: where Claire shows a post whose first paragraph starts with mentions and that has text after them, the leading mentions show as a row of chips above the text, and the text does not repeat them. A mention is a link whose text is `@name` or `@name@host` (an `h-card` with `u-url mention`, or another link; not a hashtag link; `http` or `https` only) or a full handle `@name@host` as text, each optionally in `span` wrappers. Spaces and line breaks are between the mentions. The row stops at the first part that is not a mention, and a mention must have a space, a line break, or the end of the paragraph after it (`@name's` is text). This includes the usual reply form of Mastodon: when the first paragraph has text after the mentions, the text of that paragraph starts after them. A mention in the middle or at the end of the text, a first paragraph that starts with a hashtag link or other text, and a post with only mentions stay as they are. The server helper is `lead_mentions.split_lead_mentions`; the client helper for HTML that a page renders is `ClaireMentionField.splitHtml` (the same rule). Places: the sandbox frame of a post (`usercontent.remote_item_response`: a `p.cb-mention-row` with one `.cb-mention` for each mention, through the same sanitizer), the note page (`/silvercord/{token}` of a note), the 의견 tab (each opinion has `lead_mentions`, and `text` starts after the row; Section 4.7), the User Home timeline (client helper), and the list and the reader of `/syndication` (`lead_mentions` of an item: `usercontent.remote_item_list_fields`).
6. Content warning: the row stays visible above a closed warning. An item view gives `lead_mentions` also for a warned item (`text` stays empty). The row is above the warning in the list and the closed reader of `/syndication` (the open reader shows the row in the frame), above `details.uh-cw` of the User Home timeline, above `details.op-cw` of the 의견 tab, and above `details.ni-cw` of the note page.

### 25.8 Differences from the Design and Limits

- The tombstone of a deleted note is the note row (`deleted_at`) in `client.db`, not a row of `federation_tombstones` (design Section 5.4 rule 7). Reason: the delete, the item, and the task are in one transaction, and no transaction crosses files. Only the account purge writes tombstones of notes to `claire.db`.
- No table `federation_object_numbers` (RT7 proposal) and no change of `claire.db`. A note checks the numbers of the published documents; the publish of a document does not check the numbers of the notes. A collision needs the same millisecond and the same low 16 bits; then the object path gives the document.
- `federation_notes` of version 5 has no `quote_of_iri`, `quote_state`, and `quote_policy` (design Section 7.1). Unit FP4-9Q added them in version 6 with `ALTER TABLE ... ADD COLUMN` (Section 26.2). The table has `deleted_at`, which the design does not have.
- The tasks of this unit have their own internal endpoint and acknowledgement path, not `client-tasks`. Reason: the shape of a client task of contract 1.3 stays sealed, and the acknowledgement carries the resolved mentions.
- The `audience` of a reply is the group that announced the parent item, not the `audience` property of the parent object: the normal form of an item has no such field.
- A mention by a handle that Claire does not know has no link in the HTML of the first `Create`. The `Mention` tag has the actor. The object path and a later `Update` have the link.
- The address of a hashtag is `{origin}/tags/{tag}`. Claire has no page there: the address gives 404.
- An own note is an item with `in_timeline` = 1 also when it is not a reply (design rule 9 names a reply only), so that the owner sees the notes in the home stream. There is no route that lists the notes; a note whose item is gone has no control in the view.
- The ingest of an own note (design rule 10) does not work: the ingest of one item reads the address of the item (Section 19.1), and the object path of a note gives ActivityPub JSON only, not a page. An own note has no page on the app origin.
- The view has no input for hashtags: a `#tag` in the text is the hashtag. `tags` is not a field of the routes.
- `DELETE /api/federation/notes/{id}` needs no actor (the design table says so too); the favourite and boost routes need one for `POST` and `DELETE`.
- No media in a note and no poll (RD11). No retry state in the view: a task that the sidecar rejects (for example `actor_not_found` for a note) is visible in `federation_client_outbox` only.
- The display of a reply on a remote server is outside the range that the DrFed test stack confirms: DrFed records the delivery and its JSON-LD body and shows no post (RT8). Fedify is responsible for the interoperation with other server software.

Tests: `tests/test_e2e_federation_outbound.py` (reply, mentions, edit, delete with 410, group audience, favourite and boost with undo, counters, refusals), `tests/test_federation_note_routes.py` (contract 1.6 fixtures, the union of the outbox collection, `client.db` version 5, purge), `sidecar/fedify/tests/notes_test.ts` (the `Create` at a local test inbox with `inReplyTo` and a `Mention`, `Update`, `Delete`, `Like`, `Announce`, `Undo`, the object path, 410 with the `Tombstone`), `sidecar/fedify/tests/internal_api_test.ts`, `e2e/federation_compose.spec.js` (the controls in a browser), `tests/test_federation_mention_row.py` and `e2e/mention_field.spec.js` (Section 25.7), the route matrix in `tests/test_route_surface_contract.py` and `tests/test_api_security.py`.

## 26. Quotes (Unit FP4-9Q)

Design: [`FEDERATION_REMOTE_READING_DESIGN.md`](../design/FEDERATION_REMOTE_READING_DESIGN.md) Sections 5.2 (`quote_request`, `quote_authorize`, `quote_reject`, `quote_revoke`), 5.4 rules 5 and 6, 6.6 rule 5, 7.1, 8, and 11, and the result RT9. Protocol: FEP-044f. Data: `client.db` version 6 and `claire.db` version 24. Contract: 1.7.

Code: `src/claire/store/federation_quotes.py` (store), `src/claire/api/accounts_routes/federation_quotes.py` (routes of the owner), `src/claire/api/federation_quote_routes.py` (internal routes), `sidecar/fedify/src/quotes.ts` (the activities and the authorization), `src/bible/static/js/syndication_compose.js` (view).

### 26.1 Routes

All routes of the owner are in both server modes (`ROUTE_POLICY`). A request or an object of another account gives 404.

| Method | Path | Answer |
| :--- | :--- | :--- |
| `POST` | `/api/federation/notes` | Two more fields. `quote_of`: the ID of an item of the timeline that the note quotes. `quote_policy`: `public` (default), `followers`, `manual`, or `nobody`. New errors: 400 `invalid_quote_policy`; 404 `item_not_found` and 400 `blocked_domain` also apply to `quote_of`. |
| `PATCH` | `/api/federation/notes/{note_id}` | One more field: `quote_policy`. A request with `quote_policy` only does not set `edited_at`. |
| `GET` | `/api/federation/quotes` | `{"requests", "authorizations", "counts"}`. `requests`: the requests that wait for the owner. `authorizations`: the approved requests. 100 of each at most, newest first. `counts`: `pending` and `approved`, the numbers of all rows. |
| `PATCH` | `/api/federation/quotes/{quote_id}` | Body `{"state"}`: `approved` (from `pending` or `refused`), `refused` (from `pending`), or `revoked` (from `approved`). 200 `{"quote"}`. 404 `quote_not_found`, 409 `invalid_state` (with `state`), 409 `not_actor`, 400 `invalid_request`, 409 `quote_always_permitted` (`refused` or `revoked` for a quote of a published document). Works for every federation actor regardless of `profile_public` (decision GD8, Section 3.1). |

- One request of the list: `id`, `state`, `object` (`id`, `url`, `kind`: `note`, `document`, or `gone`; `text`: the start of the note or the title of the document; a document has `kb_id` and `document_id`), `quoting_object` and `quoting_actor` (addresses of the remote server), `authorization` (the public address of an approved request, else null), `created_at`, `updated_at`.
- `note` of an item has three more keys: `quote_policy`, `quotes` (the number of approved quotes of the note), and `quote` (`iri`, `state`, or null).
- Each item of the timeline has `quote`: null, or `iri` (the quoted object), `item_id` (the item of the account with that object, or null), and `state` (the quote state of an own note; null for a post of a remote actor).
- Each item of `GET /api/federation/objects` has `quotes`. A published document has no quote policy (Section 26.4 rule 3).

Internal API (contract 1.7, prefix `/internal/federation/v1`):

| Method | Path | Answer |
| :--- | :--- | :--- |
| `POST` | `/quote-events` | Request: `event_id`, `type` (`QuoteRequest`, `Accept`, `Reject`), `recipient_public_id`, `actor` (`iri`, `inbox`, `shared_inbox`), `object_iri`, `instrument_iri`, `authorization` (`iri`, `interacting_object`, `interaction_target`, `attributed_to`, or null), `verified_by`. Response: `decision`, `reason`, `state`. |
| `GET` | `/quote-authorizations/{id}` | `id`, `actor_public_id`, `object_public_id`, `quoting_object_iri`. 404, or 410 `{"error": "gone", "gone_at"}` for a revoked authorization. |

- Changed shapes: the normal form of an object (`timeline-events`, `context-objects`) has `quote`; the record of `/objects/{id}` had `quote_policy` until contract 1.18; the record of `/notes/{id}` has `quote_policy`, `quote` (the quoted object while the quote is `pending` or `approved`, else null), and `quote_authorization` (for an `approved` quote); a task of `/interaction-tasks` has `quote` (`request_iri`, `quoting_object_iri`, or null) and four more kinds.
- Public path of the sidecar: `GET /ap/quote-authorizations/{id}` gives the `QuoteAuthorization` (`attributedTo`, `interactingObject`, `interactionTarget` as IDs). A revoked authorization gives 410 with a native Fedify `Tombstone` whose `formerType` is `https://w3id.org/fep/044f#QuoteAuthorization`. A request that waits or that is refused gives 404. The reverse proxy rule for `/ap/` (Section 10) applies.

### 26.2 Tables

- `federation_notes` (`client.db` version 6, `ALTER TABLE ... ADD COLUMN`): `quote_of_iri`, `quote_author_iri` (the author of the quoted object), `quote_state` (`pending`, `approved`, `refused`, `revoked`, or NULL for a note without a quote), `quote_authorization_iri`, `quote_policy` (default `public`).
- `federation_quote_authorizations` (`client.db` version 6): `id`, `account_id` (the owner of the quoted object), `object_public_id`, `quoting_object_iri`, `quoting_actor_iri`, `request_iri` (the ID of the `QuoteRequest`), `state`, `created_at`, `updated_at`; unique `(object_public_id, quoting_object_iri)`. The account purge deletes the rows of the account.
- `federation_objects.quote_policy` (`claire.db` version 24) does not exist since version 49: a published document is always quotable ([`SCHEMA_VERSIONING.md`](SCHEMA_VERSIONING.md) "v49"). The policy of a note and its `update_note` task are in one transaction of `client.db`.
- `federation_timeline_items.quote_of_iri` (version 2) now has the quoted object of an inbound post and of an own note.
- The migrations run at the start of the process, add only what is absent, and keep unknown tables and rows.

### 26.3 Outbound Quote (Section 5.4 Rule 5)

1. `POST /api/federation/notes` with `quote_of` stores the note with the quoted object, its author, and the state `pending`, and makes one `quote_request` task (not a `note` task), in one transaction. The HTML of the note gets a last paragraph `RE:` with a link to the quoted object (class `quote-inline`), in all quote states.
2. Sidecar, task `quote_request`: it sends `QuoteRequest` (ID `{note}#quote-request`, `object` = the quoted object, `instrument` = the `Note`) to the author, and then `Create` of the note to the followers, the mentioned actors, and the author. The `Note` has `quote` and `quoteUrl` (Fedify writes `quoteUrl` also as `_misskey_quote` and `quoteUri`, RT9). When the author is not available, only the `Create` goes out, and the quote stays `pending`.
3. `Accept`: the sidecar sends a quote event when `objectId` of the activity is `{note}#quote-request` on this server. It never calls `getObject()` for the request (RT9). It reads the `QuoteAuthorization` in `result` with the loader of Fedify: an embedded object of another origin is fetched again. When the authorization is not available, the inbox run fails, and the sender tries again.
4. Claire makes the quote `approved` only when all these are true: the actor of the `Accept` is the stored author of the quoted object; the authorization is on the origin of that actor; `interactingObject` is the note; `interactionTarget` is the quoted object; `attributedTo` is absent or is that actor. If not, the decision is `rejected` (`not_the_author`, `invalid_authorization`), and the state does not change.
5. `Reject` of the request by the author makes the quote `refused`.
6. Revoke: a `Delete` whose object is the stored authorization, from the author, makes the quote `revoked` (the `Delete` comes as a timeline event). Claire never changes a quote state from a lookup (RT9).
7. Each change of the state makes an `update_note` task: the followers get `Update(Note)`. An `approved` quote has `quoteAuthorization`. A `refused` or `revoked` quote has no `quote` property; the link in the HTML stays. `edited_at` does not change.
8. A server that does not answer leaves the quote `pending`.

### 26.4 Inbound Requests (Section 6.6 Rule 5) and the Quote Policy (Section 5.4 Rule 6)

1. The sidecar sends a `QuoteRequest` whose object is on this server as a quote event, with the IDs of the object and of the quoting object (`instrument`). It fetches nothing.
2. Claire applies these checks in sequence: the addresses of the actor are permitted and not blocked; `quoted_object` checks that the object is a published KB document (account is an active actor in `actor_account_ids`, public KB, not hidden) or an own note that is not deleted (account in `actor_account_ids`; if not: `ignored`, `no_object`, and no answer goes out); the quoting object is on the host of the actor (`invalid_object`); the inbox is that of the owner or the shared inbox (`recipient_mismatch`); the rate limit (rule 6).
3. Policy: `public` → `approved`. `followers` → `approved` for a follower of the owner (`federation_followers`), else `refused`. `manual` → `pending`. `nobody` → `refused`. The default of a note is `public`. A published document is always quotable ([`DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md`](../design/DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md) Section 5.7): its policy is `public` and is not data (`store.federation.DOCUMENT_QUOTE_POLICY`), so each request for it is `approved` at once.
4. `approved` makes a `quote_authorize` task: the sidecar sends `Accept` (ID `{actor}#quote-accepts/{id}`) with the request by its ID and the `QuoteAuthorization` in `result`. `refused` makes a `quote_reject` task: `Reject` (ID `{actor}#quote-rejects/{id}`). `pending` makes no task: the request is in `GET /api/federation/quotes`.
5. A repeated request for the same quoting object keeps the decision and gets the answer again. A `refused` request becomes `approved` when the policy of now approves it; it does not become `pending` again. A request for a revoked authorization gets a `Reject`.
6. Rate limit: for a new request, Claire counts the requests of the account from the domain of the actor in the last hour. At `mention_rate_per_hour` (reading settings) the decision is `ignored` with `rate_limited`.
7. The owner approves or refuses a request for a note that waits, and can approve a refused request later (`PATCH /api/federation/quotes/{id}`). The owner cannot refuse or revoke a quote of a published document (409 `quote_always_permitted`); a retract of the document removes the object, and its authorization path then gives 404. Approving, refusing, and revoking a quote request for either a published KB document or an own note work for every federation actor regardless of `profile_public` (decisions GD7 and GD8, Section 3.1). The state and the task of the answer are in one transaction.
8. Revoke: `revoked` makes a `quote_revoke` task: `Delete` of the authorization (ID `{actor}#quote-revokes/{id}`) to the quoting actor. The authorization path gives 410 from the time of the change.
9. The authorization path gives the record only while the request is `approved` and `quoted_object` resolves the quoted object (for a published KB document: owner in `actor_account_ids`, public KB, not hidden; for an own note: owner in `actor_account_ids` and not deleted).
10. When the quoting actor deletes its object, Claire deletes its requests and authorizations.
11. A change of the policy of a note sends `Update` of the note (an `update_note` task). A published document always has `canQuote` with automatic approval for the public collection. A request that has no change makes no task. `canQuote` of the interaction policy (RT9): `public` → automatic approval for the public collection; `followers` → automatic approval for the followers collection; `manual` → automatic approval for the author and manual approval for the public collection; `nobody` → automatic approval for the author.

### 26.5 Quotes of Inbound Posts (RT9)

- The sidecar reads the quoted object of a `Note`, an `Article`, or a `Question` from the object document only: `quote` first, then `quoteUrl` (Fedify reads the keys `quoteUrl`, `_misskey_quote`, and `quoteUri` as that property). Only an HTTP address is used.
- Claire stores the address in `quote_of_iri` of the item. The view shows a link: it opens the item of the account with that object, or the address on its server.

### 26.6 View

- An item of a remote actor has the control "Quote" (line icon `quote`). The dialog of a note has the mode "Quote" and a list for the quote policy of the note (new note, reply, quote, and edit).
- An item that quotes has the badge "Quote". The reader shows the quoted post as a link, and for an own note the state of the quote. An own note shows the number of its approved quotes.
- The tree has the folder "Quote requests" when the account has requests that wait or approved requests: each request has the quoting actor, the text of the own object, a link to the quoting post, and "Approve" and "Refuse"; an approved request has "Revoke". The folder shows the number of requests that wait. The list loads with the poll of the timeline.
- The list of the knowledge base shows the number of approved quotes of a published document with the other counters. A published document has no quote policy control, and a quote request row of a published document has no control to refuse or revoke.
- The view puts no content of a remote server into the page: an address is text or a link (HTTP only), and the body of a post stays in the sandbox frame.
- The texts are the catalog keys `synd.quote.*` and `synd.compose.*` in English and Korean.

### 26.7 Differences from the Design and Limits

- `federation_notes` has two columns that design Section 7.1 does not have: `quote_author_iri` (only this actor can answer the request) and `quote_authorization_iri` (the revoke is the `Delete` of this address).
- `federation_quote_authorizations` has `account_id` (the account purge needs it, as in Section 22.7) and `request_iri` (the `Accept` and the `Reject` refer to the request by its ID), which the design does not have.
- No row of the kind `quote` in `federation_object_reactions`. The number of quotes of an object is the number of its approved rows in `federation_quote_authorizations`. Reason: the key of the reactions table has one row for each actor, and one actor can quote an object in more than one post. The `CHECK` of that table still permits the value.
- A note with a quote has one task (`quote_request`) for the request and the `Create`, as design Section 5.2 says; it has no separate `note` task.
- The quote events have their own internal endpoint (`quote-events`), not `inbox-events`. Reason: the event carries the quoting object and the authorization, and the shape of an inbox event stays sealed.
- An `update_note` task follows each change of a quote state, so that remote servers get the authorization or lose the quote. The design does not name this `Update`.
- A `Reject` from the author after an `Accept` also makes the quote `refused`. An `Accept` after a `Reject` makes it `approved`.
- The owner can approve a refused request later. The owner cannot change a revoked authorization; the quoting actor must delete its post and ask again with a new one.
- The quoting object of a request must be on the host of its actor. A server that keeps objects on another host than its actors gets `invalid_object` and no answer.
- A quote of an own note works as each other quote since 2026-12-01: the `QuoteRequest` goes to the own inbox through the loopback, and the quote policy of the quoted note decides (Section 28.2 rule 6).
- Claire does not fetch the quoting object. The owner sees its address and its actor, not its text.
- Claire does not verify the authorization of a quote in an inbound post: the view shows a link to the quoted object for each inbound quote.
- The rate limit of quote requests uses `mention_rate_per_hour`; there is no separate setting.
- When a domain block applies to the quoted object at the time of the handoff, no `QuoteRequest` goes out, the quote becomes `refused`, and the note is sent with the link only.
- The rows of a deleted note or of a retracted document stay in `federation_quote_authorizations` until the account purge; their authorization path gives 404.
- The native Fedify `Tombstone` of a revoked authorization serializes `formerType` as `https://w3id.org/fep/044f#QuoteAuthorization`.
- No retry state in the view: a task that the sidecar rejects (for example `actor_not_found` for a `quote_authorize` task) is visible in `federation_client_outbox` only. The request stays `approved`, and the authorization path serves it.
- The Deno tests have no network permission. The remote servers of the tests are in the test process (a replaced `fetch`), as in the other sidecar tests.
- The DrFed test stack confirms the outbound request and the note with the quote (Section 27.2). The approval, the refusal, and the revoke need a remote server that sends activities; DrFed 0.1.0 sends none, thus these are outside the range that the stack confirms. The tests with the signed internal API and the sidecar tests cover them.

Tests: `tests/test_e2e_federation_quotes.py` (a real app and the signed internal API: the quote states `pending`, `approved`, `refused`, and `revoked`; the four policies; the decisions of the owner; 410 after a revoke; the policy of a published document; untrusted input), `tests/test_federation_quotes.py` (contract 1.7 fixtures `quote_*.json`, the checks of an authorization, `client.db` version 6, `claire.db` version 24), `tests/test_federation_routes.py` and `tests/test_federation_note_routes.py` (the changed fixtures), the route matrix in `tests/test_route_surface_contract.py` and `tests/test_api_security.py`, `sidecar/fedify/tests/quotes_test.ts` (`QuoteRequest` and `Create` at a local test inbox, `Accept` with the `QuoteAuthorization`, `Reject` for a `nobody` object, `Delete`, the inbound activities as quote events, an authorization of another origin, the authorization path with 410, `canQuote`, the keys of an inbound quote), `sidecar/fedify/tests/internal_api_test.ts`, `e2e/federation_compose.spec.js` (the quote controls in a browser).

## 27. DrFed Test Stack, Retention Run, and Contract 1.8 (Unit FP4-10)

Design: [`FEDERATION_REMOTE_READING_DESIGN.md`](../design/FEDERATION_REMOTE_READING_DESIGN.md) Sections 10 (rules 1, 2, and 4) and 14 (unit FP4-10). Fedify is responsible for the interoperation with other server software; the check with a real remote server is DrFed; a limit of this document says "outside the range that the DrFed test stack confirms", and names no server software.

### 27.1 DrFed Test Stack (Development Test Only)

DrFed 0.1.0 (`@drfed/drfed`, license AGPL-3.0-only) is a test server for ActivityPub implementations: it makes test servers and actors, makes `Note` and `Article` objects, and records each delivery that arrives at an inbox (the activity type, the result of the signature check, and the JSON-LD body). It sends no activity to a remote inbox. It runs only as a separate program in a test container; no Claire Bible code links to it, and no Claire Bible image has it.

`tests/drfed/docker-compose.yml` and `tests/drfed_stack.py` start the stack. It is not a part of a deployment.

| Part | Rule |
| :--- | :--- |
| Image | `tests/drfed/Dockerfile`: `node:26-slim` with the npm package (DrFed needs Node.js 26 or later and has no official image). The account is made before the server starts (`drfed-account create --migrate`, then `drfed-server`), because PGlite gives the data directory to one process. |
| Networks | DrFed listens only on its address of the internal network `backend` and has no published port. A TLS gateway (nginx) is on `backend` and on `edge`. A client on `edge` reaches only port 443 of the gateway. DrFed is also on `edge` for its own requests (it reads the actor of a sender to check a signature). |
| Names | The root origin is `https://drfed.test`; each DrFed server is a subdomain. The service `dns` (dnsmasq) answers the root name and each name below it with the address of the gateway (`--address=/drfed.test/{gateway}`, with `--local` for an empty IPv6 answer). A container uses it with `dns:`. A Docker network alias cannot be a wildcard, and the name of a server is made at run time, thus a DNS service is the method. A test process on the host connects each such name to the gateway and keeps the name in the Host header and in the TLS server name. |
| TLS | Each start makes a private certificate authority and one certificate for `drfed.test` and `*.drfed.test`. The gateway sends the Host header as it came: DrFed selects the server from it and ignores the forwarded headers. |
| Automation | The helper does all steps with GraphQL (`/graphql` of the root origin), without the web UI: it asks for a login mail, reads the login link in the log of DrFed (`--mail-log-content`), completes the challenge, and makes one server with actors. |
| Claire side | The profile `claire` adds the Fedify sidecar of a Claire process as a container (image of `sidecar/fedify`, with the DNS service and the certificate authority as `DENO_CERT`). The Claire process runs on the host in the development environment; the sidecar reaches it through the Unix socket of its data directory. The public origin of Claire is `http://{gateway}:8080` (the development rule of `WebRuntimeConfig`: http and an IPv4 address); the gateway sends that port to the sidecar. |

Manual work: `python -m tests.drfed_stack up` shows the root origin, the server, the actors, the certificate authority, and the access token; `info` shows them again; `down` removes the containers, the networks, and the run directory (`.dev/drfed-test`, which Git ignores). The automatic scenarios run only with `CB_DRFED_TEST=1` (`CB_DRFED_TEST=1 pytest tests/test_drfed_docker.py`).

### 27.2 Scenarios (`tests/test_drfed_docker.py`)

| Group | Scenario |
| :--- | :--- |
| Stack | The helper signs in and makes a server with actors. Each name below the root resolves to the gateway, and only port 443 is open. An unknown certificate authority stops the connection. The gateway keeps the Host header. The actor, the WebFinger answer, and a public note are readable. |
| Follow | `POST /api/federation/following` with a handle of DrFed: the sidecar reads the WebFinger answer and the actor (TLS with the private authority, a private address), and the `Follow` arrives at the inbox with a verified signature. DrFed sends no `Accept`: the follow stays `pending`. |
| Published document | `Create` with the `Article` (title, share link, no body) and `Update` at a second publish arrive with a verified signature. The object is readable at its address. |
| Notes | A reply arrives as `Create(Note)` with `inReplyTo`, a `Mention` of the author of the parent, a `Hashtag`, the content warning, and `contentMap`. An edit arrives as `Update(Note)` with `updated`. A delete arrives as `Delete` with a `Tombstone`, and the object address gives 410. |
| Favourite and boost | `Like`, `Announce` (public), and `Undo(Like)` with the ID of the `Like` arrive with a verified signature. |
| Quote | `QuoteRequest` (the quoted object and the note as `instrument`) and the `Create(Note)` with `quote` arrive. DrFed sends no answer: the quote stays `pending`. |
| Thread fetch | The sidecar reads a note of DrFed for a `fetch_context` task. DrFed gives no `context` and no `replies` collection: the task ends and stores nothing. |

Each delivery is checked in the record of DrFed: status `received`, verification result `verified`, the key of the Claire actor, and the JSON-LD body.

Because DrFed sends no activity, a note of DrFed becomes an item of the timeline through a direct row in `client.db`, and the DrFed actor is a follower of the Claire account through a direct row in `claire.db`. All requests after that are real.

Outside the range that the stack confirms (DrFed 0.1.0 sends no activity to a remote inbox): the `Accept` of a follow, inbound posts of followed actors, inbound mentions, favourites, and boosts, the automatic notice, inbound quote requests, and the approval, the refusal, and the revoke of an outbound quote. The tests with the signed internal API (`tests/test_e2e_federation_*.py`) and the sidecar tests cover these paths. The display of a post on a remote server is also outside the range: DrFed shows no post.

### 27.3 Development Switch for Private Addresses (Contract 1.8)

Fedify refuses each document address that is not public (`UrlError: Invalid or private address`), also an address of a documentation range. The sidecar had no option for it (FS1), thus a Claire server could not read an actor of a server on the same host or network. Contract 1.8 adds `allow_private_addresses` to the config: true only when the environment is `development` and `CLAIRE_ALLOW_PRIVATE_NETWORKS` is on (the setting that the media proxy and the feed fetcher use). The sidecar then makes Fedify with `allowPrivateAddress`. In production the value is always false. A sidecar test fails when the option has a constant value or is in a second place. With the switch on, `ssrfGuardFetch`, `validatePolicyUrl`, and `pinnedFetch` still check each request and redirect hop: link-local (with `169.254.169.254`), the unspecified address, and the metadata addresses `100.100.100.200` and `fd00:ec2::254` (also as IPv4-mapped IPv6) stay blocked (`private_network.ts::isAlwaysBlockedAddress`; test `sidecar/fedify/tests/development_switch_test.ts`). Loopback stays permitted with the switch: a development server listens on a loopback address by default, and the self-check of the sidecar requests the public origin of its own server.

### 27.4 Retention Run

- `store.federation_client.expired_item_ids`: an item of the timeline goes when it is older than the retention of the server by `received_at`, is not starred, and has no ingested document. An own note that is not deleted keeps its item. An item with `in_timeline` = 0 that is the parent of an item that stays also stays, through all levels.
- The daily cleanup of the `api` process (`federation.media_proxy.run_cleanup_scheduler`) does the retention run first and the media cleanup after it, so that the media of the items that went go in the same cycle.
- `claire federation prune` shows `retention_days` and `expired_items` with the media numbers; `--apply` deletes.
- An ingested document is never deleted (RD17). Feed items have no retention run.

### 27.5 Differences from the Design and Limits

- The end-to-end test of the design row (one test for all functions in the two directions) is the group of the DrFed scenarios for the outbound direction and the fetches, and the unit end-to-end tests with the signed internal API for the inbound direction, the render, the media proxy, and the ingest of an item. DrFed 0.1.0 cannot do the inbound direction.
- The Claire side of the stack uses http for the public origin of Claire, because the development environment of Claire permits only http with an IPv4 address. The direction from Claire to DrFed uses TLS.
- The stack needs the two address ranges `172.31.251.0/24` and `172.31.252.0/24`; `CB_DRFED_EDGE_PREFIX` and `CB_DRFED_BACKEND_PREFIX` select other ranges.
- The first build of the stack reads the npm registry and the image registry.

Tests: `tests/test_drfed_docker.py` (10 scenarios, only with `CB_DRFED_TEST=1`), `tests/test_federation_retention.py` (the retention rules and the command), `tests/test_federation_routes.py` (the development switch), `sidecar/fedify/tests/sidecar_test.ts` (FS1).

## 28. Interactions with a Post by Its Address (2026-12-01)

Design: [`USER_HOME_ACTIVITYPUB_DESIGN.md`](../design/USER_HOME_ACTIVITYPUB_DESIGN.md) Section 5 (data graph, workflow graphs, decisions, Activity Intents). Data: no change of `client.db` and `claire.db`. Contract: no change of the internal API and of the sidecar.

Code: `src/claire/api/accounts_routes/post_interactions.py` (routes), `src/claire/federation/activity_intents.py` (WebFinger lookup of the intents), `src/claire/store/federation_client.py` (`list_timeline`, `count_timeline`), `src/claire/api/server.py` (`_home_viewer`), `src/bible/static/js/ap_interactions.js` and `src/bible/static/css/ap_interactions.css` (the shared controls), `src/bible/static/js/user_home_ap.js` (the User Home uses them).

### 28.1 Routes

| Method | Path | Access | Answer |
| :--- | :--- | :--- | :--- |
| `POST` | `/api/federation/posts/states` | owner of an account | Body `{"objects": [address, ...]}`, 100 addresses at most. 200 `{"actor", "states"}`. `actor`: the caller is an actor. `states`: one entry for each address that is an item of the caller: `item_id`, `favourited`, `boosted`, `starred`. An address without an entry has no state. The route makes no item. 400 `invalid_request`. |
| `POST` | `/api/federation/posts/item` | owner of an account | Body `{"object": address}`. 200 with the keys of one state: the item of the caller for the address. 404 `object_not_found`, 400 `invalid_request`. The route needs no actor. |
| `GET` | `/api/federation/intents` | public | Query `account` (`@user@host`, `user@host`, or `acct:user@host`). 200 `{"account", "host", "intents", "subscribe"}`. 400 `invalid_account`, 400 `blocked_domain`, 404 `account_not_found`. |

- The two `POST` routes give 404 to a caller without an account (`ROUTE_POLICY`: `_any`, `owner`).
- `GET /home-profile` has one more key: `viewer` = `{"account"}`. It is true when the request has a session of an account of this server. In the namespace of another account the principal is anonymous, thus the route reads the session cookie (`_directory_viewer_nav`). The data of the private-profile page (`#uh-bootstrap`) has the same key.

### 28.2 Rules

1. An address that is an item of the caller gives that item, also an inbound post of another server.
2. An address without an item gets one only when it is a public post of this server now: a published document object or a rendition object whose personal knowledge base is public and whose document is not hidden, or a note that is not deleted; the account of the post must be an actor. The item has the normal form of the 의견 tab (`Article` with the summary and the permalink, or `note_timeline_item`), `in_timeline` = 0, and `unread` = 0.
3. The like and the boost are the routes of Section 25.4 with the item. The reply and the quote are `POST /api/federation/notes` with `in_reply_to` or `quote_of` (Sections 25.3 and 26.3). The activities and the tasks did not change.
4. The bookmark (북마크) is `PATCH /api/federation/timeline/{item_id}` with `starred`. It makes no task. A bookmarked item stays through the retention run (Section 27.4).
5. `list_timeline` with the filter `starred` gives the bookmarked items also when `in_timeline` is 0, and `counts.starred` counts them. Thus a bookmark of a post of a User Home is in the bookmark stream of `/syndication`. The other streams did not change.
6. An own post has each interaction. The refusals 409 `own_item` of the favourite, the boost, and the quote routes do not exist now, and the inbox does not ignore a `Like` of the author of an object (a published document, a rendition object, or a note). The activities go to the own inbox through the loopback; the quote of an own note gets its `QuoteAuthorization` by the quote policy of the note. `tests/test_local_federation.py` confirms this with the real sidecar code.

### 28.3 Activity Intents of the Home Server of a Visitor (FEP-3b86)

1. `activity_intents.lookup` resolves remote WebFinger JRD through the sidecar (`fetch_via_sidecar` -> HMAC-signed `GET /internal/webfinger?resource=...` backed by `ctx.lookupWebFinger`) when `CLAIRE_FEDIFY_URL` is set (`docker-compose.yml` `api` service), and falls back to `guarded_client` HTTP reads (`3` redirects, `6` seconds, `256 KiB` at most) in standalone unit environments. An answer stays in the memory of the process for 10 minutes.
2. A link is used when it has `rel` and `template`; other properties are ignored. `intents` has the names `Like`, `Announce`, `Create`, `Object`, and `Follow` (`https://w3id.org/fep/3b86/<Name>`), the first link of each. `subscribe` is the template of `http://ostatus.org/schema/1.0/subscribe`.
3. A template is used only when its address is `https`, its host is a DNS name with a dot, the host is not an IP address and not a local name, and the scheme and the host have no variable (FEP-3b86 Section 6.3). The module gives no other template to the page.
4. The page fills the template (RFC 6570: `{name}`, `{?a,b}`, `{&a,b}`; each value percent-encoded; a name without a value gives an empty string) and opens only an `https` result in a new window. `on-success` and `on-cancel` are `(close)`.
5. Sequence for one action (FEP-3b86 Section 7.2): the intent of the action (like: `Like` with `object`; boost: `Announce` with `object`; reply: `Create` when its template has `inReplyTo`), then `Object`, then the subscribe template with `uri`. A quote uses `Object`. (`user_home_ap.js` also uses `Follow` / `subscribe` via `/api/federation/intents` instead of a hardcoded `/authorize_interaction` path.)
6. Home-server intents ([`USER_HOME_ACTIVITYPUB_DESIGN.md`](../design/USER_HOME_ACTIVITYPUB_DESIGN.md) §5.8 rule 7, implemented in unit `FN6` via `setWebFingerLinksDispatcher` in `sidecar/fedify/src/actors.ts`) publish `Follow`, `Like`, `Announce`, `Create`, and `Object` FEP-3b86 templates plus the OStatus `subscribe` template pointing to `/syndication?...`. `/syndication` reads `object`, `uri`, and `inReplyTo` as the target of the Fediverse lookup (Section 30.5) instead of serving a separate `/authorize_interaction` confirmation interstitial page.

### 28.4 View

- `ClaireApInteractions.barHtml(post)` makes the bar: reply, boost, like, and quote, with the counts of boost, like, and quote, and bookmark. Boost, like, and bookmark are toggle buttons with `aria-pressed`. The icons are `comment`, `repeat`, `heart`, `quote`, and `bookmark` (new in `icons.js`).
- A post with the quote policy `nobody` has quote off. An own post has all controls.
- A viewer without an account (`viewer.account` false) has no bookmark, and each other control opens the dialog of the remote interaction: the Fediverse ID of the viewer (or the domain of the server), "Open on my server", "Copy post address", and a link to `/login`. The browser keeps the ID (`localStorage`, key `claire.fediverse_id`).
- The reply and the quote open the dialog of the module (text only; the note is public with the default quote policy), or the compose dialog that the page gave with `configure({compose})`.
- A like or a boost changes the count at once. An error shows as text in the bar (`post.msg.*`).
- The module puts no content of a post into the page. The texts are the catalog keys `post.*` in English and Korean; the catalog of the private-profile page has the prefix `post.` too.
- The workspace page is one inline bundle: `src/bible/web/pages.py` adds the two files to it.
- `/syndication`: the items of stage 1 have quote, favourite, and boost for an own note too, and the labels of the star of an item and of a feed item are 북마크 (`synd.client.stream.starred`, `synd.client.action.star`, `synd.client.action.unstar`, `synd.feeds.scope.starred`). Since 2026-12-10 stage 1 uses the module for the rows and the thread (Section 19.3): `configure({compose})` opens the compose panel of the page, and the event `claire:post-interaction` updates all copies of the item and the bookmark count.

### 28.5 Differences from the Design and Limits

- The identifiers of the bookmark are `starred` (the column, the routes, the filter). Only the labels changed.
- The star of a document in the knowledge base view of `/syndication` (`synd.kb.*`, "별표(고정) 문서") is a different record (a pin of a document) and keeps its label.
- The intents were not tested with a real server of another software. The tests use a document with the form of the examples of the FEP.
- A viewer that gives a domain only gets the fixed path of Mastodon: the lookup of the `@application` actor of FEP-3b86 Section 3.6 is not implemented.

Tests: `tests/test_post_interactions.py` (a real app: the routes, the like, the boost, the quote, and the bookmark of a post of another account and of an own post with their tasks, the bookmark stream, a document of a private knowledge base, `viewer`, the intents route with the template rules), `tests/test_local_federation.py` (the real sidecar code: like, boost, quote, and undo of an own note through the loopback), `tests/test_federation_opinions.py` (the inbox accepts the `Like` of the author), `e2e/user_home_interactions.spec.js` (the controls in a browser for an account and for a visitor with intents), `e2e/federation_compose.spec.js` (the controls of an own note in `/syndication`), the route matrix in `tests/test_route_surface_contract.py` and `tests/test_api_security.py`.

### 28.6 User Home Timeline Replies and Thread View (2026-12-03)

Design: [`USER_HOME_THREADS_DESIGN.md`](../design/USER_HOME_THREADS_DESIGN.md) (`client.db` version 14, contract 1.28). Code: `src/claire/accounts/user_home.py` (`build_user_home_timeline`, `build_user_home_thread`, `load_user_home_thread_frame`), `src/claire/api/server.py` (`home_thread_route`, `home_thread_frame_route`), `src/claire/api/security.py`, `src/claire/api/v1/reference.py` (`_ACCOUNT_HTML_PATHS`), `src/bible/static/js/user_home_ap.js`, `src/bible/static/js/ap_interactions.js`, `src/bible/static/css/user_home.css`.

- **`GET /@{username}/home-timeline` (extended).** Stays public (`Cache-Control: no-store`, identical reply data for every viewer). Each item adds:
  - `replies`: integer count of visible replies (`kind == 'reply'`, not hidden, including local replies of active server actors, excluding quotes and ancestors).
  - `reply_preview`: list of up to 2 oldest visible top-level replies (`parent == object_url`) in the thread entry shape (`iri`, `parent`, `local`, `origin_kind`, `author`, `url`, `summary`, `sensitive`, `language`, `published`, `text`, `lead_mentions`, `attachments`, `frame_url`).
  - `reply_to`: present only on an own `Note` with `in_reply_to_iri` (otherwise `null`): `{"iri": iri, "own": true, "state": "available"}` for an own non-deleted post of the same account; `{"iri": iri, "own": false, "author": {"iri", "name", "handle"}, "text": "<first 200 chars of plain segments>", "state": "available"}` for another available public post (from `ancestors_of`, else a stored public timeline item of the account with the same `object_iri`); else `{"iri": iri, "own": false, "state": "unavailable"}`.
- **`GET` / `HEAD /@{username}/posts/{post_id}/thread`.** Public namespaced route (`_namespaced("public", "none")` in `security.py`; excluded from v1 OpenAPI specs via `_ACCOUNT_HTML_PATHS` in `v1/reference.py`). Returns `Cache-Control: private, no-store`, `Vary: Cookie`, `X-Robots-Tag: noindex, nofollow`, and `Referrer-Policy: strict-origin-when-cross-origin`. Returns `404` when the account is not an active actor, `post_id` is unknown or a deleted note, or `post_id` is an `Article` in a private personal KB (`is_public == 0`), a hidden document, or a withdrawn object. Returns `200` JSON:
  - `post`: same item object shape as `GET /@{username}/home-timeline`.
  - `ancestors`: list ordered oldest-first (up to 16 levels); each available own or public remote parent (`ancestors_of`, else account's stored public timeline item) has `state: "available"` and entry fields, and missing/deleted/non-public parents stop the chain with `{"iri": iri, "state": "unavailable"}`.
  - `replies`: flat list in depth-first tree order (oldest-first among siblings), with `iri`, `parent`, `depth` (0-based), `kind` (`"reply"`), `local`, `origin_kind` (`"local"`, `"claire"`, or `"remote"`), `own_continuation`, `hideable`, `hidden`, `author`, `url`, `summary`, `sensitive`, `language`, `published`, `text` (plain segments), `lead_mentions`, `attachments`, and `frame_url`. Hidden entries (`hidden: true`) are included only when the caller is an owner or admin moderator.
  - `counts`: `{"replies", "quotes", "likes", "shares"}` (excluding hidden entries).
  - `refresh`: triggers `opinions_store.request_fetch` under rule B2 (`{"id", "status", "retry", "result_count"}` or `null`, with `retry: 3` while `status == "running"`).
  - `moderation`: `{"url": "/api/federation/opinions/hide"}` for owner or admin, else `null`.
  - `actions`: same structure as `permalink_opinions_route` (`item_url`, `notes_url`, `post`, `author_handle`, `liked`, `boosted`, `starred`, `states`) when `viewer` is a signed-in active actor, else `null`.
- **`GET` / `HEAD /@{username}/posts/{post_id}/thread/{key}`.** Public namespaced sandboxed frame fallback route (`_namespaced("public", "none")`; excluded from v1 OpenAPI via `_ACCOUNT_HTML_PATHS`), used when no `usercontent` host role is configured (`frame_base = f"{ns.prefix}/posts/{post_id}/thread"`). Enforces the same post visibility rules and 16-hex-char `key` (`opinion_key(iri) == key`), rejects hidden opinions with `404`, and returns `usercontent.remote_item_response` (`frame_ancestors="'self'"`, `X-Frame-Options: SAMEORIGIN`, `X-Robots-Tag: noindex, nofollow`) for non-hidden opinions and ancestors.
- **Public-only invariant (`RD11`).** All stored timeline items, opinions, and ancestors stay public or quiet-public (`as:Public` in `to` or `cc`); `TimelineObject`, `federation_timeline_items`, and Section 22.5 automatic notices are unchanged.
- **Unified Silvercord opinions & inline ActivityPub UI (2026-12-03).** Delivered public `Create` replies/quotes to own documents, renditions, or notes (and nested replies to existing reply opinions) write immediately to `federation_opinions` (`source='delivered'`), public `Update` activities update stored opinions (`opinions_store.update_opinion`), and non-public `Update` activities delete them (`RD11`). `permalink_opinions_route` and `permalink_opinion_frame_route` support note Silvercord permalinks (`note_item.html` mounts `#ni-opinions-root[data-opinions-auto="1"]`), and signed-in active actors get inline object/opinion Reply, Like, Boost, Quote, and Bookmark controls across documents and notes. All ActivityPub modal dialogs, `window.confirm`, and `window.prompt` prompts are replaced with inline panels and two-step inline confirmations across `ap_interactions.js`, `silvercord_opinions.js`, `user_home_ap.js`, and `syndication_compose.js`.
- **UI & Tests.** `ClaireApInteractions.barHtml` supports an optional `replies` count on the reply button (`ap_interactions.js`). `user_home_ap.js` and `user_home.css` render Q1=C reply context/2-reply previews, clickable `.uh-post` cards, Q2 responsive `#home-ap-thread` (`>= 820px` right column, `< 820px` timeline swap), `?post={id}` URL sync, `#uh-thread-title` focus management with origin restore, `role="status"` fetch polling without focus steal, optional sandboxed `<iframe class="uh-th-frame" sandbox="">` body toggle, and owner hide/unhide controls. Since 2026-12-10: `j` and `k` move in the timeline and open the thread with `replaceState`; a poll renders the ancestors again when they change, and keeps the position of the focus post; the author of an own `Note` can edit (the text and the content warning, `PATCH /api/federation/notes/{note_id}`) and delete it (`DELETE /api/federation/notes/{note_id}`) in the thread focus. For this, `actions` has `note` (`id`, `content`, `summary`, `language`) only when the viewer is the author of the `Note`. Tests: `tests/test_user_home_threads.py`, `tests/test_api_security.py`, `tests/test_api_v1_reference.py`, `e2e/user_home_threads.spec.js`, `e2e/user_home_interactions.spec.js`, and `e2e/silvercord_rendering.spec.js`.

### 28.7 User Home Connections, Posts Summary, and Public Collection Visibility

Design: [`USER_HOME_CONNECTIONS_DESIGN.md`](../design/USER_HOME_CONNECTIONS_DESIGN.md) (`claire.db` v91, internal federation contract `1.40`). Code: `src/claire/accounts/user_home.py` (`build_user_home_profile`), `src/claire/store/federation_client.py` (`stored_actor_profiles`), `src/claire/api/accounts_routes/federation.py`, `src/claire/api/accounts_routes/federation_profile.py`, `src/claire/api/accounts_routes/console_federation_panels.py`, `src/claire/api/server.py`, `src/claire/api/mastodon_api/`, `sidecar/fedify/src/collections.ts`, `src/bible/static/js/user_home_ap.js`, `src/bible/static/js/console_account.js`, `src/bible/static/css/user_home.css`.

- **`GET /@{username}/home-profile` & `#uh-bootstrap` (extended).** `build_user_home_profile` aligns `outbox_count` with `_count_visible_articles` + `notes_count` and adds `notes_count`, `articles_count`, `last_post_at`, `monthly_posts` (12 zero-filled UTC `YYYY-MM` buckets), `hide_collections`, `avatar`, `header`, `fields`, and `indexable`.
- **Owner Connection Endpoints.** `GET /api/federation/followers` and `GET /api/federation/following?state=accepted` use `limit + 1` lookahead pagination and batched `stored_actor_profiles` + local `accounts` + `federation_known_servers` enrichment (`name`, `handle`, `avatar_url`, `type`, `host`, `software`, `url`, `locked`, `mutual`, and `following_state` on followers), plus `hydrating: bool` when background actor hydration runs. `POST /api/federation/following` deduplicates existing `pending`/`accepted` follows (`200 {created: false}`).
- **Visitor Path & JSON Endpoints.** `GET` / `HEAD /@{username}/followers` and `/@{username}/following` render the User Home page shell (`_namespaced("public", "none")`, excluded from v1 OpenAPI via `_ACCOUNT_HTML_PATHS`). `GET` / `HEAD /@{username}/home-followers` and `/@{username}/home-following` return stripped public rows (`id`, `actor_iri`, `name`, `handle`, `avatar_url`, `type`, `host`, `software`, validated `url`, `locked`) with `hydrating: bool` when `hide_collections` is `false`, or `403 {"error": "collections_hidden", "hidden": true}` when `true`.
- **`hide_collections` Control & Protocol.** `accounts.hide_collections` defaults to `false`. Owners toggle it via `#pref-federation-hide-collections` on `/account/federation` (`PATCH /api/account/profile`). When `true`, ActivityPub `followers` and `following` collections expose `totalItems` only (while signed `?base-url=` `FN6` and outbound delivery continue working), and Mastodon `account_connections` returns empty for non-owners.
- **UI & Tests.** `#home-ap-profile` renders the header banner (`.uh-profile-banner`), avatar image with CSP-safe error fallback to monogram (`.uh-avatar.has-img` and `.uh-ava` across timeline cards and threads), and `PropertyValue` metadata fields (`<dl class="uh-profile-fields">` with `rel="nofollow noopener noreferrer me"` links). `#home-ap-connections` uses the `UHT-2` right-column layout (`>= 820px` replaces KB column; `< 820px` replaces timeline, mutually exclusive with `#home-ap-thread`), WAI-ARIA `tablist`/`tabpanel` across `posts`, `following`, and `followers`, an accessible 12-month bar chart, inline two-step remove/unfollow confirmation, canonical handle and unknown-account fallback rendering, bounded backoff polling for `pending` follow-back auto-accept (`2000ms, 5000ms, 8000ms, 13000ms`, syncing `following_count` and `#home-flow`), bounded background refresh on `hydrating: true` (`2500ms, 6000ms`, preserving search and row focus), and path URL synchronization. `syndication_client.js` polls `loadFollowing` with bounded backoff (`2500ms, 6500ms, 11000ms`) while a follow remains `pending`. Tests: `tests/test_user_home_connections.py`, `tests/test_console_ui_contract.py`, `e2e/user_home_connections.spec.js`.

## 29. Federated Servers (Units FS1 to FS7, Contract 1.29)

Design: [`FEDERATED_SERVER_MANAGEMENT_DESIGN.md`](../design/FEDERATED_SERVER_MANAGEMENT_DESIGN.md). Data: `claire.db` version 76 ([`SCHEMA_VERSIONING.md`](SCHEMA_VERSIONING.md) section "v76"); `client.db` does not change. Code: `src/claire/federation/known_servers.py` (known servers, availability), `src/claire/store/federation.py` (moderation rules, purge records, server rules), `src/claire/federation/moderation.py` (`limit` for a reader), `src/claire/federation/server_purge.py` (deletions of `suspend`, of "reject media files", and of a purge), `src/claire/api/accounts_routes/federation_servers.py` (admin routes), `src/claire/api/federation_routes.py` (internal routes of contract 1.29), `sidecar/fedify/src/server_reports.ts` and `sidecar/fedify/src/purge.ts` (sidecar). The sidecar part is also in `sidecar/fedify/README.md` section "Rules and Reports for Other Servers".

### 29.1 Known Servers and Their Sources

A known server is a normalized domain in the table `federation_known_servers` (before version 76: `kf_known_servers`). This server never gets a row of itself. A row keeps its first `source` (`src/claire/federation/known_servers.py::SOURCES`); a later contact does not change it.

| Source | Event | Code |
| :--- | :--- | :--- |
| `remote_activity` | A verified inbound activity of the account federation (inbox, timeline, and quote events), and the first processing of each activity of the knowledge federation | `src/claire/api/federation_routes.py::inbound_peer_refusal`, `src/claire/federation/knowledge/journal.py::process` |
| `remote_contribution`, `remote_curation` | The handlers of the knowledge federation that store an offer or a follower | `src/claire/federation/knowledge/handlers.py::offer_contribution` and the handler of `follow` |
| `remote_rejected` | An inbound request that this server refused: a rule `suspend` in Claire (`blocked_domain`), or a refusal of the sidecar (Section 29.3) | `src/claire/federation/known_servers.py::note_rejected` |
| `local_follow` | A follow of an account whose resolved actor Claire stored (`client-tasks/{id}/ack`) | `src/claire/api/federation_routes.py::federation_internal_routes` |
| `local_follow`, `local_read`, `local_join`, `local_curation`, `local_contribution` | The outbound work of the knowledge federation, as before version 76 | `src/claire/federation/knowledge/remote_documents.py`, `src/claire/federation/knowledge/outbox.py` |
| `local_delivery` | A delivery result of the sidecar for a host that is not known (Section 29.4). A report with only failed deliveries makes a row that is not verified; a report with a good delivery sets `verified_at` | `src/claire/federation/known_servers.py::record_delivery_results` |
| `admin` | `POST /api/admin/federation/servers`, or a moderation rule for a domain that is not known (Section 29.7) | `src/claire/api/accounts_routes/federation_servers.py::routes` |
| `default` | `claire.bible` at the start of the `api` process ([`KNOWLEDGE_FEDERATION.md`](KNOWLEDGE_FEDERATION.md) Section 10.3) | `src/claire/federation/known_servers.py::add_default_server` |
| `existing_data` | One time for each `claire.db`, at the start of the `api` process: the hosts of the followers, follows, remote knowledge bases, and timeline items that the server has | `src/claire/federation/known_servers.py::backfill_existing_data` |

- One function records a contact: `src/claire/federation/known_servers.py::note_contact`. A contact of the server itself, of the admin, or with a valid signature sets `verified_at` when it is NULL. An inbound contact with a valid signature sets `last_contact_at` and ends the state `unavailable` (Section 29.4).
- `inbound_peer_refusal` writes the contact in a short transaction of its own connection, not in the transaction of the decision. A server that is verified, not `unavailable`, and has a contact in the last `src/claire/api/federation_routes.py::CONTACT_RECORD_INTERVAL_SECONDS` (60 seconds) gets no new write.
- A Claire server is a known server whose last good read gave the software name `claire-bible` and the server actor (`src/claire/federation/known_servers.py::is_claire`, `src/claire/federation/known_servers.py::claire_servers`). It is a calculated value, not a column. Only Claire servers take part in the knowledge federation: the rendition reads ask the Claire servers and the servers of a cached rendition of the key (`src/claire/federation/remote_renditions.py::request_set`), and the root page shows the Claire servers without a rule `limit` or `suspend` (`src/claire/api/routes/public_observatory.py::build_federation_observatory_snapshot`).

### 29.2 Read of a Known Server

- `src/claire/federation/known_servers.py::lease_reads` gives the servers due for a read to `GET /knowledge-server-reads` ([`KNOWLEDGE_FEDERATION.md`](KNOWLEDGE_FEDERATION.md) Section 10.4). A server is due when it is verified or the admin asked for a read (`read_requested_at`), no rule `suspend` applies, it is not `unavailable`, and it has no lease in effect. A Claire server is read again after one day (`CLAIRE_READ_INTERVAL_SECONDS`), each other server after 7 days (`OTHER_READ_INTERVAL_SECONDS`). A read that the admin asked for comes first.
- The sidecar reads NodeInfo of each server with its own code (signed requests through the document loader of Fedify), not with `ctx.lookupNodeInfo` (the reason is at the top of `sidecar/fedify/src/knowledge.ts`). It reads the server actor `/ap/actors/server` only when the software name is `claire-bible`. The result has `user_count` (`usage.users.total` of NodeInfo, or null).
- Claire accepts a good read without `server_actor` only for another software name; a Claire server without a server actor is a refused body. `src/claire/federation/known_servers.py::record_read` stores the result and removes the request of the admin. A failed read stores the error code (`record_read_error`) and does not change the availability.

### 29.3 Refused Contacts (SD2)

- The sidecar sums each refused inbox request for each host, reason, and `verified` value, and sends the sums with `POST /server-contacts` one time each 60 seconds and at its stop (`sidecar/fedify/src/server_reports.ts`). `verified` is false for a failed signature check and true for an activity with a valid signature from a suspended domain (reason `blocked_domain`). A signed read that failed its check is not a contact.
- Claire applies each item with `src/claire/federation/known_servers.py::note_rejected`: it sets `last_rejected_at` and `last_rejected_reason`, adds the count to `rejected_count`, and makes a row with the source `remote_rejected` when there is none. A row from requests that are not verified has `verified_at` NULL. At most `UNVERIFIED_ROWS_PER_HOUR` (100) such new rows are made in one hour; an item over the limit, an item of the host of this server, and an item with a host that is not valid are `skipped`, and the log has one line with the two numbers and no host. Before a new row that is not verified is made, `_delete_old_unverified` deletes each row that is not verified and had no refused request for `UNVERIFIED_RETENTION_SECONDS` (30 days; a row without a refused request counts from `created_at`), except a row with the source `admin`, a row with a moderation rule of its own domain, a row with a read request of the admin, a row in the state `unavailable`, and a row with a failed delivery in these 30 days.
- A verified refusal ends the state `unavailable` only when no rule `suspend` applies to the domain. A refusal does not set `last_contact_at`.
- A server that is not verified gets no request of this server until it is verified or the admin asks for a read.

### 29.4 Availability (SD5)

The state is calculated from the delivery columns (`src/claire/federation/known_servers.py::availability`):

| State | Condition | Deliveries |
| :--- | :--- | :--- |
| `available` | `delivery_failing_since` is NULL | Made |
| `failing` | `delivery_failing_since` has a value and `delivery_unavailable_at` is NULL | Made |
| `unavailable` | `delivery_unavailable_at` has a value | Not made |

- **Delivery results.** The sidecar counts each final outbound delivery outcome per host (from Fedify `federationMeterProvider`, `onOutboxError`, and knowledge outbox results) and sends the sums with `POST /delivery-results` one time each 60 seconds and at its stop. A failed attempt is an attempt without an HTTP 2xx answer. `last_error` is the HTTP status as text, or `dns`, `tls`, `timeout`, `connect`, or `other`. A report that Claire did not get keeps its sums for the next report.
- **State changes** (`src/claire/federation/known_servers.py::record_delivery_results`). A report item with failures is one failure at `last_failure_at`; an item with successes is one success at `last_success_at`; Claire applies the two in the order of their times (with equal times, the failure first). A failure at or before `delivery_last_success_at` has no effect. A failure sets `delivery_failing_since` when it is NULL, and sets `delivery_last_failure_at` and `delivery_last_error` when it is the newest failure; a failure on a UTC day that is later than `delivery_last_failure_day` adds 1 to `delivery_failure_days` (a failure of an earlier day is not counted again). The seventh day (`UNAVAILABLE_FAILURE_DAYS`) sets `delivery_unavailable_at`; while the server is `unavailable` the count of days does not change. A success sets `delivery_last_success_at` and clears the failure count; it does not end `unavailable`. The answer gives the hosts that this report made `unavailable`, and the log has one warning line for each.
- **End of `unavailable`.** A verified inbound request of the domain (Section 29.1) or the admin action "Restart deliveries" (`src/claire/federation/known_servers.py::restart_delivery`) clears the four failure columns and sets `delivery_restarted_at` and `delivery_restarted_by` (`inbound` or `admin:{account_id}`). While the state is `failing`, an inbound request changes nothing.
- **No delivery.** `unavailable` is a state of an exact host: a subdomain is another server. The sidecar gets the hosts in `unavailable` of `GET /server-rules`: a follower on such a host is no recipient, a task of the knowledge federation for it gets no attempt, and a client or interaction task whose target is on it is acknowledged as `rejected` with `server_unavailable`. Claire makes the final check: `src/claire/federation/knowledge/outbox.py::lease` keeps a task for an `unavailable` server `pending` with no lease; `GET /client-tasks` and `POST /client-tasks/{id}/ack` reject a follow (and the follow becomes `rejected`) with `src/claire/api/federation_routes.py::SERVER_UNAVAILABLE`; the note and interaction tasks (`src/claire/api/federation_note_routes.py::note_internal_routes`) refuse a new reply to an author on such a server, a like and its undo, and the answer to a quote request, and leave the actors of such a server out of the recipients of an edit, a delete, a quote request, and the mentions. A follower on an `unavailable` server stays a follower.
- **Inboxes that are gone.** The sidecar registers the permanent failure handler of Fedify and sends `POST /delivery-gone` for each inbox that Fedify gave up. With the status 404 or 410, Claire deletes the followers with these actor addresses from `federation_followers` and `kf_kb_followers` (`src/claire/store/federation.py::remove_followers_of_actor`, `src/claire/federation/knowledge/actors.py::remove_followers_of_actor`). Another status and the reason `circuit-breaker-ttl` remove nothing. The server stays a known server.
- The circuit breaker of Fedify stays on with its default values. The sidecar writes one log line for each change of the circuit state of a host (`onStateChange`), and records 7-day dropped deliveries via `circuitBreaker.onActivityDrop`.

### 29.5 Moderation Rules (SD6)

- Table `federation_domain_moderation` (before version 76: `federation_domain_blocks`; each old block became a rule `suspend`). A rule has a severity (`src/claire/store/federation.py::SEVERITIES`: `none`, `limit`, `suspend`), the options `reject_media`, `reject_reports`, and `obfuscate`, a private `note` (200 characters at most), and a `public_comment` (`PUBLIC_COMMENT_MAX_LENGTH`, 200 characters). A rule with `none` and no option is not stored (`src/claire/store/federation.py::set_moderation_rule` deletes the row).
- A rule applies to its domain and to each subdomain; an IP address has an exact comparison only. When more than one rule applies, `src/claire/store/federation.py::moderation_rule` gives the rule with the highest severity (with equal severities, the longest domain). An option applies when one of the rules that apply has it, except when a rule `suspend` applies (`rejects_media`, `rejects_reports`). `blocking_domain` gives the domain of a rule `suspend`, `limiting_domain` the domain of a rule `limit`.
- A new rule changes only the table. The admin route does the effects of `suspend` at each save of a rule with `suspend`, and the effects of a new "reject media files" (Section 29.7). A change from `suspend` to a lower severity brings no data back.

| Area | `limit` | `suspend` |
| :--- | :--- | :--- |
| Inbound activities | Processed | Refused (`blocked_domain`) by the sidecar (403) and by Claire; the server becomes a known server with the refusal |
| Deliveries | Made | Not made: the sidecar handles the domain and its subdomains as a blocked domain |
| Timeline items and notifications | A `Create` or an `Announce` of an author on the domain makes no item and no notification for an account that does not follow the author: a mention, a reply, a boost by a followed account. The parent chain of an item stops at a parent whose author is hidden. An item of a thread fetch is not stored for such an account. The notification of a non-public message is not made; the automatic notice still goes. | No items |
| Opinions | `src/claire/federation/opinions.py::opinions_view` leaves out an opinion of such an author for a reader that does not follow the author (also for a moderator), and the counts do not count it. The app-origin frame route of one opinion of a document or note gives 404 for such a reader. The User Home thread, timeline, and frame of one opinion hide such opinions in the same way (`src/claire/accounts/user_home.py`, parameter `reader_account_id`), and the opinion count of `/api/federation/objects` does not count them (`src/claire/store/federation_opinions.py::count_visible_opinions` with `hides_author`). A quote request of such an author makes no notification for an account that does not follow the author (`src/claire/api/federation_quote_routes.py`). | Deleted when the rule starts |
| Follows | Normal | The followers and the follows of the domain and its subdomains are deleted when the rule starts; no `Undo(Follow)` goes out |
| Knowledge federation | Each offer waits for a review, also with a grant (`src/claire/federation/knowledge/handlers.py::offer_contribution`); the knowledge bases of the server get no computed membership of a local theme, and a pin of the admin stays (`src/claire/collaboration/theme_judgement.py::limited_remote_kb_ids`); the server is not on the root page, and the recent activity of the root page leaves out each server with a rule `limit` or `suspend` (`src/claire/federation/knowledge/recent.py::recent_activity`) | No exchange, as before version 76; the records of its shared knowledge bases with their theme memberships and read state, the lists of their documents, and its followers of the knowledge base actors are deleted when the rule starts |
| Stored data | Kept | Deleted when the rule starts (`src/claire/federation/server_purge.py::suspend_cleanup`): followers and the +1 marks of their actors, follows, timeline items of authors and announcers on the domain, their opinions, likes, boosts, quotes, quote authorizations, the notifications that name them (`src/claire/store/notifications.py::notifications_naming_hosts`), the media entries of the hosts and of the deleted items, and for the knowledge federation the records of the shared knowledge bases of the domain with their lists and the followers of the knowledge base actors of the domain. Copies of documents in knowledge bases, offers, and grants stay. |

Options:

- **Reject media files.** When the option starts on a rule that is not `suspend`, `src/claire/federation/server_purge.py::reject_media_cleanup` deletes the media cache entries whose URL host is in the domain (`src/claire/store/federation_media.py::entries_of_hosts`), and the route deletes their files after the commits. A URL of a host with this option or under `suspend` gets no media entry and no proxy address in a render: the body shows only the link (`src/claire/federation/media_proxy.py::rejected_media_urls`, called by `src/claire/api/usercontent.py::remote_media_urls`). The proxy answers 403 `media_rejected` for such an entry and fetches nothing (Section 21.3). The sidecar does not use the list `reject_media`.
- **Reject reports.** Claire has no reception of reports. A `Flag` is ignored with `unsupported_type`; a `Flag` of an actor on a domain with this option is `rejected` with `reports_rejected`.
- **Obfuscate domain name.** The option is stored. `src/claire/store/federation.py::obfuscated_domain` gives the form for a public list (`social.example.org` gives `s*****.e******.org`); the admin routes show it. No public list exists.

### 29.6 Purge (SD4)

- `src/claire/federation/server_purge.py::purge_server` deletes the data of one exact host (not its subdomains). The keys of the numbers are `src/claire/federation/server_purge.py::DELETED_KEYS`: in `claire.db` the followers, the records of its shared knowledge bases with their theme memberships and read state, the lists of their documents and each read of the domain, its followers of the knowledge base actors, the follows of this server to its knowledge base actors, the offers, the grants and the received grants, each outbox task of the knowledge federation for it (also a finished one), the rows of the inbox journal, the cached renditions and rendition indexes, the copies of its documents in the knowledge bases of this server, and the row of the known server; in `client.db` the follows, the timeline items of its authors and announcers, the opinions of its actors and of its objects, the reactions and quote authorizations, the notifications that name it, the waiting client tasks, and its media entries. It also deletes the body readers of the domain, the fills, and the automatic notices; the numbers do not show them. The +1 marks of the accounts of this server on renditions of that server go too.
- The copies of documents go first (purge only), with the deletion functions of a document: they commit `claire.db` after each copy and delete the files of the copy; the copy documents go first and the contribution row last, so a purge that stopped can start again. Then all work in `client.db`, and the writes in `claire.db` last: a purge and a cleanup of `suspend` do not hold the write lock of `claire.db` during the scans of `client.db`. Each other deletion is one transaction of the caller for each database. Each deletion selects its rows again, so a purge that stopped can start again and completes.
- A follow is matched by the host of its typed handle only while it has no resolved actor address; else by the host of the actor address. A mention notification is matched by the host of its actor address (parameter `actor_iri`); an older notification without that parameter is matched by the host of its handle.
- The moderation rule of the domain stays. No activity goes to the purged server. The server becomes known again at its next contact, with a new row.
- `src/claire/store/federation.py::record_server_purge` records the purge for one day (`SERVER_PURGE_KEEP_SECONDS`). The sidecar gets it in `purged` of `GET /server-rules` and, for each host that is newer than the last purge of that host in its process, deletes the entries of the Fedify key-value store that have the host in their key: the circuit state, the cached public keys, the cached documents, and the remembered signature form (`sidecar/fedify/src/purge.ts`).
- `src/claire/federation/server_purge.py::server_counts` gives the same numbers without a deletion, without `server` and with `media_bytes` (the bytes of the stored media files). `src/claire/federation/server_purge.py::suspend_counts` gives, without a deletion, the numbers of `suspend_cleanup` for the domain and its subdomains, with `media_bytes`. `src/claire/federation/server_purge.py::delete_media_files` deletes the media files after the two commits.

### 29.7 Admin Routes

All routes are `_system("admin", "none")` in `ROUTE_POLICY`; each other principal gets 404. A change needs the same origin (403 `forbidden`) and a session with a recent sign-in (401 `reauth_required`, 403 `step_up_requires_session`), and writes an `admin_audit` row. The answers have `Cache-Control: no-store`. A domain in the path that `normalize_domain` refuses gets 400 `invalid_domain`. The bodies are sealed: an extra or absent field is 400 `invalid_request` with `fields`. The old routes `/api/admin/federation/known-servers` and `/api/admin/federation/domain-blocks` are not in the route table (404 or 405).

| Route | Answer | Errors | Audit action |
| :--- | :--- | :--- | :--- |
| `GET /api/admin/federation/servers?filter=&q=&cursor=` | `{"servers", "counts", "filter", "next_cursor"}`. `filter` is necessary: `all`, `claire`, `failing`, `unavailable`, `limit`, `suspend`, `unverified` (`SERVER_FILTERS`). `q` selects a domain or a software name that contains the text. A page has 100 entries (`SERVERS_PAGE_SIZE`) after the domain `cursor`. `counts` has the number of each filter, without `q`. The list also has each domain with a rule and no known server. | 400 `invalid_request`, `invalid_filter` (with `filters`), `invalid_q`, `invalid_cursor` | — |
| `GET /api/admin/federation/servers/{domain}` | `{"server", "rule", "obfuscated_domain", "counts", "suspend_counts", "knowledge"}`: the entry, the rule stored for this domain, the numbers of `server_counts` (the purge scope: the exact host), the numbers of `suspend_counts` (the scope of `suspend`: the domain and its subdomains), and for a Claire server the data of the knowledge federation (`kbs`, `kb_count`, `kb_read`; `src/claire/api/accounts_routes/federation_servers.py::knowledge_view`), else null | 404 `known_server_not_found` (no known server and no rule) | — |
| `POST /api/admin/federation/servers` | Body `{"domain"}`. 201 `{"server", "created": true}`; 200 with `created` false for a known server, which does not change | 400 `invalid_domain`, `own_domain` | `federation.server_add` (only for a new row) |
| `PUT /api/admin/federation/servers/{domain}/moderation` | Body with each of `severity`, `reject_media`, `reject_reports`, `obfuscate` (booleans), `note`, `public_comment` (`MODERATION_FIELDS`). `{"domain", "before", "after", "deleted", "media_files_deleted", "server"}`. A stored rule for a domain that is not known makes it a known server (`admin`). The rule commits first. Then each save of a rule with `suspend` runs `suspend_cleanup` (a second run deletes nothing); a new "reject media files" without `suspend` runs `reject_media_cleanup`; `deleted` has their numbers, else null. The cleanup commits `client.db` first, then `claire.db`; the media files go after the two commits. | 400 `invalid_severity` (with `severities`), `invalid_note`, `invalid_public_comment`, `own_domain` (the host of this server or a parent domain of it) | `federation.server_moderation_set` with `before`, `after` (severity and options, no texts), and `deleted`, when the rule changed |
| `DELETE /api/admin/federation/servers/{domain}/moderation` | `{"removed": true, "domain", "before"}`. No deleted data comes back. | 404 `moderation_rule_not_found` | `federation.server_moderation_remove` |
| `POST /api/admin/federation/servers/{domain}/delivery-restart` | Body `{}`. `{"server"}` | 404 `known_server_not_found`; 409 `not_unavailable` | `federation.server_delivery_restart` |
| `POST /api/admin/federation/servers/{domain}/read` | Body `{}`. `{"server"}`: the next lease of the sidecar gives the server, also when it is not verified | 404 `known_server_not_found`; 409 `read_not_possible` with `reason` `suspended` or `unavailable` | `federation.server_read_request` |
| `POST /api/admin/federation/servers/{domain}/purge` | Body `{"confirm": "<domain>"}`. `{"purged": true, "domain", "deleted", "media_files_deleted", "rule"}`. A domain with only a rule can be purged too. | 400 `confirm_mismatch`, `own_domain` (the host of this server); 404 `known_server_not_found` | `federation.server_purge` with `deleted` |

An entry of the list (`src/claire/api/accounts_routes/federation_servers.py::server_entry`) for a known server has the fields of `src/claire/federation/known_servers.py::server_view` (`status` `active` or `blocked`, `blocked_by`, `source`, `verified`, the times, the refusals, `claire`, `server_actor`, `software_name`, `software_version`, `user_count`, `kb_count`, the read state, `availability`, and the delivery columns), `known` true, and `moderation`: the rule that applies (it can be the rule of a parent domain, `src/claire/api/accounts_routes/federation_servers.py::rule_view` with `rejects_media` and `rejects_reports`), or null. A domain with a rule and no known server has only `domain`, `known` false, and `moderation`.

### 29.8 Internal Routes of Contract 1.29

| Method | Path | Request | Response |
| :--- | :--- | :--- | :--- |
| `GET` | `/server-rules` | — | `{"suspended": [domain], "unavailable": [host], "reject_media": [domain], "purged": [{"host", "at"}]}` (`src/claire/api/federation_routes.py::ServerRulesResponse`), each list in the order of the domain. No `ETag` header: the entity tag is `server_rules_etag` of `config`. |
| `POST` | `/server-contacts` | `{"contacts": [{"host", "reason", "verified", "count", "last_at"}]}`, 1 to 200 items (`REPORT_ITEMS_MAX`) | `{"stored", "skipped"}` |
| `POST` | `/delivery-results` | `{"results": [{"host", "succeeded", "failed", "last_success_at", "last_failure_at", "last_error"}]}`, 1 to 200 items | `{"recorded", "unavailable": [host]}` |
| `POST` | `/delivery-gone` | `{"inbox", "status", "reason": "http" \| "circuit-breaker-ttl", "actor_ids"}`; `status` is necessary with `http` and null with `circuit-breaker-ttl`; 10000 actors at most (`GONE_ACTORS_MAX`) | `{"removed_followers"}` |

A body outside the model gets 400 `invalid_request`. The contract fixtures are `server_rules.json`, `server_contacts.json`, `delivery_results.json`, `delivery_gone.json`, and `inbox_event_reports_rejected.json` in `tests/fixtures/federation_contract/`.

### 29.9 Console

The tab "알려진 서버" of `/admin/federation` (`initKnownServers` in `src/bible/static/js/console_admin.js`; the page has the three tabs "스위치 · 준비 상태", "알려진 서버", and "수신 저널") reads the routes of Section 29.7.

- **List.** A search field, filter chips with the numbers of `counts`, the field to add a domain, and the rows with the domain, the software, and the badges: Claire, failing with the failed days of 7, unavailable, the severity, not verified, and "rule only" for a domain without a known server.
- **Detail.** The subcards overview (software, source, contacts, last refusal, the numbers, "Read now"), availability (the state, the failed days, the dates, "Restart deliveries" for `unavailable`), moderation (the severities as a radio group, the three switches, the note, the public comment, the obfuscated form of the domain; the two options are not active with `suspend`; a change to `suspend` opens a confirmation with the numbers of `suspend_counts`; a dialog to remove the rule), knowledge federation (the data of a Claire server, else one line), and purge (the numbers, and a dialog in which the admin types the domain).
- The texts are the catalog keys `console.js.admin.federation.servers.*` in `en` and `ko`.

### 29.10 Tests

| File | Scope |
| :--- | :--- |
| `tests/test_federated_servers_store.py` | Migration of version 76, the backfill, the availability changes with a clock, the refused contacts and the limit of new rows that are not verified, the reads, the rules and their severity, `obfuscated_domain`, the server rules, `limit_hides` |
| `tests/test_federated_server_effects.py` | A new `suspend`, "reject media files" with the proxy and the render, `limit` for opinions, offers, and themes |
| `tests/test_federated_server_purge.py` | The purge of each store and file of the exact domain, and a purge that starts again |
| `tests/test_federation_servers_routes.py` | The route security matrix, the list and its filters, one server, add, rule changes with their cleanups, restart, read request, purge, and the old routes |
| `tests/test_federation_routes.py` | The fixtures of contract 1.29, the contacts of inbound activities, the gone inboxes, `reports_rejected`, the client tasks for an `unavailable` server |
| `tests/test_server_availability_e2e.py` | End to end with a real Claire process and the sidecar code (`sidecar/fedify/e2e/availability_e2e.ts`): failed deliveries on 7 days stop the deliveries until a verified request of the server comes |
| `e2e/federation_servers.spec.js` | Playwright: the tab "알려진 서버" against the real routes, with the data of `e2e/support/seed_federation_servers.py` |
| `e2e/federation_admin.spec.js` | Playwright: the tabs of `/admin/federation` against answers in the shapes of the handlers |
| `sidecar/fedify/tests/server_reports_test.ts` | The sums of the delivery outcomes and of the refused contacts |

## 30. Fediverse Lookup (Unit FNU1a, 2026-12-09)

Design: [`FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md`](../design/FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md) unit `FNU1a` (Lane A). A signed-in account gives one handle or one address, and the server shows the profile of that actor or that public post. The function is a lookup, not a search by words: Fedify gives no index of other servers.

### 30.1 Path of One Lookup

1. The page sends `POST /api/federation/lookup` with `{"target"}` (`src/claire/api/accounts_routes/federation_lookup.py`).
2. Claire finds the host of the target with `federation_store.address_host` (the rule of the follow route), refuses a blocked domain, and asks the sidecar: `federation_internal.sidecar_get` sends the HMAC-signed `GET /internal/lookup?target=…&actor={public_id}` to `CLAIRE_FEDIFY_URL`. This is the client that `GET /internal/webfinger` uses (Section 28.3).
3. The sidecar (`#handleInternalLookup` in `sidecar.ts`, the work in `lookup.ts`) calls `ctx.lookupObject(target, { documentLoader })` of Fedify with the signed loader of the account (`ctx.getDocumentLoader({ identifier })`). A handle goes through WebFinger; an address is read as a document.
4. Claire applies the rules of this server to the answer and gives the page plain text only.

Python makes no request to another server. A target on this server takes the same path: the request goes through the loopback of the sidecar (`RD30`).

### 30.2 Sidecar Route `GET /internal/lookup`

| Item | Value |
| :--- | :--- |
| Signature | The service key, as each request of the internal API (Section 5.2); `verifyInternalRequest` |
| `target` | A handle (`@name@host`, `name@host`, `acct:name@host`) or an `https` address, 2048 characters at most. An `http` address is a target only when the canonical origin of this server is `http`. `lookupTarget` decides. |
| `actor` | The public ID of the account whose key signs the reads |
| 200 | `{"result", "reason", "actor", "object"}`; the four keys are always there |
| `result` `actor` | `actor`: `{"iri", "type", "name", "handle", "url", "summary_html", "locked", "followers", "following", "posts"}`. The three numbers are the `totalItems` of the collections on the origin of the actor, or null. |
| `result` `object` | `object`: the normal form `TimelineObject` (Section 18), made by `normalObject` |
| `result` `none` | `reason`: `not_found`, `blocked_domain`, `server_unavailable`, `not_public`, `unsupported_type`, `too_large` |
| Other statuses | 400 (no target, or no public ID), 401 (signature), 404 (the account has no key), 405, 503 (the internal API of Claire is not available) |

Rules of `lookup.ts`:

- No request goes to a blocked domain, and none is made when the host of the target gets no delivery (Section 29.4). The loader refuses a document on a blocked domain, because the self link of a WebFinger answer can be on another host. The hosts of the object ID and of the author are checked after the read.
- Fedify makes the origin check: `lookupObject` gives null when the ID of the object and the address of its document have different origins. An object without an ID and an object with an ID that is not `http(s)` get no answer.
- Only a public post has a normal form, and its author must be on the origin of the post (the rule of the thread fetch, Section 24). `authorProfile` of `timeline.ts` makes the profile of the author for the thread fetch and for the lookup.
- Time limits: 10 seconds for the lookup with the read of the author (`LOOKUP_SECONDS`), and 4 seconds inside that for the three collections (`LOOKUP_COUNT_SECONDS`). A number that is not available is null.

`tests/fixtures/federation_lookup/` has one call for each result (`actor.json`, `object.json`, `none.json`). The Deno test and the Python test read the same files.

### 30.3 Route `POST /api/federation/lookup`

`ROUTE_POLICY`: owner session. The body is `{"target"}`.

| Answer | Body |
| :--- | :--- |
| 200, an actor | `{"kind": "actor", "actor": {"iri", "type", "name", "handle", "url", "summary", "locked", "followers", "following", "posts"}, "self", "following"}`. `summary` is plain text of 1000 characters at most. `self` is true for the actor of the caller. `following` is the follow of the caller for that actor (`{"id", "state"}`, from `following_of_actor`) or null. Nothing is stored. |
| 200, a public post | `{"kind": "post", "item_id", "created", "object_iri", "url", "type", "author", "name", "summary", "sensitive", "text"}`. The post becomes an item of the caller outside the home stream (`in_timeline` 0, read), as `POST /api/federation/posts/item` makes one (Section 28). `text` is empty for a post with a content warning. |
| 400 | `invalid_request` (the body), `invalid_target` (not a handle and not an address; the sidecar decides the form), `blocked_domain` |
| 404 | `not_found`, `not_public`, `unsupported_type`, `too_large`, `limited_domain` |
| 409 | `not_actor` (the account is not an actor), `server_unavailable` |
| 429 | `rate_limited`, with `Retry-After: 60` |
| 503 | `lookup_unavailable`: this process has no `CLAIRE_FEDIFY_URL` or no service key, or the sidecar gave no usable answer. There is no second path. |

Rules:

- The rules for an object are those of the inbox: `object_refusal` in `federation_routes.py` (blocked domain, size, an object of this server).
- The severity `limit` (Section 29.5): a post of an author that the account does not follow gives 404 `limited_domain` (`moderation.limit_hides`). An item that the account has already stays. A profile on such a server shows.
- An answer with a result stays in the memory of the process for 300 seconds for one account and one target. One account gets 30 lookups that go to the sidecar in 60 seconds.

### 30.4 View

- **Command palette** (`command_palette.js`, each page): the group "페디버스" with one row for a handle or an address. Enter starts the lookup; the result or the refusal shows in the row. See [`WEBUI.md`](WEBUI.md) Section 7.
- **Stage 1 of `/syndication`** (`syndication_client.js`): an actor opens as a profile above the posts of that actor that this server has (`#client-profile`: name, handle, type, "follow needs approval", summary, numbers, the link to the original profile). The follow button uses the routes of the follow list (Section 17) with the ID of the actor. A post opens in the reader, as each item.
- The texts are the catalog keys `nav.palette.lookup*`, `nav.palette.group_fediverse`, `synd.lookup.*`, and `synd.profile.*` in `en` and `ko`.

### 30.5 Targets in the Address of the Page

`/syndication` reads the first of the parameters `lookup`, `object`, `uri`, and `inReplyTo` that has a value, opens stage 1, removes these parameters and `intent` from the address, and looks the target up. `lookup` comes from the palette of another page. The other names are those of the Activity Intent templates and of the subscribe template that the WebFinger document of this server gives (Section 28.3). The page does not do the action of the intent (follow, like, boost, reply) by itself: it shows the profile or the post, and the account does the action there.

### 30.6 Limits

- No search by words, by hashtag, or by a part of a name.
- A profile has no avatar and no header image (profile media is `FN7a` of the convergence design).
- The posts below a profile are those that this server has. The outbox of the actor is not read.
- No real lookup of a server on the internet is in the tests: the tests replace the remote side.

### 30.7 Tests

| File | Scope |
| :--- | :--- |
| `sidecar/fedify/tests/lookup_test.ts` | `lookupTarget`, `fediverseLookup` (actor, post, each reason, the blocked loader, the fixtures) |
| `tests/test_federation_lookup.py` | The call of the sidecar against the fixtures, answers that are not usable, `address_host`, the route in a real app with a replaced sidecar (actor and follow state, post item, refusals, rate limit, no sidecar) |
| `tests/test_post_interactions.py` | The intents route through the shared client of the sidecar |
| `e2e/fediverse_lookup.spec.js` | Playwright: Ctrl+K, the lookup row, the profile view with the follow, a post in the reader, the address parameter of an intent |


## 31. Moderation Reports and Per-Account Blocks (Unit FNU2b, Contract 1.32, 2026-12-09)

Design: [`FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md`](../design/FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md) unit `FNU2b` (`FN7b`, Contract `1.32`, `claire.db` v77, `client.db` v16).

### 31.1 Inbound `Flag` Report Queue

- `InboxEventRequest` adds sealed `object_iris` (`string[]`, max 32) and `report_content` (`string | null`, max 4096).
- `POST /internal/federation/v1/inbox-events` handles `Flag`: domains with `reject_reports=1` still fail closed with `rejected` (`reports_rejected`); otherwise Claire stores an `open` row in `federation_reports` (`src/claire/store/federation_reports.py`) and answers `accepted`.
- Server administrators review and close reports through `GET /api/admin/federation/reports` (`status`, `domain`, `cursor`), `POST /api/admin/federation/reports/{report_id}/resolve`, and `POST /api/admin/federation/reports/{report_id}/dismiss` (`src/claire/api/accounts_routes/federation_moderation.py`), with same-origin, recent authentication, and `admin_audit` records.

### 31.2 Outbound `Flag` Submission

- Signed-in owners submit outbound reports via `POST /api/federation/reports` (`{"target", "object_iris", "content"}`), which validates non-local non-suspended targets and adds a `flag` task to `federation_client_outbox` (`payload_json`).
- `GET /internal/federation/v1/client-tasks` emits `flag` tasks with `actor_public_id: "server"` (`SERVER_ACTOR_ID`) so local reporter account identity stays private on outbound delivery.

### 31.3 Per-Account `Block` and `Undo(Block)`

- `client.db` v16 adds `federation_account_blocks` (`src/claire/store/federation_blocks.py`), cleaned in both `client_db.purge_account` and `server_purge.purge_server`.
- Signed-in owners manage blocks via `GET /api/account/federation/blocks`, `POST /api/account/federation/blocks` (`{"target"}`, rejecting `self_block` and `blocked_domain`), and `DELETE /api/account/federation/blocks/{block_id}`.
- Active accounts queue `block` (`following_id` = block ID) and `unblock` tasks on `/internal/federation/v1/client-tasks`. When `block` ack returns `ResolvedActor`, Claire stores `actor_iri` and removes any matching follow or follower row (`undo_follow`, `reject_follow`).
- Active per-account blocks refuse `POST /api/federation/lookup` with `403 blocked_actor` and filter blocked actors out of `/timeline-events`, inbound `Follow` acceptance, `/fill-objects`, and `/quote-events`.


## 32. Profile Media, Fields, Indexable, and Note Image Uploads (Unit FNU2c-1, Contract 1.33, 2026-12-09)

Design: [`FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md`](../design/FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md) unit `FNU2c-1` (`FN7a`, Contract `1.33`, `claire.db` v78, `client.db` v17).

### 32.1 Profile Media, Fields, and `indexable` (`claire.db` v78)

- `accounts` adds `avatar_media_key`, `header_media_key`, `profile_fields_json` (max 4 `{name, value}` `PropertyValue` items), and `indexable` (`DEFAULT 1`), plus `federation_profile_media` (`src/claire/store/federation_profile_media.py`).
- `GET` / `PATCH /api/account/profile`, `POST` / `DELETE /api/account/profile/avatar`, and `POST` / `DELETE /api/account/profile/header` (`src/claire/api/accounts_routes/federation_profile.py`) manage profile metadata and queue `update_actor` for active actors.
- `ActorRecord` adds `icon`, `image`, `fields`, and `indexable` (`src/claire/api/federation_routes.py`), and `AccountStore.purge` removes stored profile image files.

### 32.2 Image Pipeline, BlurHash, and Note Attachments (`client.db` v17)

- `src/claire/federation/media_images.py` validates uploaded `PNG`, `JPEG`, `WEBP`, `GIF`, `AVIF`, and `HEIC`/`HEIF` (`pillow-heif`) files with `Pillow` (converts `AVIF` and `HEIC`/`HEIF` inputs to universal `JPEG`/`PNG`/`WEBP`, caps decompression bombs via `MAX_IMAGE_PIXELS`, transposes and strips EXIF metadata, caps avatar at 2 MiB / 400x400, header at 2 MiB / 1500x500, and note images at 16 MiB, refuses an animated `GIF`/`WEBP`/`AVIF` with more than `MAX_ANIMATED_FRAMES` (500) frames or more than `MAX_ANIMATED_INPUT_PIXELS` (100,000,000) decoded canvas pixels over all frames, and re-encodes the animation frame by frame up to `MAX_ANIMATED_OUTPUT_PIXELS` (25,000,000) kept output pixels over all frames) and encodes a pure-Python `toot:blurhash`.
- `client.db` v17 adds `federation_media_uploads` (`src/claire/store/federation_media_uploads.py`) and `federation_notes.attachments_json`, cleaned on account purge (`purge_account_of_claire_db`) and note deletion (`DELETE /api/federation/notes/{note_id}`).
- Signed-in owners upload via `POST /api/federation/media` (synchronous `ready` status for images), inspect/edit via `GET`/`PATCH /api/federation/media/{media_id}`, and attach up to 4 images via `media_ids` / `media_alts` on `POST` / `PATCH /api/federation/notes`.
- Public `GET` / `HEAD /media/federation/{media_id}` serves active actor avatars/headers and attachments of non-deleted notes publicly while restricting unattached draft uploads to the owning session.
- `NoteRecord` emits `attachments` (`url`, `media_type`, `name`, `width`, `height`, `blurhash`, `focal_point`); timeline items keep integer `attachments` count and add `media` (proxied cleanly via `/media/remote/...` for remote items); `POST /api/federation/lookup` returns `actor.icon`, `actor.image`, `actor.fields`, `actor.indexable`, and `post.media`.


## 33. Asynchronous Video and Audio Media Pipeline (Unit FNU2c-2, Contract 1.34, 2026-12-09)

Design: [`FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md`](../design/FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md) unit `FNU2c-2` (`FN7a`, Contract `1.34`).

### 33.1 Isolated Media Daemon Client (`src/claire/federation/media_daemon.py`)

- Video (`MP4`, `WEBM`, `MOV`, `M4V`, max 99 MiB, 1 per `Note`) and audio (`MP3`, `OGG`, `WAV`, `FLAC`, `OPUS`, `AAC`, `M4A`, `3GP`, max 40 MiB, 1 per `Note`) processing is delegated to the standalone LGPL FFmpeg daemon (`sidecar/media/`).
- Requests (`POST /jobs`, `GET /jobs/{job_id}`, `DELETE /jobs/{job_id}`) are signed with `federation_internal.signed_headers` and the audience `claire-media-daemon` (`CLAIRE_MEDIA_KEY_FILE`, default `{data_dir}/auth/media_service.key`; the `media` container mounts only this key, read-only) over shared staging (`CLAIRE_MEDIA_STAGING_DIR`, prepared by `claire migrate`). When `CLAIRE_MEDIA_DAEMON_URL` is unset or unreachable, uploads fail closed with `503 media_processor_unavailable`.
- `BodyLimitMiddleware` permits up to 104 MiB on `POST /api/federation/media` only while keeping strict body limits on all other endpoints.

### 33.2 Async Upload, Poster Serving, and Contract 1.34 Shapes

- `POST /api/federation/media` returns `201` (`status: "ready"`) synchronously for images and `202` (`status: "queued"`) for video and audio uploads (`{media: {id, kind, status, url, poster_url, media_type, byte_size, width, height, duration, blurhash, alt_text, focal_point, error}}`).
- Polling `GET /api/federation/media/{media_id}` reconciles daemon progress, copies final media and video poster JPEG outputs into `MediaStore`, computes a BlurHash from the JPEG poster frame (`blurhash_from_bytes`), cleans up daemon state and transient staging files, and transitions rows to `ready` or `failed`.
- Public `GET` and `HEAD /media/federation/{media_id}/poster` serve active video poster JPEG images using the same draft/owner access rules as `/media/federation/{media_id}`.
- `POST` and `PATCH /api/federation/notes` enforce mutual exclusion (`<= 4` images OR `1` video OR `1` audio; `400 mixed_media_kinds`, `400 too_many_attachments`, `400 media_not_ready`), and `DELETE /api/federation/notes/{note_id}` cleans up both `store_key` and `poster_key` objects.
- Contract `1.34` extends `NoteAttachment` (`src/claire/api/federation_note_routes.py`) and `TimelineAttachment` (`src/claire/api/federation_routes.py`) with `kind`, `poster_url`, and `duration`. Timeline items and `POST /api/federation/lookup` proxy both remote media URLs and `poster_url` through `/media/remote/...`.


## 34. ActivityPub `Question` Polls and Voting (Unit FNU2d, Contract 1.35, 2026-12-09)

Design: [`FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md`](../design/FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md) unit `FNU2d` (`FN7d`, Contract `1.35`, `client.db` v18).

### 34.1 Outbound Poll Notes and Inbound Vote Ingestion

- `client.db` v18 adds `poll_json` to `federation_timeline_items` and `federation_notes`, adds `federation_poll_votes` (`src/claire/store/federation_polls.py`, cleaned in `client_db.purge_account` and note deletion), and extends `federation_client_outbox` with `"vote"`.
- `POST /api/federation/notes` accepts optional immutable `poll` (`options`: 2..4 distinct 1..50 char strings, `expires_in`: 300..2592000s default 86400, `multiple`: bool), rejecting simultaneous `media_ids` (`400 poll_with_media`). `PATCH /api/federation/notes/{note_id}` keeps `poll` immutable (`400 invalid_request`).
- `NoteRecord` and `TimelineObject` include `poll` (`PollData`: `multiple`, `options: [{title, votes_count}]`, `voters_count`, `closed_at`, `closed`).
- `POST /internal/federation/v1/inbox-events` adds `vote_option` (`string | null`) for inbound `Create(Note)` votes targeting a local `Question` (`target_iri`), honoring peer refusals, domain blocks, per-account actor blocks, expiry, and single/multi deduplication, then scheduling coalesced/throttled `update_note` outbox tasks (`VOTE_UPDATE_COOLDOWN_SECONDS`).

### 34.2 Timeline and Lookup Poll Voting

- Signed-in active actors vote on open polls via `POST /api/federation/timeline/{item_id}/vote` (`{"choices": int[]}`), returning `200 {"poll": {..., "own_votes": int[]}}` and refusing `409 not_actor`, `404 item_not_found`, `404 not_a_poll`, `400 blocked_domain`, `403 blocked_actor`, `400 poll_closed`, `400 already_voted`, and `400 invalid_choices`.
- Outbound votes enqueue `"vote"` tasks on `GET /internal/federation/v1/client-tasks` (`target` = poll author IRI, `object_iris` = `[poll_object_iri]`, `content` = chosen option title) and tally same-server polls directly without double-counting.
- Timeline responses, note views, and `POST /api/federation/lookup` (`kind: "post"`) expose `poll` including authenticated `own_votes`.


## 35. Fedify Tooling, Dev Debugger, and Linting (Unit FNU2e, 2026-12-09)

Design: [`FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md`](../design/FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md) unit `FNU2e`.

### 35.1 Development-Only Debugger and OTel Traces

- `sidecar/fedify/src/sidecar.ts` reads `CLAIRE_FEDIFY_DEBUG` only after checking `Deno.permissions.querySync` so production containers keep their strict `--allow-env` allowlist without throwing `NotCapable`.
- By default (`CLAIRE_FEDIFY_DEBUG` unset or disabled), `/__debug__` returns `404` and no trace exporter runs.
- When `CLAIRE_FEDIFY_DEBUG=1` in development, the sidecar configures `@opentelemetry/sdk-trace-base` (`BasicTracerProvider`) + `@fedify/fedify/otel` (`FedifySpanExporter`) and wraps the `Federation` handler with `@fedify/debugger` (`createFederationDebugger`) at `/__debug__`.

### 35.2 Linting, `@fedify/testing`, and `@fedify/cli` Workflows

- `sidecar/fedify/deno.json` runs `deno check --frozen src/main.ts tests/ e2e/ && deno lint` in `deno task check` and locks `@fedify/testing`, `@fedify/debugger`, and `@opentelemetry/sdk-trace-base` within `PERMITTED_LICENSES` (`sidecar/fedify/THIRD_PARTY_LICENSES.md`).
- `@fedify/lint` is excluded from production `deno.lock` because its transitive `eslint` -> `argparse` dependency uses `Python-2.0`; `sidecar/fedify/README.md` documents how to run it as a manual non-locked audit alongside `@fedify/cli` dev commands (`fedify lookup`, `fedify tunnel`, `fedify webfinger`, `fedify nodeinfo`).
- `sidecar/fedify/tests/lookup_test.ts` and `sidecar/fedify/tests/sidecar_test.ts` cover mock `@fedify/testing` federation contexts (`Question` poll lookup and `ap://` refusal) and `/__debug__` default-off vs enabled behavior.


## 36. FEP-ef61 and FEP-fe34 Portable Identity Core (Unit FNU3a, Contract 1.36, 2026-12-09)

Design: [`FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md`](../design/FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md) unit `FNU3a` (Wave 7, Contract `1.36`, `auth.db` v11, `claire.db` v79, `client.db` v19).

### 36.1 Portable Keys and Schema Storage

- `auth.db` v11 (`src/claire/store/auth_db.py`, `src/claire/store/actor_keys.py`) expands the `actor_keys` `alg` check constraint to `('rsa2048', 'ed25519', 'portable_ed25519')`.
- `actor_keys.ensure_portable_key` and `actor_keys.import_portable_key` create or store encrypted Ed25519 keys for personal accounts (`account_id >= 1`) and derive `did:key:z6Mk...` identifiers (`actor_keys.portable_did_from_public_jwk` using multicodec `0xed 0x01` + base58btc). `SERVER_ACTOR_ID` (`account_id = 0`) and Lane B shared KB actors (`kb_actor_keys`) never use portable keys.
- `claire.db` v79 adds `portable_did`, `portable_actor_path`, `portable_gateways_json`, `aliases_json`, and `moved_to_iri` to `accounts` (`src/claire/store/accounts.py`) plus `portable_path` to `federation_objects` (`src/claire/store/federation.py`). `client.db` v19 adds `portable_path` to `federation_notes` (`src/claire/store/federation_notes.py`).
- Default paths for new Claire accounts and objects are `/ap/actors/{public_id}` and `/ap/objects/{public_id}`, while imported external accounts and objects preserve their original relative paths.

### 36.2 Contract 1.36, URI Normalization, and Edge Routing

- `src/claire/api/federation_routes.py` updates `CONTRACT_VERSION` to `"1.36"` and adds `portable_did`, `portable_actor_path`, `gateways`, `aliases`, and `moved_to` to `ActorRecord`, `"portable_ed25519"` to `ActorKey.alg`, `portable_did` and `portable_path` to `ObjectRecord`, and `portable_did` and `portable_path` to `NoteRecord` (`src/claire/api/federation_note_routes.py`). Whenever `portable_did` is set on a local `ActorRecord`, `gateways` includes the normalized server origin so Fedify `verifyPortableObjectProof` resolves the actor gateway.
- `GET /internal/federation/v1/portable?did=<did>&path=<path>` (`PortableResolveResponse`) resolves a local DID and relative path to `200 {"kind": "actor" | "note" | "object", "public_id", "actor_public_id"}`, `410 {"error": "gone", "gone_at"}` for tombstoned actors or deleted notes/objects, or `404 {"error": "not_found"}`.
- `src/claire/federation/portable.py` centralizes `ap://`, `ap+ef61://`, and `https://{gateway}/.well-known/apgateway/{did}{path}` parsing, Compatible Identifier construction, and DB-backed local actor/object resolution across internal routes, reply/mention/opinion matching, and note composition.
- `src/claire/store/federation_blocks.py` normalizes `ap://`, `ap+ef61://`, and gateway-wrapped portable actor IRIs to canonical `ap://{did}{path}` across block insertion and lookups, while `federation_store.iri_host` keeps DNS domain blocks scoped to gateway HTTP(S) origins.
- `ops/edge/claire/routes.conf` adds `location ^~ /.well-known/apgateway/` routing Compatible Identifier traffic to `claire/federation_location.conf` while keeping `SERVER_ACTOR_ID` and shared KB federation on `/ap/...`.


## 37. Hashlink Media Gateway (Unit FNU3b, Contract 1.37, 2026-12-10)

Design: [`FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md`](../design/FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md) unit `FNU3b` (Wave 8, Contract `1.37`, `claire.db` v80, `client.db` v20).

- `src/claire/store/actor_keys.py` exports `encode_base58btc` and `decode_base58btc`, and `src/claire/federation/portable.py` adds `sha256_multibase` and `is_valid_sha256_multibase` producing canonical `zQm...` strings (`'z'` + base58-btc of `0x12 0x20` + SHA-256) matching Fedify `computeDigestMultibase` and `parseDigestMultibase`.
- `claire.db` v80 (`src/claire/store/db.py`, `src/claire/store/federation_profile_media.py`) adds `digest_multibase` and a partial index on `federation_profile_media`, populated on avatar and header upload in `src/claire/api/accounts_routes/federation_profile.py`.
- `client.db` v20 (`src/claire/store/client_db.py`, `src/claire/store/federation_media_uploads.py`) adds `digest_multibase` and `poster_digest_multibase` with partial indexes on `federation_media_uploads`, populated on note image upload and async video/audio + poster completion, and serialized into `federation_notes.attachments_json` (`src/claire/api/accounts_routes/federation_notes.py`).
- Contract `1.37` (`src/claire/api/federation_routes.py`, `src/claire/api/federation_note_routes.py`) bumps `CONTRACT_VERSION` to `"1.37"`, adds `digest_multibase` to `ActorMedia`, adds `digest_multibase` and `poster_digest_multibase` to `NoteAttachment`, and serves `GET`/`HEAD /internal/federation/v1/hashlink/{digest}` from Claire's configured media store (supporting `Range` / `206` while refusing unattached drafts, deleted notes, inactive accounts, and malformed digests with `404`).
- `sidecar/fedify/src/` registers `setHashlinkMediaDispatcher` on `/.well-known/apgateway/hl:{digest}` (normalizing valid multibase digests to canonical base58-btc `zQm...` before calling `/internal/federation/v1/hashlink/{digest}`) and emits `https://{gateway}/.well-known/apgateway/hl:{digest}` URLs for portable actor `icon`/`image` (`actors.ts`) and portable `Note`/`Question` attachments and posters (`notes.ts`).


## 38. Portable Identity Export, Import, and `Move` Migration (Unit FNU3c, Contract 1.38, 2026-12-10)

Design: [`FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md`](../design/FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md) unit `FNU3c` (Wave 9, Contract `1.38`, `claire.db` v81).

- `claire.db` v81 (`src/claire/store/db.py`, `src/claire/store/federation.py`) rebuilds `federation_outbox` idempotently to allow `kind='move'` in its `CHECK` constraint and adds `migrate_follower_actor` (`src/claire/store/federation_client.py` adds `migrate_following_actor`).
- `src/claire/api/federation_routes.py` bumps `CONTRACT_VERSION` to `"1.38"`, extends `OutboxTaskItem.kind` with `"move"`, and handles verified inbound `Move` inbox events (`object_iri` old actor -> `target_iri` new actor) by migrating `federation_followers` and replacing accepted follows of the old actor with pending follows to the new actor (respecting per-account blocks and blocked domains).
- `src/claire/federation/portable_migration.py` and `src/claire/api/accounts_routes/federation_migration.py` expose `/api/account/federation/portable`, `/export` (PBKDF2-HMAC-SHA256 `600,000` iterations + AES-256-GCM `"claire-portable-v1"` JSON bundle, step-up authenticated, with `include_media` defaulting to `true` to embed media blobs up to 25 MiB total / 10 MiB per blob since `FNU7`), `/import` (encrypted Claire bundle with pre-write `media_blobs` SHA-256 digest verification `400 invalid_media_digest` or raw Fedify Collective Ed25519 key in JWK or multibase, step-up authenticated, `409 did_already_registered` duplicate check; before its first write, a bundle note with an IRI field (`in_reply_to_iri`, `audience_iri`, `quote_of_iri`, `quote_author_iri`) or an attachment `url`/`poster_url` that is not an `http(s)` IRI gives `400 invalid_bundle` (`portable_migration._check_notes`), and `content_html` is cleaned with `notes.clean_note_html`; the note page links `in_reply_to_iri` only when it is `http(s)`), `/move` (`moved_to_iri` + `lock_after_move` default `true` setting `accounts.moved_locked` in `claire.db` v94 + `"move"` and `"update_actor"` tasks, step-up authenticated), and `/unlock` (step-up authenticated unlock clearing `accounts.moved_locked` and `moved_to_iri` and queuing `"update_actor"`, `FNU7` Section 43.1).
- `sidecar/fedify/src/` sends DID-signed `Move` activities for `"move"` outbox tasks (`ActorRecord.moved_to`) and verifies `alsoKnownAs` on inbound `Move` activities before forwarding to `/internal/federation/v1/inbox-events`.


## 39. Private Network Federation Allowlist (Contract 1.39, 2026-12-10)

Design: [`PRIVATE_NETWORK_FEDERATION_DESIGN.md`](../design/PRIVATE_NETWORK_FEDERATION_DESIGN.md) (Contract `1.39`, zero schema migration).

### 39.1 Policy and Storage

- **FQDN normalization and 3-way IP classifier** (`src/claire/federation/private_network.py::normalize_private_allowlist_host`, `src/claire/federation/private_network.py::classify_ip`, `src/claire/federation/private_network.py::evaluate_host_addresses`, and `sidecar/fedify/src/private_network.ts`):
  - Allowlist entries accept lowercase ASCII FQDNs with at least two DNS labels (max 253 characters, IDNA-encoded). IP literals, wildcards, schemes, paths, ports, credentials, control characters, single-label names, `localhost` / `*.localhost`, and this server's own `canonical_origin` or `handle_host` are rejected.
  - Each entry matches only the exact FQDN by default (`include_subdomains: false`); when enabled explicitly, it also matches strict subdomains (`*.host`).
  - Resolved IPs unwrap IPv4-mapped IPv6 (`::ffff:0:0/96`) and reject IPv6 zone identifiers before 3-way classification: `permitted_private` (`10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`, `100.64.0.0/10`, `fc00::/7`), `public`, and `strictly_prohibited` (loopback, link-local / IMDS `169.254.0.0/16` and `fe80::/10`, the metadata addresses `100.100.100.200` and `fd00:ec2::254` inside the permitted ranges, unspecified, multicast, broadcast, reserved, documentation, benchmarking, NAT64, 6to4, Teredo).
  - Multi-record DNS evaluation fails closed: any `strictly_prohibited` IP denies immediately even for allowlisted FQDNs and never records a blocked-subdomain notice; mixed `[public, permitted_private]` results require an allowlist match.
- **Persistent allowlist** (`src/claire/federation/private_network.py::get_private_allowlist`, `src/claire/federation/private_network.py::save_private_allowlist`): stored as JSON (`version: 1`) in `claire.db` `server_settings["federation_private_allowlist"]` (max 100 entries sorted by `host` ascending, note max 200 characters). Corrupted JSON fails closed with `RuntimeError` (Principle `C1`).
- **Ephemeral blocked-subdomain store** (`src/claire/federation/private_network.py::record_private_blocked_batch`, `src/claire/federation/private_network.py::read_private_blocked`, `src/claire/federation/private_network.py::prune_allowed_blocked`, `src/claire/federation/private_network.py::dismiss_private_blocked`): stored in `data/run/federation_private_blocked.json` (max 50 entries, 24-hour TTL, atomic temp-file + `os.replace` under a thread lock; satisfies Principle `A4` with no `claire.db` table). Notices are recorded only when a blocked private host is a strict subdomain of an allowlisted parent with `include_subdomains=false`, and are pruned automatically when allowlist changes cover or remove that parent.

### 39.2 Contract 1.39 and Sidecar Outbound Enforcement

- **Internal API contract 1.39** (`src/claire/api/federation_routes.py::CONTRACT_VERSION`, `src/claire/api/federation_routes.py::ServerRulesResponse`, `src/claire/api/federation_routes.py::PrivateBlockedRequest`, `src/claire/api/federation_routes.py::PrivateBlockedResponse`, `src/claire/store/federation.py::server_rules`, `src/claire/store/federation.py::server_rules_etag`, `sidecar/fedify/src/internal_api.ts`):
  - `GET /internal/federation/v1/server-rules` includes sorted `private_allowlist: [{host, include_subdomains}]`. Any allowlist change rotates `server_rules_etag` in `GET /config`, so the sidecar refreshes rules within the 5-second config cache window.
  - `POST /internal/federation/v1/private-blocked` accepts 1 to 50 deduplicated events (`host`, `parent_host`, `context` in `fetch | delivery | webfinger | key_fetch`, `count`, `last_at`), re-verifies each parent against `claire.db`, and merges valid events into `data/run/federation_private_blocked.json`. Shared fixtures are in `tests/fixtures/federation_contract/server_rules.json` and `tests/fixtures/federation_contract/private_blocked.json`.
- **Outbound SSRF guard and `FS1` interlock** (`sidecar/fedify/src/main.ts`, `sidecar/fedify/src/private_network.ts`, `sidecar/fedify/src/sidecar.ts`):
  - `main.ts` layers `loopbackFetch(ssrfGuardFetch(realFetch))` on `globalThis.fetch` and constructs `Sidecar` with `ssrfGuardInstalled: true` and `discoveryFetch: realFetch`.
  - `#federationFor` enables Fedify `allowPrivateAddress` only when `config.allow_private_addresses || (this.#ssrfGuardInstalled && rules.privateAllowlist.length > 0)` and rebuilds `Federation` only when that boolean or origin/version changes.
  - `ssrfGuardFetch` checks every outbound request and redirect hop against the 3-way IP classifier and allowlist, throws Fedify `UrlError` on refusal, emits rate-limited warnings, and buffers blocked-subdomain events in `PrivateBlockedCollector` (flushed every 60 seconds via `runServerReports`, on SIGTERM/SIGINT, and on a 5-second debounced timer).
  - Knowledge federation deliveries (`sidecar/fedify/src/pinned_fetch.ts`, `sidecar/fedify/src/knowledge.ts`) and inbox key refusal notices (`sidecar/fedify/src/key_address.ts`) evaluate the same policy while preserving TCP/TLS SNI pinning and reporting blocked-subdomain events (`delivery`, `key_fetch`).
- **Bounded Related Host Discovery** (`sidecar/fedify/src/discover.ts`, `sidecar/fedify/src/sidecar.ts`):
  - HMAC-signed `GET /internal/discover-hosts?target=<fqdn-or-handle>` runs one read-only pass in sequence: `host_meta` -> `webfinger` -> `nodeinfo` -> `actor` (with one server-actor signed retry on HTTP 401).
  - Hard caps: 15-second total deadline, 5 seconds per request, max 3 manual redirects (each hop re-checked), 256 KiB per response body, max 8 outbound HTTP requests, max 32 DNS-classified candidates (`private | public | prohibited | unresolved`). Outbound discovery fetches are restricted to `seed_host`, `*.seed_host`, and the persistent allowlist, and never mutate `claire.db`.

### 39.3 Admin REST API, Media Proxy, and Console Tab

- **Admin routes** (`src/claire/api/accounts_routes/federation_private_allowlist.py::routes`, `src/claire/api/accounts_routes/federation_private_allowlist.py::fetch_discover`, `src/claire/api/security.py::ROUTE_POLICY`): all routes use `_system("admin", "none")`, return `Cache-Control: no-store`, and return 404 to non-admin callers.
  - `GET`/`HEAD /api/admin/federation/private-allowlist`: returns `entries`, `blocked_events`, `max_entries`, `dev_allow_all_private`, and `sidecar_available`.
  - `POST /api/admin/federation/private-allowlist`, `PATCH /api/admin/federation/private-allowlist/{host}`, `DELETE /api/admin/federation/private-allowlist/{host}`, `DELETE /api/admin/federation/private-allowlist/blocked`, and `DELETE /api/admin/federation/private-allowlist/blocked/{host}`: require `same_origin` and step-up `require_recent_auth`, prune stale blocked notices, and record `admin_audit` entries.
  - `POST /api/admin/federation/private-allowlist/discover`: requires `same_origin`, enforces a 10-request per 60-second per-admin rate limit, calls sidecar `GET /internal/discover-hosts`, and enriches candidates with `already_allowed`, `selectable`, and `reason`.
- **Media proxy** (`src/claire/federation/media_proxy.py::MediaProxy`, `src/claire/federation/media_proxy.py::MediaFetcher`, `src/claire/federation/private_network.py::check_media_address`): loads `private_allowlist` from `claire.db`, checks every initial URL and redirect hop against the 3-way IP classifier, blocks loopback and IMDS for all admin allowlist entries, and records blocked-subdomain notices (`source="media_proxy"`, `context="media_proxy"`).
- **Admin Console UI** (`src/claire/api/accounts_routes/console_federation_panels.py::admin_federation_body`, `src/bible/static/js/console_admin.js`): adds the 5th tab (`id="private"`, icon `lock`) mounting `#admin-federation-private-host` with up to three direct sibling `.console-subcard` cards (Blocked-Subdomain Notices when non-empty, Allowed Private FQDNs with live `input[type="checkbox"][switch]` toggles and remove confirmation, and Related Host Discovery with explicit checkbox confirmation and zero auto-add).
- **Tests**: `tests/test_private_network_federation.py`, `sidecar/fedify/tests/private_network_test.ts`, `sidecar/fedify/tests/sidecar_test.ts` (`FS1`), and `e2e/federation_private_allowlist.spec.js`.

## 40. Language Data and Reader Translation (Unit FNU4, 2026-12-13)

Design: [`FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md`](../design/FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md) unit `FNU4` (the data graph, the workflow graph, and stored translations). Contract `1.39` does not change. `client.db` versions 21 and 23. `claire.db` does not change.

### 40.1 Language Data of Notes and Documents

- **Outgoing note** (`sidecar/fedify/src/notes.ts`, `buildNote`): with a language, the `Note` or `Question` has `content` with `contentMap` and, for a content warning, `summary` with `summaryMap`. Without a language (`NoteRecord.language` null) it has no language map. A poll option and a media description have no `nameMap`.
- **Outgoing document**: no change (Section 4.4: `nameMap`, `summaryMap`, `contentMap` from `name_language` and `content_language`). `src/claire/api/federation_routes.py::published_text_languages` is the one rule; `src/claire/api/federation_routes.py::published_object_content_language` gives the content language to the views.
- **Incoming post** (`sidecar/fedify/src/timeline.ts`, `postLanguage`): the language is the first language tag of the content that is not `und`, then of the summary, then of the name. Fedify 2.4.6 gives a plain string first for an object with `content` and `contentMap` (measured 2026-12-13), thus each value is read. No language is detected from the text. A post that was stored before this unit keeps `language` NULL until its next `Update` or fetch.
- **Script rule** (`src/claire/translation/scripts.py::can_be`, `src/claire/translation/scripts.py::outside_all`, `src/claire/translation/scripts.py::first_possible`): from the letters of a text, the rule tells only that the text cannot be in a language (a text whose letters are kana is not Korean). `True` means that the scripts agree, `None` that the rule has no answer (a language without a rule, or a text without letters). The rule reads the first 4,000 letters, and a language is possible when half of the letters or more are in its scripts.
- **Default language of a new note**: Section 25.3 rule 5. The composer of User Home has "Automatic" (the request has no `language`) and the preferred languages of the account (`src/bible/static/js/user_home_ap.js`, one `GET /api/me` when the form opens first).
- **Views**: the cards of an own `Article` on User Home, the own-`Article` parent of a thread, and the items of `post_interactions.py` and `opinion_actions.py` have the content language of the object in `language`. The item of a rendition of another Claire server has `language` null (not done).

### 40.2 Translation Services

Code: `src/claire/translation/providers.py::TranslationClient`. Each request has the texts as HTML, follows no redirect, has a time limit of 20 seconds, and gets one more attempt after 429, 529, or a server error. An error is `src/claire/translation/providers.py::TranslationError` with a code (`auth_failed`, `quota_exceeded`, `rate_limited`, `too_large`, `rejected`, `service_error`, `network`, `bad_response`) and a message without the key.

| Service | Request | Notes |
| :--- | :--- | :--- |
| `deepl` | `POST https://api.deepl.com/v2/translate` (a key that ends with `:fx`: `https://api-free.deepl.com`), header `Authorization: DeepL-Auth-Key`, JSON `text`, `target_lang`, optional `source_lang`, `tag_handling: "html"` | The target needs a variant for English (`EN-US`, `EN-GB`), Portuguese (`PT-PT`, `PT-BR`), and Chinese (`ZH-HANS`, `ZH-HANT`). 456 is `quota_exceeded`. [unverified against the live service] |
| `google` | `POST https://translation.googleapis.com/language/translate/v2`, header `X-Goog-Api-Key`, JSON `q`, `target`, optional `source`, `format: "html"` | Cloud Translation Basic v2. Advanced v3 accepts no API key. [unverified against the live service] |
| `azure` | `POST https://api.cognitive.microsofttranslator.com/translate?api-version=2026-06-06`, headers `Ocp-Apim-Subscription-Key` and (with a region) `Ocp-Apim-Subscription-Region`, JSON `inputs` (`text`, `textType: "html"`, optional `language`, `targets`) | [unverified against the live service] |
| `libretranslate` | `POST {endpoint}/translate`, JSON `q`, `source` (`auto` or a code), `target`, `format: "html"`, optional `api_key` | Measured with LibreTranslate 1.10.0 (local container, 2026-12-13): it gives one detected language for the texts of a request; it obeys `translate="no"`; its language detection reads the tags and attributes of HTML and then gives a wrong language. Thus, for a text without a known language, the adapter asks `POST {endpoint}/detect` with the plain text first. |

The address of a LibreTranslate server (`src/claire/translation/providers.py::check_endpoint`): `https` for each host; `http` only for `localhost`, a private or loopback address, or a host name without a dot (a container name).

### 40.3 Settings

- **Server** (`src/claire/store/translation_settings.py`): one JSON value in `claire.db` `server_settings` (key `translation`): `provider` (`none`, `deepl`, `google`, `azure`, `libretranslate`), `endpoint`, `region`, `daily_characters` (100,000 when no number is stored; 0 is no limit), and the API key (encrypted with `SecretService`, additional authenticated data `translation:api_key`). The key belongs to one service: a change of the service without a new key removes the stored key. A second value (key `translation_test`) has the result of the last test. No environment variable. Each request reads the settings: a change applies at once.
- **Account** (`src/claire/store/translations.py::auto_mode`, `client.db` `translation_account_settings`): when the server sends a request to the service without the button: `off` (never; the default), `unlisted` (a language outside the preferred languages), or `not_first` (each language that is not the first one). The card "Translation" (`#settings-translation`) on `/account/profile` saves it. A stored translation needs no request: with `off` it shows as with `unlisted` (Section 40.5 step 4).
- **Languages of the reader**: the preferred languages that apply to the account (the own list, else the server default language). Their first item is the target language. An account without a list reads the interface language of the request.

### 40.4 Routes

Code: `src/claire/api/accounts_routes/translation.py::routes`. Access rules: `src/claire/api/security.py::ROUTE_POLICY`.

| Method | Path | Result |
| :--- | :--- | :--- |
| `GET` | `/api/translations/state` | For an account: `available`, `signed_in`, `provider`, `auto`, `auto_modes`, `languages`, `target_language`. A visitor without an account gets no answer (the access rule). |
| `PUT` | `/api/translations/preference` | Body `{"auto"}`. 200: the state. 400 `invalid_request`. |
| `POST` | `/api/translations` | Body `{"object": address, "part": "post" or "body", "mode": "auto" or "manual"}`. 200 `{"translated": true, "provider", "source_language", "target_language", "detected", "cached", "name", "summary", "content_html", "plain_text", "segments", "lead_mentions", "poll_options", "attachment_names"}` or `{"translated": false, "reason", "source_language", "target_language"}`. 400 `invalid_request`, 404 `not_found`, 409 `translation_not_configured`, 429 `daily_limit` or `rate_limited`, 502 `translation_failed` with `code`. |
| `GET` | `/api/admin/translation` | `{"translation"}`: the settings without the key (`api_key_set`), `last_test`, and `usage` (requests and characters of the UTC day and of 30 days, and the number of stored translations). |
| `PUT` | `/api/admin/translation` | A partial update: `provider`, `api_key`, `clear_api_key`, `endpoint`, `region`, `daily_characters`. Same origin and a recent authentication. The stored translations stay after a change of the service. The audit record `translation.update` has the names of the changed settings. |
| `POST` | `/api/admin/translation/test` | One request with a sample sentence (English, or Korean when the first language of the administrator is English). `{"test": {"ok", "provider", "source_language", "target_language", "sample", "translated", "error_code", "detail", "tested_at"}}`. 409 `translation_not_configured`. Audit record `translation.test`. |

The console section `/admin/translation` (`src/claire/api/accounts_routes/translation.py::admin_translation_body`, `initTranslationSection` of `src/bible/static/js/console_admin.js`) shows the selected service, the last test, the use numbers, and the form.

### 40.5 Path of One Translation

1. **Source** (`src/claire/translation/sources.py::object_source`). The request names an object by its address; it has no text. An address of this server (`src/claire/federation/portable.py::local_object_public_id`) gives a published document or a note that is public now (`src/claire/api/federation_quote_routes.py::quoted_object`): the card of a document is its title and its abstract, the part `body` is the text of the page of the document (its title, the summary of the latest extraction, and its compiled body; also for a rendition object), and a note has its content, content warning, poll options, and media descriptions. An address of another server gives a stored timeline item (the row of the reader first) or an opinion that is not hidden; such a post has only the part `post`. The summary of an `Article` of another server does not go to the service (its content has the same abstract).
2. **Decision** (`src/claire/translation/service.py::decide`). No letters: `no_text`. A language of the object that the script rule excludes for its text is a wrong label, and the object then has no known language. A manual request translates when the language is not the target language (`same_language`). An automatic request needs the automatic translation of the account (`auto_off`) and translates a language that the reader does not read (`reader_language`): with `unlisted` these are the languages of the list, with `not_first` only the first one. An object without a known language is translated automatically only when the script rule excludes each language that the reader reads (`language_unknown`); the service then detects the language. The answers `auto_off` and `language_unknown` of an automatic request send nothing to a service, but step 4 still gives a stored translation.
3. **Texts** (`src/claire/translation/service.py::plan`, `src/claire/translation/markup.py`). The leading mention row of a post stays out. A mention, a hashtag, a link whose text is an address, an `h-card` wrapper, and code get `translate="no"`. A plain text (title, content warning, poll option, media description) goes as escaped HTML. A document body goes in parts of 6,000 characters at most; a cut is never in a tag, and a part without prose stays as it is.
4. **Stored translation and limits** (`src/claire/translation/service.py::translate_source`, `src/claire/store/translations.py`). `stored_translations` has one row for an object (its address and its part) and a target language: the hash of the source texts (`src/claire/store/translations.py::source_hash`), the service, the source language, and the translated texts. An object of this server has one address there (`{origin}/ap/objects/{id}`), also when the request names its portable address. The stored translation gives the reply without a request and without a count, for each reader with that target language and with each selected service. An automatic request of a reader without the automatic translation (`auto_off`), or for an object without a known language (`language_unknown`), gets only the stored translation, and only when the reader does not read its source language (with `off` the languages of the list count, as with `unlisted`). A row with another hash (the object changed) is not used, and the next translation replaces it. Without a stored translation: the characters of the account on the UTC day with the new texts must not be more than `daily_characters` (`daily_limit`), and the account has 60 requests in 60 seconds (`rate_limited`, in the memory of the process). One request for the same object and target language runs at a time. The translation and the use are stored. **A stored translation has no time limit; it goes with its object**: at the `Delete` of the author (`src/claire/store/federation_client.py::delete_timeline_items`, `src/claire/store/federation_opinions.py::delete_opinion`), at the delete of an own note (`src/claire/store/federation_notes.py::delete_note` and `mark_note_deleted`), at a domain suspend or server purge (`src/claire/federation/server_purge.py::suspend_cleanup` and `purge_server`), and in the daily cleanup of the `api` process after the retention run (`src/claire/translation/service.py::sweep_stored`: a post of another server without a timeline item or an opinion, and an object of this server that is withdrawn, deleted, or not public). A use record goes after 90 days.
5. **Check of the source language.** A detected language (also the language of a stored translation of an object without a named language) that the script rule excludes for the text gives no translation (`language_unknown`). A detected language that the reader reads gives none (`reader_language`, or `same_language` for a manual request).
6. **Reply** (`src/claire/translation/service.py::build_fields`). `content_html` is clean HTML without the leading mention row: `src/claire/api/usercontent.py::sanitize_remote_html` for a post, and `src/claire/translation/service.py::clean_document_html` for a document body (`class` and `id` stay, because they carry the layout and the footnote links of the compiled body). `segments` (`src/claire/federation/opinions.py::text_segments`) and `plain_text` (`src/claire/api/usercontent.py::remote_item_text`) are the forms of the same body that the pages show. A plain field that came back empty keeps its original text.

### 40.6 Pages

`src/bible/static/js/translation.js` (`window.ClaireTranslation`) is one module for all pages; it does not know the page (the pattern of `ap_interactions.js`). A page puts `controlHtml` into each post, reads `fieldsFor` when it makes the HTML of the post, calls `observe` after a render, gives each click to `handleClick`, and makes the post again when `onChange` fires. The control is the button "Translate" (`post.translate.action`), the state of a request, or the line with the service and the source language and the switch "Show original" / "Show translation". For a post in a language outside the preferred languages (or without a language), and with `not_first` for each post in another language than the first one, a request with the mode `auto` starts when the post comes into view (3 requests at a time): the server gives the stored translation, and with the automatic translation of the account it makes a new one. A post in a language of the list has the button. The module sends no text and puts no content of a post into the page. A visitor without an account sees no control. The styles are in `src/bible/static/css/translation.css`.

- **User Home** (`src/bible/static/js/user_home_ap.js`): each card (a note or a document) and each entry of the thread view has the control in its meta line. The control and the text that a translation changes are in slots (`.tr-slot`, elements without a box); a change makes only the slots of that post again, thus an open reply panel or edit form stays. A note shows the translated `content_html` and content warning, a document card the translated title and abstract. The page asks for the state only when the viewer has an account.
- **`/syndication`** (`src/bible/static/js/syndication_client.js`): each row of the stream and each post of the thread view has the control. The list shows `plain_text`, the thread view `segments`, and the title, the content warning, the poll options, and the media descriptions change too. The formatted body in the sandbox frame stays the original. The profile view and the lookup view use the same functions.
- **Silvercord document page** (`src/claire/api/server.py::create_app`, handler `_document_permalink_page`; `src/bible/static/js/silvercord.js`): for an account, and only for a published object that is public now, the page data has `translation` (`object`: the address of the object of the page, of the rendition object on a rendition page; `language`: its content language). The control is below the metadata of the document (`#sc-translate`). With the part `body`, the title, the abstract card, and the body show the translation; the translated body goes through the render path of the original body (`renderBodyHtml`, `enhanceDocumentBody`). The control is not there while the body area shows a rendition of another server.
- **Silvercord note page and opinions tab** (`src/claire/api/templates/note_item.html`, `src/bible/static/js/silvercord_opinions.js`): the note and each opinion with text have the control; the body and the content warning change.
- **Language attributes**: the body element of a note page and of a document page has `lang` (the language of the note; `ko` for the text of a document, the value of the citation tags), and a translated text has the target language.

### 40.7 Limits

- Only LibreTranslate was observed live. The requests to DeepL, Google, and Azure follow their documentation of 2026-12-13.
- The list of languages of a service is not read: a target language that the service does not have gives 502 `translation_failed` with the code `rejected`.
- A post with a wrong label that is the first preferred language of the reader shows no control (the page hides the control for the first language before a request).
- The body of a rendition of another Claire server has no translation.
- The rate limit is in the memory of one process.
- A stored translation is for a signed-in account, and only while the server has a service selected. A visitor without an account gets none.
- The E2E specs use recorded answers of the routes. They do not cover the mode `not_first`, the title of a document card, and the media descriptions; the page `private_profile.html` was not observed in a browser.

### 40.8 Tests

- `tests/test_translation.py`: the request and the answer of each service with `httpx.MockTransport`, the error codes, the address rule, the settings store, the tables of `client.db` (a stored translation without a time limit, the change of an object, the delete with the object), and two tests of the routes in a real app (the feature end to end: service selection, preferred languages, the button, the stored translation for a second reader with and without the automatic translation, the automatic translation, the script rule, the daily limit, the service test, a remote post with mentions, hashtag, poll and media description, the card and the body of a published document, a change of the service that keeps the stored translations, and the cleanup).
- `sidecar/fedify/tests/notes_test.ts` (`summaryMap`), `sidecar/fedify/tests/timeline_test.ts` (`postLanguage`), `tests/test_e2e_federation_outbound.py` (the language of a new note), `tests/test_user_home_threads.py`, `tests/test_post_interactions.py`, and `tests/test_federation_opinions.py` (the language of an `Article` in the views).
- `e2e/translation_stream.spec.js` and `e2e/translation_silvercord.spec.js`: the control on User Home, `/syndication`, and the Silvercord pages.

## 41. Mastodon-Compatible Client API (Unit FNU5, 2026-12-13)

Design: [`FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md`](../design/FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md) unit `FNU5` (the data graph, the two workflow graphs, the comparison with the functions of Fedify, and the decisions of the agent `FQ1` to `FQ16` that wait for the owner). Contract `1.39` does not change. `claire.db` version 84. `client.db` version 22. The sidecar does not change.

A client application of the Mastodon kind signs in to an account of this server with the OAuth server of Claire and then reads and writes the ActivityPub data of that account. The application that was observed is Flare.

### 41.1 What Flare Sends (Observation)

[measured] Subject: the released Linux desktop build `Flare-1.8.0.AppImage` (GitHub release `1.8.0`), 2026-12-13. Method: the program ran in a Docker container without a network, against a recording server that answered with the documented shapes of the Mastodon API; a stub browser recorded the authorization address; the screen was driven with `xdotool`. Flare is AGPL-3.0: no source code, no class file, and no text of the binary was read. Other builds (Android, iOS, macOS, Windows) were not observed. The record of the runs (request logs, screenshots, the report, and the script that starts the sandbox against a real server) is in the run folder `.dev/flare-probe/` of the checkout where the work was done; that folder is not in the repository.

| Step | What Flare sends | What it needs |
| :--- | :--- | :--- |
| Server detection (the person types the host) | `GET /xrpc/com.atproto.server.describeServer`, `GET /.well-known/nodeinfo`, the address of each NodeInfo link, `GET /api/v2/instance`, `POST /api/meta` with `{}`, and `GET /api/v1/instance` when version 2 failed. `User-Agent: ktor-client`, `Accept: application/json`. | A NodeInfo software name `mastodon`, or an instance answer with `title`. With the software name `claire-bible` and an instance answer, Flare shows "This server uses claire-bible, Flare will run in compatibility mode" and goes on as with Mastodon. A NodeInfo link of schema 2.1 works. A host without an instance answer gives "No servers found". |
| Registration ("Next") | `POST /api/v1/apps`, form-encoded: `client_name=Flare`, `redirect_uris=flare://Callback/SignIn/Mastodon`, `scopes=read write follow push`, `website`. | `client_id`, `client_secret`, and the one-text `redirect_uri` in the answer. |
| Authorization | The browser of the person opens `/oauth/authorize?client_id=…&response_type=code&redirect_uri=flare%3A%2F%2FCallback%2FSignIn%2FMastodon&scope=read%20write%20follow%20push`. No `state`, no PKCE. | The code comes back through the `flare://` scheme (the desktop entry registers it). A callback without `code` still makes a token request with the callback address as the code; the server refuses it (`invalid_grant`). |
| Token | `POST /oauth/token`, form-encoded: `client_id`, `client_secret`, `redirect_uri`, `scope`, `code`, `grant_type=authorization_code`. No `Authorization: Basic`, no `code_verifier`. | `access_token`. No refresh request was seen (also after an end time and after 401 answers), and the removal of the account in Flare sends no revocation. |
| After the token | `GET /api/v1/accounts/verify_credentials` (needs `id`; a failure stops the sign-in), `GET /.well-known/nodeinfo` again (it needs a list `links` that is not empty; a failure stops the sign-in), `GET /api/v1/markers?timeline[]=notifications` (each 60 seconds), `GET /api/v1/accounts/{id}`, `GET /api/v1/custom_emojis`, `GET /api/v2/instance`, `GET /api/v1/timelines/home?limit=20`, then `max_id=<last id>&limit=20`. | Each status needs `id` and `account.id`. Flare reads the body of an answer and not its status. |
| Other screens | Notifications (`GET /api/v1/notifications?limit=20`, with `exclude_types[]` for the mention filter and `min_id` for the badge; `POST /api/v1/markers` as JSON), search (`/api/v2/suggestions`, `/api/v1/trends/tags`, `/api/v1/trends/statuses`; `/api/v2/search?q=…&type=accounts&limit=20&following=false` and `type=statuses`, never `resolve`), a profile (`/api/v1/accounts/{id}`, `relationships?id[]=`, `statuses` with `pinned`, `exclude_replies`, `only_media`, `max_id`), the menus (`/api/v1/timelines/public?local=true` and `false`, `bookmarks`, `favourites`, `lists`), a status (`/api/v1/statuses/{id}`, `/context`), favourite and boost (`POST` without a body), a post (`POST /api/v1/statuses` as JSON with `Idempotency-Key`: `status`, `visibility: "public"`, `language`, `in_reply_to_id`, `media_ids`, `sensitive`), a media file (`POST /api/v1/media`, multipart, part `file`). The composer asks for `GET /api/v2/instance` for almost each typed character. | — |
| Not seen in any run | A streaming connection, a push subscription, filters, preferences, announcements, `/api/v2/media`, `/api/v2/notifications`, `/oauth/revoke`, a `Link` header use. | — |

With a host and a port in the server field, Flare 1.8.0 sends the token request and each later request to port 443. A server that Flare can use is on port 443.

### 41.2 OAuth: the Second API Family

Code: `src/claire/api/oauth.py`, `src/claire/api/mastodon_api/scopes.py`, `src/claire/api/mastodon_api/redirects.py`. The OAuth server is the one server of [`API_AND_MCP_GUIDE.md`](API_AND_MCP_GUIDE.md); a client is of the family `mcp` (a CIMD address or a client of `/oauth/register`) or of the family `mastodon` (an application of `POST /api/v1/apps`, `oauth_clients.api`).

| Step | Family `mcp` (no change) | Family `mastodon` |
| :--- | :--- | :--- |
| Registration | `POST /oauth/register` (JSON), or a CIMD address | `POST /api/v1/apps` (form or JSON): `client_name`, `redirect_uris` (one text with one address in each line, or a list), `scopes` (default `read`), `website`. Public, 60 registrations in 60 seconds for a client address. The answer is the `Application` entity with `client_id` and `client_secret` (shown one time, stored as a digest). 422 for a value that is not valid. |
| Redirect address | `https`, or loopback `http` | Also an address with an own scheme (`src/claire/api/mastodon_api/redirects.py::is_application_redirect_uri`; reserved schemes are refused) and `urn:ietf:wg:oauth:2.0:oob`. The match is exact (`src/claire/api/mastodon_api/redirects.py::redirect_uri_registered`). |
| Audience | `{origin}/mcp` | `{origin}/api/mastodon` (`src/claire/api/mastodon_api/scopes.py::api_resource`), fixed by the family of the `client_id`. A `resource` parameter with another value gives `invalid_target`. |
| Scope | `readonly`, `write` | The scope names of the Mastodon API (`src/claire/api/mastodon_api/scopes.py::parse_scope`), inside the scopes that the application registered (`invalid_scope`). |
| PKCE | Necessary (`S256`) | Optional. A request with a challenge must use `S256`, and its token request needs the verifier. |
| Consent page | Scope `readonly` or `write` with the write choice | The name of the application, the badge "Client application", the audience, each scope name, what the scopes permit, and the sentence that the application gets no access to the knowledge bases (catalog keys `auth.oauth.app.*`). No write choice. The answer adds the scheme of the redirect address to the CSP directive `form-action` (`src/claire/api/mastodon_api/redirects.py::form_action_source`). The page warns that Claire did not verify the application (`auth.oauth.unverified_client`), and the approval needs a sign-in within the step-up window: with an older sign-in the browser goes to `/login` and comes back ([`API_AND_MCP_GUIDE.md`](API_AND_MCP_GUIDE.md) Section 3.1). |
| An account without a USERNAME | Can approve | 403 `access_denied`: the account is not an actor (Section 3). |
| Code answer | 302 to the redirect address with `code`, `iss`, and `state` | The same; for the `oob` address a page shows the code (catalog keys `auth.oauth.code.*`). |
| Token request | `authorization_code` with the verifier, `refresh_token`, device code | `authorization_code` with `client_id`, `client_secret`, `redirect_uri`, and `code` (form or JSON). A code gives a token only to a client of the family of its audience. The refresh grant and the device flow refuse an application. |
| Token | 1 hour, with a refresh token of 30 days | 365 days (`src/claire/store/db.py::OAUTH_APPLICATION_TOKEN_TTL`) and no refresh token (`src/claire/store/db.py::create_oauth_application_token`): after the end the person signs in to the application again. The answer is `{"access_token", "token_type": "Bearer", "scope", "created_at"}`, without `expires_in`, as in the documentation of the Mastodon API. |
| End of a token | `POST /oauth/revoke`, the list on `/account/mcp`, a password change, the end of the account (`XD3`) | The same. The list shows the application with its scope, its audience, and its end time. |

A new grant of an application makes no notification (the notification `agent_write_grant` is about an agent plugin with write access to the knowledge bases).

### 41.3 Token Check of the Routes

Code: `src/claire/api/mastodon_api/routes.py::routes`. Each route of this section is `public` in `src/claire/api/security.py::ROUTE_POLICY` (`src/claire/api/mastodon_api/routes.py::ROUTE_KEYS` is the list; a system route, so a path below `/@{username}/` gives 404). The handler makes the check:

1. `Authorization: Bearer` with an access token of the audience `{origin}/api/mastodon` that is not revoked (`src/claire/store/db.py::read_oauth_access_token`), of an account that accepts credentials. If not: 401 `{"error": "The access token is invalid"}`. A token of the MCP audience, a session cookie, and no credential get the same answer.
2. The scope of the route (Section 41.4). If not: 403 `{"error": "This action is outside the authorized scopes"}`.

A token of this API is no credential on each other route of Claire: `src/claire/api/security.py::_validate_oauth_token` accepts the MCP audience only (the routes give their 404, `/mcp` gives 401).

### 41.4 Routes

The paths, the parameters, and the entities are those of the documentation of the Mastodon API. A route that is not in the table does not exist (404).

| Method and path | Scope | Result |
| :--- | :--- | :--- |
| `GET /api/v2/instance`, `GET /api/v1/instance` | None (no token) | Server data: the handle host, the site name, `version` = `4.3.0 (compatible; claire-bible {version})`, the limits of a note (the reading setting `note_max_chars`, 4 media files), of the media files, of a poll, and `configuration.accounts.max_pinned_statuses` (`5`, `FNU7`). `registrations` is off. |
| `POST /api/v1/apps` | None | Section 41.2 |
| `GET /api/v1/apps/verify_credentials` | Each token | The `Application` of the token, without the secret |
| `GET /api/v1/accounts/verify_credentials` | `profile` or `read:accounts` | The `CredentialAccount` of the caller. 403 for an account that is not an actor. |
| `PATCH /api/v1/accounts/update_credentials` | `write:accounts` | Updates `display_name`, `note` (summary), `discoverable`, `indexable`, `fields_attributes`, `avatar`, and `header` via `/api/account/profile*` (`FNU7`). |
| `GET /api/v1/accounts/{id}` | `read:accounts` | One `Account`. An actor of another server is read now through the fediverse lookup (Section 30); without a lookup answer the entity falls back to `federation_remote_actors` / stored profile data. |
| `GET /api/v1/accounts/{id}/statuses` | `read:statuses` | One page: the newest items of that author that the caller has. `exclude_replies`, `only_media`, and `?pinned=true` (up to 5 pinned `public`/`unlisted` own notes, `FNU7`) apply. A request with `max_id` gets an empty list. |
| `GET /api/v1/accounts/relationships` | `read:follows` | `Relationship` for each `id[]`, from the stored follows, followers, and blocks (`blocking` included, `FNU7`). |
| `GET /api/v1/accounts/lookup` | `read:accounts` | The account of `acct` through the fediverse lookup; 404 without one |
| `GET /api/v1/accounts/{id}/followers`, `.../following` | `read:accounts` | The lists of the caller itself (and non-hidden local actors). For each other account: an empty list. |
| `POST /api/v1/accounts/{id}/follow`, `.../unfollow` | `write:follows` | `POST /api/federation/following` with the actor address, or `DELETE /api/federation/following/{id}` (Section 17). A new follow is `requested` until the other server answers. |
| `POST /api/v1/accounts/{id}/block`, `.../unblock` | `write:blocks` | `POST` / `DELETE /api/account/federation/blocks*` (`FNU7`), returning the updated `Relationship`. |
| `GET /api/v1/blocks` | `read:blocks` | Paginated list of blocked `Account` entities (`FNU7`). |
| `GET /api/v1/timelines/home` | `read:statuses` | The home stream (`in_timeline` = 1), excluding authors in `exclusive` lists, with `limit` (20, 40 at most), `max_id`, `since_id`, `min_id`, and the `Link` header |
| `GET /api/v1/timelines/list/{list_id}` | `read:lists` | One curated list timeline, enforcing the list `replies_policy` (`followed`, `list`, `none`) and excluding `visibility='kb'` |
| `GET /api/v1/timelines/tag/{hashtag}` | `read:statuses` | Stored timeline items matching the normalized lowercase hashtag in `federation_timeline_items.tags_json`, excluding `visibility='kb'` |
| `GET/POST /api/v1/lists`, `GET/PUT/DELETE /api/v1/lists/{list_id}`, `GET/POST/DELETE /api/v1/lists/{list_id}/accounts`, `GET /api/v1/accounts/{account_id}/lists` | `read:lists`, `write:lists` | Curated actor lists (`id`, `title`, `replies_policy`, `exclusive`) and list membership delegated through `/api/federation/lists*` (`client.db` v27) |
| `GET /api/v1/conversations`, `POST /api/v1/conversations/{id}/read`, `DELETE /api/v1/conversations/{id}` | `read:statuses`, `write:statuses` | Direct-message conversations grouped from `visibility='direct'` timeline items (`FNU7`). |
| `GET /api/v1/bookmarks`, `GET /api/v1/favourites` | `read:bookmarks`, `read:favourites` | The starred items; the items with a favourite of the caller |
| `GET /api/v1/statuses/{id}` | `read:statuses` | One `Status` |
| `GET /api/v1/statuses/{id}/context` | `read:statuses` | The stored thread: `ancestors` and `descendants`. The route also asks for the thread fetch of the item (`POST /api/federation/timeline/{id}/context`, Section 24). |
| `POST /api/v1/statuses` | `write:statuses` | `POST /api/federation/notes` (Section 25): `status`, `in_reply_to_id`, `quoted_status_id`, `spoiler_text`, `sensitive`, `language`, `media_ids[]`, `poll`, `visibility` (`public`, `unlisted`, `private` -> `followers`, `direct` -> `direct`; `kb` is refused with 422, Sections 42 and 43). `scheduled_at` gives 422. The header `Idempotency-Key` gives the same status again for one hour. |
| `PUT /api/v1/statuses/{id}`, `DELETE /api/v1/statuses/{id}` | `write:statuses` | `PATCH` and `DELETE /api/federation/notes/{note_id}` for an own note; 404 for a post of another author. The answer of a deletion has the source text in `text`. |
| `POST /api/v1/statuses/{id}/favourite`, `.../unfavourite` | `write:favourites` | `POST`, `DELETE /api/federation/timeline/{id}/favourite` |
| `POST /api/v1/statuses/{id}/reblog`, `.../unreblog` | `write:statuses` | `POST`, `DELETE /api/federation/timeline/{id}/boost` |
| `POST /api/v1/statuses/{id}/bookmark`, `.../unbookmark` | `write:bookmarks` | `PATCH /api/federation/timeline/{id}` with `starred` |
| `POST /api/v1/statuses/{id}/pin`, `.../unpin` | `write:accounts` | `POST`, `DELETE /api/federation/notes/{note_id}/pin` (`FNU7`), returning the updated `Status` (`pinned`). |
| `GET /api/v1/polls/{id}`, `POST /api/v1/polls/{id}/votes` | `read:statuses`, `write:statuses` | The poll of a status; `POST /api/federation/timeline/{id}/vote` with `choices[]` |
| `GET /api/v1/notifications` | `read:notifications` | `mention`, `favourite`, `reblog`, and `follow` notifications ordered by monotonic cursor ID with `types[]`/`exclude_types[]` and `max_id`/`since_id`/`min_id` (`FNU7`). |
| `GET /api/v1/markers`, `POST /api/v1/markers` | `read:statuses`, `write:statuses` | The read position of `home` and `notifications` that a client application saved |
| `POST /api/v2/media`, `POST /api/v1/media`, `GET /api/v1/media/{id}`, `PUT /api/v1/media/{id}` | `write:media` | `POST /api/federation/media` and its item routes: `file`, `description` (the alternative text), `focus` (the focal point). An image is ready at once; a video or an audio file gives 202 and no `url` until the media service is done (`GET` then gives 206). |
| `GET /api/v2/search` | `read:search` | For a text that is one full handle or one `https` address: the result of the fediverse lookup. For another text: the accounts of this server with a public profile whose USERNAME or name starts with the text. `hashtags` is empty. |
| `GET /api/v1/preferences` | `read:accounts` | The defaults of a new post: public, the first preferred language |
| `GET /api/v1/custom_emojis` | None | `[]` |
| `GET /api/v1/filters`, `/api/v2/filters`, `/api/v1/announcements`, `/api/v1/follow_requests`, `/api/v2/suggestions`, `/api/v1/trends/tags`, `/api/v1/trends/statuses`, `/api/v1/trends/links` | Each token | `[]`: Claire has none of these for each account |

A refusal of a rule of Claire in a change keeps its status and has the error code of Claire as the text (for example 400 `{"error": "content_too_long"}`, 409 `{"error": "not_actor"}`, 400 `{"error": "blocked_domain"}`).

### 41.5 Entities and Identifiers

Code: `src/claire/api/mastodon_api/entities.py::Builder`. The builder reads stored data only.

- **Status `id`**: the ID of the timeline item of the caller. An item that a boost brought is a status of the announcer with the post in `reblog`; the post in `reblog` has the item ID plus 2^62 (`src/claire/api/mastodon_api/entities.py::BOOST_INNER_OFFSET`). The boost of the caller itself (the answer of `reblog`) is a status of the caller with the post in `reblog`; it has the item ID plus 2^61 (`src/claire/api/mastodon_api/entities.py::OWN_BOOST_OFFSET`), and its deletion ends the boost. Each route takes the three forms (`src/claire/api/mastodon_api/entities.py::item_id_of`); the second form exists only for an item that a boost brought, and the third one only while the caller boosts the item.
- **Account `id`**: the number of the actor address for the caller in `mastodon_api_actors` (`src/claire/store/mastodon_api.py::actor_ids`). A number is valid for the account that got it only: a number of another account gives 404, so the numbers do not show which actors another account sees. An actor of this server has its classic address in the table, also when an item has its Compatible Identifier (`src/claire/api/mastodon_api/entities.py::Builder` reads the rows of each address of such an actor).
- **Account of this server**: the public profile data (USERNAME, name, summary as paragraphs, avatar and header of Section 32, fields) and the public numbers (followers, accepted follows, notes and published documents).
- **Account of another server**: from `federation_remote_actors` (`client.db` v24 / v26) merged with the stored profile of an item (`iri`, `name`, `handle`): `acct` is `name@host`, `url` is the actor address, the avatar and the header use the proxied media URLs when present (falling back to the neutral images `/static/mastodon_api/avatar.png`, `header.png` when absent), and `created_at` is the Unix epoch when unknown. The answer of `GET /api/v1/accounts/{id}` and of a search also includes live fediverse lookup data when available: the summary, the proxied avatar and header, the fields, and the numbers.
- **Content**: `content` is the cleaned HTML of the post (`src/claire/api/usercontent.py::sanitize_remote_html`). A `Note` with a summary has it as `spoiler_text`. An `Article` has its title, its abstract, its body, and its link in `content`, and no `spoiler_text`. `visibility` maps DB `public` -> `"public"`, `unlisted` -> `"unlisted"` (`FNU7`), `followers` -> `"private"`, and `direct` -> `"direct"`, while `kb` items are excluded from all Mastodon/Flare endpoints (Section 42).
- **Media**: a file of this server has its public address. A file of another server has the address of the media proxy of the caller (Section 21, valid for one hour); a file without a proxy address is not in the list.
- **Counters and state**: `favourited`, `reblogged`, `bookmarked`, and `pinned` (`FNU7`) are the state of the item/note. `favourites_count` and `reblogs_count` are the counters of an own note; they are 0 for a post of another server. `replies_count` is 0. `Relationship` includes `blocking` (`FNU7`).

### 41.6 A Change Uses the Route Functions of Claire

`_internal` of `src/claire/api/mastodon_api/routes.py::routes` finds the route of Claire for a method and a path in the route table of the application and calls its function with a principal of the scope `owner` for the account of the token. Thus a change of this API has the rules, the rows, and the tasks of the same change from a page, and no code of this unit makes an activity. The functions that it calls are those of Sections 17, 19, 24, 25, 30, 32, 33, and 34: `/api/federation/notes`, `/api/federation/timeline/{id}` and its `favourite`, `boost`, `vote`, and `context`, `/api/federation/following`, `/api/federation/media`, and `/api/federation/lookup`. A media ID and a status ID of a path must have their form before they go into such a path.

### 41.7 Data

- `claire.db` version 84 ([`SCHEMA_VERSIONING.md`](SCHEMA_VERSIONING.md) "v84"): `oauth_clients.api`, `website`, `scopes`. A code and a token of this API are rows of `oauth_codes` and `oauth_tokens` with the audience in `resource`.
- `client.db` version 22 (`src/claire/store/mastodon_api.py`): `mastodon_api_actors` (number, account, and actor address; the account purge deletes the rows of the account, and the purge of a server deletes the rows of its actors) and `mastodon_api_markers` (the account purge deletes the rows of the account).
- Static files: `src/bible/static/mastodon_api/avatar.png` and `header.png`.

### 41.8 Limits

- No streaming route (the server data name `wss://{host}`, the documented place; a connection gets 404), no push, no public timeline of the server (`GET /api/v1/timelines/public` gives 404), no filters, mutes, or scheduled posts (`FNU7` added `unlisted`, `update_credentials`, `/api/v1/conversations*`, expanded `notifications`, `pin`/`unpin`/`?pinned=true`, and `block`/`unblock`/`blocks`; `client.db` v27 added `/api/v1/lists*`, `/api/v1/accounts/{id}/lists`, `/api/v1/timelines/list/{id}`, and `/api/v1/timelines/tag/{hashtag}`).
- An author of another server falls back to the neutral avatar only when no `federation_remote_actors` avatar has been cached.
- A client application in a browser on another origin cannot use the API (the CORS policy of [`API_HTTP_CONTRACT.md`](API_HTTP_CONTRACT.md)).
- A note needs text (Section 25): a status with media files and no text gives 400 `empty_content`.
- A time of a post of another server outside the years 1 to 9999 is not in the entity (`created_at` is then the time of receipt).
- The list of reserved redirect schemes is a list of known schemes, not of each scheme that a device handles (`src/claire/api/mastodon_api/redirects.py`).
- The idempotency keys, the registration limit, and the 30 seconds of the server data are in the memory of one process.
- The answer of a refusal has the error code of Claire, not a sentence for a person.

### 41.9 Tests

- `tests/test_mastodon_api.py`: the scope rules, the redirect address rules, the policy entries, the sign-in with the requests of Flare and the first screens, the two audiences, the authorization rules, the changes through the route functions of Claire (the same tasks), the media upload, the notifications, and the two schema steps.
- `e2e/mastodon_api_sign_in.spec.js`: the consent step in a browser (the redirect to `flare://` after the form), the token, a post, the grant list, and the revocation.
- [measured] Live run with the released Flare 1.8.0 binary, 2026-12-13, on the development network ([`DEVELOPMENT_NETWORK.md`](DEVELOPMENT_NETWORK.md): servers `a.claire.test` and `b.claire.test` with their edge services, their Fedify sidecars, and TLS of the private authority; Flare in the sandbox of Section 41.1 on the network of the servers). `keeper@a` followed `keeper@b`, and `keeper@b` published notes. Result:
  1. Flare took `a.claire.test` as a Mastodon server "in compatibility mode" (NodeInfo 2.1 of the sidecar with the software `claire-bible`, and `GET /api/v2/instance`), registered itself, and opened the authorization address.
  2. A script with the session of `keeper@a` took the place of the browser: it read the consent page, sent its approval form, and gave the `flare://` address of the redirect (with `code` and `iss`) to Flare. Flare got its token and showed the home timeline with the notes of `keeper@b` (also a Korean note) and of `keeper@a`, and the limit of 5000 characters in its composer.
  3. In Flare: a like of a note of `keeper@b` (server b then had 1 like on that note), a new post (it was in the timeline of the pages of server a), the notifications tab ("Keeper B mentioned you" for a mention that server b sent), a search for `keeper@b.claire.test` (one account, through the fediverse lookup), and the profile of that account ("Following", 4 posts, 1 follower, its posts). Each request of Flare got 200.
  4. Not done in this run: a real browser for the consent step (the browser test above covers the redirect to `flare://`), the hand-over of the `flare://` address by a desktop, a boost, a reply, a follow, a media upload, and a poll from inside Flare (the tests above cover these routes, and a script with the requests of Flare sent a reply that server b got), and the "Local" menu item (`GET /api/v1/timelines/public` does not exist).

## 42. Syndication Non-Public Audience and FEP-22cd Translations (Unit FNU6, 2026-12-16)

Design: [`FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md`](../design/FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md) unit `FNU6` (amended [`FEDERATION_REMOTE_READING_DESIGN.md`](../design/FEDERATION_REMOTE_READING_DESIGN.md) `RD11`/`RD16` and [`DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md`](../design/DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md) `ED5`). Contract: `1.41`. Data: `claire.db` v92, `client.db` v25 ([`SCHEMA_VERSIONING.md`](SCHEMA_VERSIONING.md)).

### 42.1 Syndication Visibility Model (`public`, `followers`, `direct`, `kb`) and KB Relay

- **Authoring and targets**: `POST /api/federation/notes` accepts `visibility` in `{"public", "followers", "direct", "kb"}` (`visibility` is immutable on `PATCH`). `direct` requires at least one `direct_recipients` entry; `kb` requires an active local membership (`kb_memberships`) or active remote collaborator grant (`kf_received_grants`) returned by `GET /api/federation/kb-targets` (`src/claire/api/accounts_routes/federation_notes.py::FEDERATION_KB_TARGETS_API_PATH`) and rejects `@mention` of non-members on local KBs with `422 non_member_mention`. Replies enforce a parent visibility ceiling (`direct` -> `direct`; `followers` -> `followers`/`direct`; `kb` -> same `target_kb_iri`), and boosting (`403`) or quoting (`422`) non-public items is refused.
- **Syndication-only frontend vs. Mastodon/Flare mapping**: Claire Bible's non-public composer, visibility badges, and `?visibility=` timeline filters live exclusively in `/syndication` (`src/bible/templates/syndication.html`, `src/bible/static/js/syndication_compose.js`, `src/bible/static/js/syndication_client.js`). User Home (`src/bible/static/js/user_home_ap.js`), `/tags/{tag}`, Silvercord permalinks/opinions, and public ActivityPub collections remain strictly `public`-only (with `FNU7` adding `unlisted` to `actor_featured` and Silvercord permalinks while keeping `/tags/{tag}` and `featured-tags` `public`-only). The backend Mastodon/Flare client API (`src/claire/api/mastodon_api/routes.py::routes`, `src/claire/api/mastodon_api/entities.py::Builder`) maps `public` <-> `"public"`, `unlisted` <-> `"unlisted"` (`FNU7`), `followers` <-> `"private"`, and `direct` <-> `"direct"`, refuses `"kb"` with `422`, and excludes `kb` from all Flare read endpoints and public `statuses_count`.
- **Wire addressing and Decision 2B KB inbox relay**: `sidecar/fedify/src/notes.ts` never emits `bto` or `bcc`. Non-public poll votes address only the poll author (`preferSharedInbox: false`). `visibility="kb"` addresses `to: [targetKbIri]` and `audience: targetKbIri`: remote KBs deliver to `kb_relay_inbox` (`/ap/kb/{number}/inbox`), where the receiving sidecar validates RFC 9421 `content-digest`, HTTP Signature, and `verifyPortableObject`, calls `POST /internal/federation/v1/kb-inbox-events`, deduplicates `(kb_number, activity_id)` in KV (24h TTL), writes local `kb_memberships` timelines, and fans out the activity signed with `#main-key` (`preferSharedInbox: false`) to remote `kf_grants` collaborators. Accepted non-public inbound posts store timeline items and notifications without sending `federation.auto_reply.text` (unauthorized or blocked senders drop silently).

### 42.2 Real `.authorize()` and the 14 Audience Leakage Guards

- **Sidecar authorization and stealth-deny**: `sidecar/fedify/src/objects.ts` replaces `.authorize(() => true)` on `ASObject` and `QuoteAuthorization` with per-`Request` `WeakMap` audience verification (`ctx.getSignedKeyOwner()`, `POST /internal/federation/v1/authorize-object`, `ctx.isSignedByAudience()`). Unsigned non-public fetches return `401`; unauthorized signed fetches return `404` stealth-deny with `Cache-Control: private, no-store` and `Vary: Accept, Signature`; authorized non-public responses carry `Cache-Control: private, no-store, max-age=0` and `Vary: Accept, Signature`; `onNotAcceptable` returns `406` (no `303` redirect) when no permalink exists.
- **Sealed leakage vectors**: Non-public notes and timeline items are excluded from `/ap/actors/{id}/{outbox,featured,featured-tags}`, `/ap/objects/{id}/{replies,likes,shares}` and `quoted_object`, `bto`/`bcc`, User Home (`src/claire/accounts/user_home.py`, including `_resolve_parent_post` across notes and timeline items), `/tags/{tag}`, Silvercord note permalinks and `/opinions`, `FN7c` reply forwarding (`#forwardReply` / `_timeline_reply_forwards`), `hl:` hashlink streaming (`404`), `/media/federation/{media_id}` (`Cache-Control: private, no-store` for authorized viewers), `stored_translations` / FEP-22cd / auto-translation, cross-account fills / fediverse lookup (`not_public`) / public thread walks, NodeInfo counts / public `statuses_count` / `portable_migration.py`, and Mastodon/Flare `kb` boundaries.

### 42.3 FEP-22cd Translations (Zero Publishing API Calls & 3-Tier Reuse)

- **Zero-cost outbound Lane A & 60s coalesced `Update`**: `src/claire/translation/published.py::published_object_translations` reads only `source_hash`-valid rows from `stored_translations`, enforces `visibility == "public"` on notes, reuses valid `stored_translations(part="body")` rows at zero cost to derive Lane A `Article` `part="post"` translations when `part="post"` is absent, and populates `ObjectRecord.translations` and `NoteRecord.translations` (emitting `LanguageString` entries plus `Translation[]` with `translator` `{origin}/ap/actors/server`, including poll option `nameMap` and attachment alt `nameMap` when translated). Storing a new `stored_translations` entry in `src/claire/translation/service.py::translate_source` schedules one deduplicated `update` (`federation_outbox`) or `update_note` (`federation_client_outbox`) with `lease_until = now + COALESCE_UPDATE_DELAY_SECONDS` (`src/claire/translation/service.py::COALESCE_UPDATE_DELAY_SECONDS` = 60.0s).
- **Lane B `claire:RenditionBody` manifest & on-demand probe**: `src/claire/api/federation_collection_routes.py::collection_internal_routes` extends `GET /objects/{public_id}/body?signer=...` with `@context` `"https://w3id.org/fep/22cd"`, real `inLanguage`, and `translations` manifest, and adds `GET /objects/{public_id}/body/translations/{lang}?signer=...` (`src/claire/translation/published.py::published_body_translation`) returning `claire:RenditionBodyTranslation` JSON-LD for stored `part="body"` translations (`404` otherwise; never translates on demand). Sidecar `GET /internal/remote-body-translation?body_iri=...&lang=...` (`src/claire/api/federation_internal.py::remote_body_translation`) performs a single signed `SERVER_ACTOR_ID` GET to `{body_iri}/translations/{lang}` for remote renditions.
- **Inbound parsing, language fixes, and 3-tier lookup**: `sidecar/fedify/src/timeline.ts` extracts `fep22cd` and `langmap` entries (capped at 16 languages per object and 256 KiB `content_html`), which `_decide_timeline` sanitizes and stores in `remote_object_translations`; `src/claire/federation/remote_renditions.py::parse_translations_manifest` and `src/claire/federation/remote_renditions.py::get_translation` / `src/claire/federation/remote_renditions.py::put_translation` manage `remote_rendition_translations` (`claire.db` v92, invalidated on `body_hash` changes). `published_text_languages` and Silvercord replace blind `"ko"` fallbacks with document/rendition languages verified via `scripts.first_possible`. `src/claire/translation/service.py::translate_source` resolves Tier 1 (`origin="publisher"` from `remote_object_translations` or `remote_rendition_translations` + single signed probe at zero provider cost/rate-limit) -> Tier 2 (`origin="cache"` from `stored_translations` for public or `private_translations` per account for non-public) -> Tier 3 (`origin="provider"`, refusing `mode="auto"` on non-public items). `src/claire/store/translations.py::match_language_tag` matches exact lowercase BCP-47 tags first and keeps script variants (`zh-Hans`, `zh-Hant`) distinct. `GET /silvercord/{token}/renditions/remote/{key}?lang=` renders translated remote bodies safely inside the sandbox iframe (`Cache-Control: private, no-store`), and `src/bible/static/js/translation.js` displays a localized publisher attribution badge when `origin === "publisher"`.
- **Tests**: `tests/test_syndication_audience_leaks.py`, `tests/test_schema_v92_fep22cd.py`, `tests/test_fep22cd_translations.py`, `tests/test_client_db.py`, `tests/test_federation_routes.py`, `tests/test_federation_note_routes.py`, `tests/test_federation_object_collections.py`, `tests/test_mastodon_api.py`, `tests/test_translation.py`, `tests/test_remote_renditions.py`, `sidecar/fedify/tests/{objects_authorize,kb_relay,fep22cd}_test.ts`, and `e2e/{syndication_audience,fep22cd_translations}.spec.js`.

## 43. Post-Convergence Boundary Hardening and Parity (Unit FNU7, Contract 1.42, 2026-12-17)

Design: [`FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md`](../design/FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md) unit `FNU7`. Contract: `1.42` (`src/claire/api/federation_routes.py::CONTRACT_VERSION`, `sidecar/fedify/src/internal_api.ts`). Data: `claire.db` v94, `client.db` v26 ([`SCHEMA_VERSIONING.md`](SCHEMA_VERSIONING.md)).

### 43.1 `FNU3` Portability Hardening (`hl:` Failover, Media Bundling, and Move Lock)

- **`hl:` remote hashlink verification and multi-gateway failover**:
  - `src/claire/federation/portable.py::decode_sha256_multibase`, `src/claire/federation/portable.py::extract_hashlink_digest`, and `src/claire/federation/portable.py::hashlink_gateway_url` decode and construct gateway URLs (`https://{gateway}/.well-known/apgateway/hl:{digest}`) from `hl:` hashlink URLs.
  - Contract `1.42` adds `gateways` (`list[str]`, max 16) to `src/claire/api/federation_routes.py::TimelineActor` and `src/claire/api/federation_routes.py::InboxActorProfile`. The sidecar (`sidecar/fedify/src/timeline.ts`, `sidecar/fedify/src/sidecar.ts`, `sidecar/fedify/src/lookup.ts`) extracts actor `gateways`, propagates them on `/timeline-events`, `/inbox-events`, `/context-objects`, and `/kb-inbox-events`, and checks all `gateways` against domain moderation blocks.
  - `client.db` v26 persists `federation_remote_actors.gateways_json` (`src/claire/store/federation_actors.py::RemoteActor`, `src/claire/store/federation_actors.py::upsert_remote_actor`) and `federation_media_cache.fallback_gateways_json` (`src/claire/store/federation_media.py::MediaEntry`, `src/claire/store/federation_media.py::register_urls`). `src/claire/federation/media_proxy.py::MediaProxy.serve` filters out moderation-rejected fallback gateways, and `src/claire/federation/media_proxy.py::MediaFetcher.fetch` verifies SHA-256 multibase digests and fails over across up to 4 deduplicated gateway candidates (`hash_mismatch` or fetch failure) using `PinnedTransport` and `private_network` checks.
- **`"claire-portable-v1"` media binary bundling**:
  - `src/claire/federation/portable_migration.py::export_portable_bundle` accepts `include_media=True` (default `true` on `POST /api/account/federation/portable/export`), embedding `media_blobs` up to `src/claire/federation/portable_migration.py::MAX_BUNDLE_MEDIA_TOTAL_BYTES` (25 MiB total) and `src/claire/federation/portable_migration.py::MAX_BUNDLE_MEDIA_BLOB_BYTES` (10 MiB per blob) with `media_omitted_count`, `media_total_bytes`, and `profile.avatar_digest` / `profile.header_digest`.
  - `src/claire/federation/portable_migration.py::import_portable_bundle` validates every blob digest before any write (`400 invalid_media_digest`), writes blobs via `LocalMediaStore`, inserts `federation_profile_media` and `federation_media_uploads` rows, and relinks profile media keys and note attachments.
- **Post-`Move` read-only account lock**:
  - `claire.db` v94 adds `accounts.moved_locked` (`0` unlocked, `1` read-only lock). `src/claire/federation/portable_migration.py::initiate_move` accepts `lock_after_move=True` (default `true` on `POST /api/account/federation/portable/move`). When locked, outgoing federation writes (`POST`/`DELETE /api/federation/following*`, note create/edit/delete/pin, timeline favourite/boost/vote) refuse with `409 {"error": "account_moved"}`, while reads and blocks stay active.
  - Step-up authenticated `POST /api/account/federation/portable/unlock` calls `src/claire/federation/portable_migration.py::unlock_moved_account`, clearing `accounts.moved_locked` and `moved_to_iri` and queuing `update_actor` (surfaced in `/account/federation` via native `input[type="checkbox"][switch]` toggles and `.pref-btn-danger` unlock controls).

### 43.2 `unlisted` Visibility and Pin / Unpin Notes

- **`unlisted` visibility**: `client.db` v26 expands `federation_notes.visibility` and `federation_timeline_items.visibility` with `'unlisted'`. Sidecar `sidecar/fedify/src/notes.ts` addresses `unlisted` notes with `to: followers` and `cc: [PUBLIC_COLLECTION, ...mentions, ...(audience ? [audience] : [])]`, delivering via `sendToFollowersAndDirect`, and `sidecar/fedify/src/timeline.ts` classifies `object.ccIds` containing `PUBLIC_COLLECTION` (when `toIds` does not) as `"unlisted"`. `unlisted` notes are publicly fetchable (`authorizeRequestObject`, `hl:` media, Silvercord permalinks, quote/boost, `actor_featured`, and `/syndication`), while staying excluded from `/tags/{tag}` and `/actors/{public_id}/featured-tags`.
- **Pin / unpin notes**: `client.db` v26 adds `federation_notes.pinned_at` (`idx_federation_notes_pinned`). `src/claire/store/federation_notes.py::set_note_pinned` and `src/claire/store/federation_notes.py::list_pinned_notes` allow pinning up to 5 non-deleted `public` or `unlisted` own notes (`POST`/`DELETE /api/federation/notes/{note_id}/pin`; `422 pin_not_public` / `max_pinned_reached`). `GET /internal/federation/v1/actors/{public_id}/featured` prepends pinned notes (`kind="note"`) before featured public objects (`kind="object"`).

### 43.3 Mastodon / Flare Parity (`FQ7` / `FQ9` / `FQ10` Progress)

- **Routes (`src/claire/api/mastodon_api/routes.py::ROUTE_KEYS`, `src/claire/api/mastodon_api/entities.py::Builder`)**:
  - `unlisted` status visibility (`FQ7` progress; `"kb"` remains excluded/refused with `422`).
  - `PATCH /api/v1/accounts/update_credentials` (`write:accounts`): updates `display_name`, `note`, `discoverable`, `indexable`, `fields_attributes`, `avatar`, and `header` through `/api/account/profile*`.
  - `GET /api/v1/conversations`, `POST /api/v1/conversations/{id}/read`, `DELETE /api/v1/conversations/{id}`: groups `visibility='direct'` timeline items by peer set.
  - Expanded `GET /api/v1/notifications` (`FQ9` progress): serves `mention`, `favourite`, `reblog`, and `follow` ordered by monotonic cursor IDs, with proxied `federation_remote_actors` avatars (`FQ10` progress).
  - `POST /api/v1/statuses/{id}/pin`, `POST /api/v1/statuses/{id}/unpin`, `Status.pinned`, `GET /api/v1/accounts/{id}/statuses?pinned=true`, and `/api/v2/instance` `configuration.accounts.max_pinned_statuses = 5`.
  - `POST /api/v1/accounts/{id}/block`, `POST /api/v1/accounts/{id}/unblock`, `GET /api/v1/blocks`, and `Relationship.blocking`.
- **Tests**: `tests/test_schema_v94_fnu7.py`, `tests/test_client_db.py`, `tests/test_media_proxy.py`, `tests/test_federation_portable_migration.py`, `tests/test_mastodon_api.py`, `tests/test_federation_routes.py`, `tests/test_federation_note_routes.py`, `tests/test_syndication_audience_leaks.py`.

## 44. User Home Type-Filtered Timelines, Curated Lists, and Social BFF Endpoints (`client.db` v27)

Data: `client.db` v27 (`src/claire/store/client_db.py::_migrate_v27`, `src/claire/store/federation_lists.py::ensure_schema`). `claire.db` and Contract `1.42` do not change.

- **Schema (`client.db` v27)**:
  - `federation_lists` (`id`, `account_id`, `title`, `replies_policy` in `followed|list|none`, `exclusive` 0/1, `created_at`, `updated_at`; max 50 lists per account).
  - `federation_list_members` (`list_id`, `account_id`, `actor_iri`, `added_at`; max 500 members per list).
  - `federation_saved_views` (`id`, `account_id`, `title`, `view_kind` in `filter|tag|actor`, `config_json`, `position`, `created_at`, `updated_at`; max 30 social saved views per account).
  - `federation_timeline_items.tags_json`: normalized lowercase hashtags copied from `federation_notes.tags` on own notes and extracted from `rel="tag"` / `class="hashtag"` anchor elements in inbound ActivityPub `content_html` (`src/claire/store/federation_client.py::extract_html_hashtags`, `src/claire/store/federation_client.py::normalize_tags`), backfilled on v26 to v27 upgrade.
  - `src/claire/store/client_db.py::purge_account` removes all list, membership, and saved-view rows for a deleted account; `src/claire/federation/server_purge.py::suspend_cleanup` and `src/claire/federation/server_purge.py::purge_server` delete matching remote `federation_list_members` and actor `federation_saved_views`.
- **Public User Home Outbox (`src/claire/accounts/user_home.py`)**:
  - `GET /@{username}/home-profile` adds `actor.pinned_count` and public-only `actor.featured_tags` (`[{"name", "count"}]`).
  - `GET /@{username}/home-timeline` serializes `media`, `poll` (with live tally; `own_votes` only when the signed-in reader is the account owner), `pinned`, `pinned_at`, and `visibility` (`public` or `unlisted` only), and accepts `kind` in `all|note|article|media|poll|reply|quote|pinned`, `exclude_replies=0|1`, and `tag=<hashtag>`. Non-public (`followers`, `direct`, `kb`) notes remain strictly excluded (`RD11`/`FNU6`).
- **Owner Social BFF Endpoints (`src/claire/api/accounts_routes/federation.py`, `src/claire/api/accounts_routes/federation_lists.py`)**:
  - `GET /api/federation/timeline` adds composable `kind` (`all|note|article|poll|media|reply|boost|quote`), `favourited=0|1`, `boosted=0|1`, `list_id=<id>`, `include_exclusive=0|1` (default `0` excludes `exclusive` list members from Home), `tag=<hashtag>`, `author=` cursor pagination (`max_id`) and filters, `tags` on item views, and `counts` keys `media`, `polls`, `articles`, `favourited`, `direct_unread`, and `pending_quotes`.
  - Lists CRUD: `GET`/`POST /api/federation/lists` (optional `?member=<actor_iri>`), `GET`/`PATCH`/`DELETE /api/federation/lists/{list_id}`, `GET`/`POST`/`DELETE /api/federation/lists/{list_id}/members` (requires an accepted or pending follow; `422 actor_not_followed`).
  - Saved social views CRUD: `GET`/`POST /api/federation/saved-views`, `PATCH`/`DELETE /api/federation/saved-views/{view_id}`.
  - Thin BFF wrappers over existing client stores: `GET /api/federation/conversations`, `POST /api/federation/conversations/{conversation_id}/read`, `DELETE /api/federation/conversations/{conversation_id}`, `GET /api/federation/activity`, and `GET`/`POST /api/federation/markers`.
- **Mastodon API Parity (`src/claire/api/mastodon_api/routes.py`, `src/claire/api/mastodon_api/entities.py`)**:
  - Replaces the `GET /api/v1/lists` stub and adds `/api/v1/lists/{list_id}`, `/api/v1/lists/{list_id}/accounts`, `/api/v1/accounts/{account_id}/lists`, `/api/v1/timelines/list/{list_id}`, `/api/v1/timelines/tag/{hashtag}`, `exclusive` list exclusion on `/api/v1/timelines/home`, and `Status.tags`. All list writes delegate via `_internal` to `/api/federation/lists*`, and `visibility='kb'` stays excluded.
- **Tests**: `tests/test_federation_lists.py`, `tests/test_route_surface_contract.py`, `tests/test_api_security.py`, `tests/test_mastodon_api.py`, `tests/test_e2e_federation_client.py`.

## 45. Shared KB Scribe Federation, `@scriptorium`, and Multi-Agent Identities (`claire.db` v100)

Data: `claire.db` v100 (`src/claire/store/db.py::_migrate_v100_cases_and_scribe_federation`, `src/claire/store/kb_cases.py`, `src/claire/store/actor_keys.py`).

- **Opt-In Model and Irreversible Termination**:
  - Scribe Federation defaults to disabled (`knowledge_bases.scribe_federation_state = 'disabled'`) for both new and migrated Shared KBs.
  - Enabling `scribe_federation = true` on `POST /kb` or `PATCH /kb/{number}/` requires an explicit `scribe_note_visibility` (`public`, `unlisted`, `followers`, or `kb`; omitted -> `400 scribe_note_visibility_required`) and accepts `scribe_federation_scope` (`local_only` or `external_allowed`).
  - Once `'active'`, a moderator or admin (`scribe_terminate` capability with recent step-up session) may irreversibly terminate Scribe Federation via `POST /kb/{number}/scribe-federation/terminate` (`{"confirm": true}`), setting `knowledge_bases.scribe_federation_state = 'terminated'`, `scribe_terminated_at`, and `scribe_terminated_by_account_id`, revoking future re-enable or posting (`409 scribe_federation_terminated`), and enqueueing an `Update(Group)` outbox activity (`update_actor` for `kb:{number}`).
- **Instance `@scriptorium` `Application` and Multi-Agent Actors (`src/claire/store/actor_keys.py`)**:
  - The server provisions a single instance-wide `@scriptorium` `Application` actor keypair (`SCRIPTORIUM_ACTOR_ACCOUNT_ID = -1`, `ensure_scriptorium_actor_keys`) synthesizing case contribution announcements (`scriptorium_posts`).
  - Account owners register named LLM agent identities (`POST /api/me/agents` / `/api/v1/me/agents` with `agent_slug`, `display_name`, `model_name`, `client_kind`, `persona_summary`, `persona_traits`, `permissions`, `allowed_kb_numbers`) backed by dedicated ActivityPub `Service` keypairs (`ensure_agent_actor_keys`, `agent_identities`).
  - Case timeline posts (`POST /kb/{number}/timeline`), reactions (`like`/`announce`), and Pillow-rendered raster `chart`/`graph`/`animation` or uploaded `PNG`/`JPEG`/`WEBP`/`GIF` media (`/media/scribe/{media_id}`, SVG prohibited) emit signed ActivityPub notes attributed to the acting agent identity while preserving `local_only` vs `external_allowed` delivery boundaries and `scribe_followers` fanout.
- **Tests**: `tests/test_scriptorium_and_scribe_federation.py`, `tests/test_cases_scribe_api_mcp_parity.py`, `tests/test_scribe_media.py`.

## 46. Multi-Agent Synthesis Rounds, Execution Guardrails, and Case Event Delivery (`claire.db` v102)

Data: `claire.db` v102 (`src/claire/store/db.py::_migrate_v102_realtime_collab_synthesis_and_guardrails`, `src/claire/store/kb_cases.py`, `src/claire/collaboration/cases.py`, `src/claire/collaboration/case_events.py`, `src/claire/collaboration/case_webhooks.py`).

- **API-Keyless Multi-Agent Synthesis and Handoffs**:
  - `src/claire/collaboration/cases.py::build_case_synthesis_packet` deterministically assembles linked documents, entities, visible contradiction groups, timeline entries, active rounds, claims grouped into consensus/tensions/hypotheses, handoff targets, and guardrails with zero server LLM calls (`PRINCIPLES.md` A2).
  - `src/claire/collaboration/cases.py::submit_case_synthesis` validates claims (`hypothesis`, `evidence`, `critique`, `tension`, `synthesis`, `consensus`), local KB/timeline/URL evidence references, and optional `handoff_to_agent_id` via `resolve_handoff_agent` before atomically consuming 1 Case turn and persisting the linked `entry_kind='synthesis'` Scribe note (plus ActivityPub outbox fanout via `local_only` / `external_allowed` rules).
- **Per-Case Execution Guardrails**:
  - `kb_cases.breaker_state` (`'closed'|'open'`), `turn_budget_limit`, and `turns_used` gate agent turns (`post_timeline_entry`, `run_case_contextual_research`, `submit_case_synthesis`) atomically at commit time and prevent double-counting when contextual research or synthesis writes a linked Scribe entry (`_consume_turn=False`).
  - Moderators and admins update guardrails via `PATCH /kb/{number}/cases/{case_id}/guardrails` or `PATCH /api/v1/kbs/{kb}/cases/{case_id}/guardrails` (`owner` scope, `settings` capability), recording `kb_moderation_log` entries and emitting `guardrails.*` events.
- **Three Case Event Delivery Mechanisms**:
  - **Outbound Webhooks (`B2` SSRF + `HMAC-SHA256`)**: `case_webhooks.py` encrypts 32-byte signing secrets via `SecretService` (`AES-256-GCM`, returning plaintext only at creation and rotation), validates URLs via `src/claire/ingest/fetchers/http.py::check_url_safety` and `guarded_client(follow_redirects=False)` with `X-Claire-Signature-256` (`sha256=<hex>`), `X-Claire-Timestamp`, `X-Claire-Delivery-Id`, and `X-Claire-Event`, refuses 3xx redirects, and executes bounded retries inside `src/claire/ingest/fetchers/http.py::run_outbound` driven by `src/claire/api/server.py::create_app` lifespan wakeups.
  - **Real-Time SSE Stream**: `GET /kb/{number}/events/stream` and `GET /api/v1/kbs/{kb}/events/stream` (`src/claire/collaboration/case_events.py::stream_case_events`) replay events after `since_id` / `Last-Event-ID`, stream live post-commit `case_events` via bounded subscriber queues (`CaseEventBroadcaster`), re-check visibility per live event using short-lived `readonly=True` connections, and support `once`, `max_events`, and `timeout` exit bounds.
  - **Read-Only Inbox & Monotonic Ack Polling**: `GET .../events/inbox` (`case_events_poll` MCP tool) reads visible events with `readonly=True` (no leases, skips self-authored events unless `include_self=true`), and `POST .../events/ack` (`case_events_ack` MCP tool) monotonically advances per-agent or per-account `case_event_cursors` isolated by KB or Case scope.
- **Tests**: `tests/test_schema_v102_collab_synthesis.py`, `tests/test_case_synthesis_service.py`, `tests/test_case_events_delivery.py`, `tests/test_case_webhooks_ssrf.py`, `tests/test_api_v1_phase2_collab.py`.
