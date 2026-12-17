# Fedify-Native ActivityPub Convergence Design (`FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN`)

- **Document Identifier**: `DESIGN-FEDIFY-NATIVE-AP-20261208`
- **Status**: Approved design (owner decisions `FN1`–`FN10` locked 2026-12-08; **Phase 0 (`FNU0`) implemented 2026-12-09; Phase 1 (`FNU1`) implemented 2026-12-09; Phase 1 addition `FNU1a` (fediverse lookup, owner request 2026-12-09) implemented 2026-12-09**; **Phase 2 (`FNU2a`–`FNU2e`) implemented 2026-12-09**; **Phase 3 (`FNU3a`–`FNU3c`, FEP-ef61/FEP-fe34 portable identity, hashlink `hl:`, and `Move`) implemented 2026-12-09/2026-12-10**; **addition `FNU4` (language data and reader translation, owner request 2026-12-13) implemented 2026-12-13 with owner instruction `TO1` (stored translations) and agent decisions `TQ1`–`TQ12` that wait for the owner**; **addition `FNU5` (sign-in of client applications through a Mastodon-compatible client API, owner request 2026-12-13 for the Flare application) implemented 2026-12-13 with agent decisions `FQ1`–`FQ16` (with `FQ7`, `FQ9`, `FQ10` advanced in `FNU6`/`FNU7`) that wait for the owner**; **addition `FNU6` (Syndication non-public audience and FEP-22cd translations, Contract `1.41`, `claire.db` v92, `client.db` v25, owner decisions locked 2026-12-16) implemented 2026-12-16**; **addition `FNU7` (Post-Convergence Boundary Hardening & Parity: `FNU3` portability hardening, `unlisted` visibility, pin/unpin notes, and Mastodon/Flare parity; Contract `1.42`, `claire.db` v94, `client.db` v26) implemented 2026-12-17**; remaining `FN8` items (`setOutboxListeners`, `setInboxDispatcher`, `setMediaUploader`, `setActorDispatcher.authorize`, `setLikedDispatcher`, `ctx.routeActivity`, `defineTask`, `EmojiReact`, `FeaturedCollection`) remain officially deferred). Current implemented state remains in [`../implementation/FEDERATION.md`](../implementation/FEDERATION.md) and [`../implementation/KNOWLEDGE_FEDERATION.md`](../implementation/KNOWLEDGE_FEDERATION.md).
- **Date**: 2026-12-08 · Base Commit `345f28bd`
- **Related Documents**: [`../PRINCIPLES.md`](../PRINCIPLES.md), [`ACCOUNT_IDP_AND_FEDIFY_SIDECAR_INTEGRATION_DESIGN.md`](ACCOUNT_IDP_AND_FEDIFY_SIDECAR_INTEGRATION_DESIGN.md), [`FEDERATION_GO_LIVE_DESIGN.md`](FEDERATION_GO_LIVE_DESIGN.md), [`FEDERATION_REMOTE_READING_DESIGN.md`](FEDERATION_REMOTE_READING_DESIGN.md), [`DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md`](DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md), [`FEDERATED_SERVER_MANAGEMENT_DESIGN.md`](FEDERATED_SERVER_MANAGEMENT_DESIGN.md), [`KNOWLEDGE_FEDERATION_DESIGN.md`](KNOWLEDGE_FEDERATION_DESIGN.md), [`USER_HOME_ACTIVITYPUB_DESIGN.md`](USER_HOME_ACTIVITYPUB_DESIGN.md), [`USER_HOME_THREADS_DESIGN.md`](USER_HOME_THREADS_DESIGN.md), [`PUBLIC_DOMAIN_BLOCK_LIST_DESIGN.md`](PUBLIC_DOMAIN_BLOCK_LIST_DESIGN.md), [`DATA_STORE_LAYOUT_DESIGN.md`](DATA_STORE_LAYOUT_DESIGN.md), [`CONSOLE_LAYOUT_DESIGN.md`](CONSOLE_LAYOUT_DESIGN.md), [`../implementation/FEDERATION.md`](../implementation/FEDERATION.md), [`../implementation/KNOWLEDGE_FEDERATION.md`](../implementation/KNOWLEDGE_FEDERATION.md)

---

## 1. Purpose and Strategic Shift (`FN1`)

Claire Bible previously tracked individual Fediverse Enhancement Proposals (FEPs) and designed custom ActivityPub behavior around Fedify. That approach created redundant protocol wrappers, duplicate telemetry, and high design overhead.

This document establishes a **Fedify-first** direction:
- Do not track standalone FEPs or invent custom ActivityPub behavior outside Fedify.
- Use **Fedify 2.4.6** (`@fedify/fedify@2.4.6`, `@fedify/backfill@2.4.6`, `@fedify/sqlite@2.4.6`, `@fedify/vocab@2.4.6`, `@fedify/vocab-runtime@2.4.6`, `@fedify/webfinger@2.4.6`, `@fedify/uri-template@2.4.6`) as the single ActivityPub specification and implementation target.
- Use every standard ActivityPub feature that Fedify 2.4.6 provides natively, and isolate Claire-specific Knowledge Federation extensions behind a strict boundary.

---

## 2. Locked Owner Decisions (`FN1`–`FN10`, 2026-12-08)

### `FN1`: Fedify 2.4.6-First Direction
- Pin and align all sidecar development to **Fedify 2.4.6**.
- Remove custom workarounds whenever Fedify 2.4.6 provides native support.
- Retain custom guards only where verified against `@fedify/*@2.4.6` source code as framework or Deno runtime gaps.

### `FN2`: Two-Lane Architecture and Retained Runtime Guards

Separate the sidecar into two explicit lanes:

1. **Lane A — Standard ActivityPub S2S (100% Fedify 2.4.6 Native)**
   - **Actors and Objects**: Personal `Person` actors (`/ap/actors/{public_id}`), server `Application` actor (`/ap/actors/server`), `Article`, `Note`, `QuoteAuthorization`, and native `Tombstone` (`410 Gone`).
   - **Discovery**: WebFinger (`setWebFingerLinksDispatcher`, `mapAlias`, `ctx.lookupWebFinger`) and NodeInfo 2.1 (`setNodeInfoDispatcher` with real counts).
   - **Collections and Delivery**: `followers` (with FEP-8fcf `syncCollection: true`), `outbox`, `featured`, `featuredTags`, and standard object collections (`replies`, `likes`, `shares`) via `setOrderedCollectionDispatcher`.
   - **Inbox and Queues**: Typed `.on(...)` inbox listeners, `.withIdempotency("per-inbox")`, `.onRequestFinished`, `InboxContext.forwardActivity`, split SQLite queues, and `ParallelMessageQueue`.
   - **Observability**: Built-in OpenTelemetry `meterProvider` (31+ metrics), `onOutboxError`, and `circuitBreaker` (`onStateChange`, `onActivityDrop`).

2. **Lane B — Claire Knowledge Federation (Thin Isolated Protocol Adapter)**
   - Owns Claire-specific endpoints and payloads: `/ap/kb`, `/ap/themes`, `/ap/kb/{number}/*`, `/ap/objects/{id}/{renditions,plus-ones,body}`, `/ap/sources/{hash}`, `claire:KnowledgeDocument`, `Grant`, `Revoke`, `claire:PlusOne`, and `claire:RenditionBody`.
   - **Three source-verified Fedify 2.4.6 constraints justify Lane B**:
     1. `@fedify/vocab@2.4.6` strips unknown `claire:*` properties during `sendActivity` (`format: "compact"`) and has no `Grant` or `Revoke` classes.
     2. `FederationBuilder` allows only one `setActorDispatcher` per `Federation` instance, and `mapActorAlias` rejects path variables (blocking `/ap/kb/{number}`).
     3. `setCollectionDispatcher` and `setOrderedCollectionDispatcher` require at least one path variable (blocking `/ap/kb` and `/ap/themes`) and emit only standard AS2 collection properties (blocking `claire:servers` and `claire:score` on `plus-ones`).
   - Lane B shares HTTP Signature `doubleKnock` and `pinned_fetch.ts` with Lane A, while isolating custom compact JSON-LD payloads.

3. **Minimum Retained Runtime Security Guards (2 Verified Fedify 2.4.6 / Deno Gaps)**
   - **Guard 1 (`loopback.ts` + `pinned_fetch.ts`)**: `@fedify/vocab-runtime@2.4.6` `getRuntimePinner()` returns `null` on Deno, and `sendActivity`, `lookupWebFinger`, and `lookupNodeInfo` bypass `documentLoaderFactory` and call `globalThis.fetch` directly. Keep `loopback.ts` for same-server delivery (`RD30`) and `pinned_fetch.ts` for DNS-rebinding defense on Deno. (If the sidecar runtime changes to Node.js or Bun later, retire `pinned_fetch.ts`.)
   - **Guard 2 (RFC 9421 POST `content-digest` Enforcement)**: `@fedify/fedify@2.4.6/src/sig/http.ts` checks `content-digest` on RFC 9421 POST requests only when the sender includes `"content-digest"` in `Signature-Input`, and `inboxChallengePolicy` only advertises components on `401`. Keep a single thin pre-check and apply it uniformly to both Lane A `handleInbox` and Lane B endpoints.

### `FN3`: Phase 0 — Stability Bug Fixes and Workaround Elimination
- **Fix queue-listener leak on `Federation` rebuild**: Configure `createFederation({ ..., manuallyStartQueue: true })`. Store one `AbortController` per `Federation` instance in `#federationFor`. Abort the old controller before rebuilding, then call `federation.startQueue(undefined, { signal })`.
- **Split `SqliteMessageQueue` by role**: Instantiate dedicated tables in `fedify.db` via `tableName`: `fedify_msg_inbox`, `fedify_msg_outbox` (wrapped in `ParallelMessageQueue(q, 4)`), `fedify_msg_fanout`, and `fedify_msg_task`. Drain or migrate legacy `fedify_message` rows once at startup. Replace the raw SQL `SELECT COUNT(*) FROM "fedify_message"` query in `sidecar/fedify/src/main.ts` with the sum of `await q.getDepth()` across all configured queues.
- **Adopt native `410 Tombstone`**: Delete `#gone`, `#goneNotes`, and `#respond` 404-to-410 rewriting in `sidecar/fedify/src/sidecar.ts`. Return `new Tombstone({ id, formerType, deleted })` directly from `setActorDispatcher`, `setObjectDispatcher(ASObject)`, and `setObjectDispatcher(QuoteAuthorization)`. Update exact-JSON sidecar tests (`notes_test.ts`, `outbox_test.ts`, `quotes_test.ts`) to match JSON-LD CURIE `formerType` serialization (`as:Person`, `as:Article`, `as:Note`, `https://w3id.org/fep/044f#QuoteAuthorization`).
- **Normalize inbox listeners**: Replace `.on(Activity)` catch-all branching with typed `.on(...)` handlers (`Follow`, `Undo`, `Accept`, `Reject`, `Create`, `Update`, `Delete`, `Like`, `Announce`, `QuoteRequest`, `Flag`, `Block`). Add `.withIdempotency("per-inbox")`. Wire `.onRequestFinished((ctx, report) => ...)` and delete `AsyncLocalStorage` `inboundFailure` and `401` response-text regex scraping.
- **Wire `circuitBreaker.onActivityDrop`**: Record 7-day TTL activity drops in server reports and structured logs.
- **Clean up dependencies and contexts**: Register `"@fedify/vocab-runtime": "jsr:@fedify/vocab-runtime@~2.4.6"` in `sidecar/fedify/deno.json` and `THIRD_PARTY_LICENSES.md`. Register all `preloadedContexts` entries in one initialization module instead of across multiple imports. Fix stale claims in `sidecar/fedify/README.md`.

### `FN4`: Fedify-Native Observability (Owner Decision 1)
- **Approved**: Replace `diagnostics.ts` `globalThis.fetch` wrapping and per-knock (`knock: 1|2`) tracking with Fedify 2.4.6 native observability:
  - Expand `probes.ts` `meterProvider` to collect native OTel metrics (`activitypub.delivery.*`, `activitypub.inbox.*`, `activitypub.signature.verification_failure`, `activitypub.circuit_breaker.state_change`, `fedify.queue.*`, `webfinger.*`).
  - Use `onRequestFinished`, `onOutboxError`, `setOutboxPermanentFailureHandler`, and `circuitBreaker.onActivityDrop`.
  - Simplify `server_reports.ts` for Lane A to consume native delivery metrics and `onOutboxError` (removing knock-1 hold timers for standard AP).
  - Connect `@fedify/debugger` and `FedifySpanExporter` (`@fedify/fedify/otel`) for development-only live trace inspection at `/__debug__`.
- Admin federation diagnostics omit per-knock (`knock: 1|2`) detail in favor of final outcome, error class, signature failure category, and circuit-breaker state.

### `FN5`: Fedify-Native Object Collections (Owner Decision 2)
- **Approved**: Migrate `/ap/objects/{id}/replies`, `/ap/objects/{id}/likes`, and `/ap/objects/{id}/shares` from Python raw AS2 JSON-LD (`src/claire/federation/object_collections.py`) to Fedify `setOrderedCollectionDispatcher`.
- Standardize pagination on Fedify's built-in `?cursor=` query parameter (retiring `?page=true&cursor=` on these three endpoints).
- Change the internal API between sidecar and Python on these three routes to return pure structured data (`{ items, total, prev_cursor, next_cursor }`) rather than raw JSON-LD strings.
- Keep `renditions`, `plus-ones`, `body`, and `sources` in Lane B.

### `FN6`: Phase 1 — Core S2S Completion
- **WebFinger and NodeInfo**:
  - Register `setWebFingerLinksDispatcher` to publish home-server FEP-3b86 Activity Intent links in JRD responses.
  - Register `setActorDispatcher.mapAlias` to resolve `/@{username}` profile URLs in WebFinger.
  - Move remote WebFinger lookups out of Python (`src/claire/federation/activity_intents.py`) onto sidecar `ctx.lookupWebFinger(...)` via internal API. Update `user_home_ap.js` follow actions to use `/api/federation/intents` instead of a hardcoded `/authorize_interaction` path.
  - Populate real `localPosts` and `localComments` counts in `setNodeInfoDispatcher` instead of `0`.
- **Followers Delivery and FEP-8fcf `Collection-Synchronization`**:
  - Move suspended/unavailable host filtering into `setFollowersDispatcher` (when `!("request" in ctx)`).
  - Replace manual `deliveryRecipients()` pagination with `ctx.sendActivity({ identifier }, "followers", activity, { preferSharedInbox: true, syncCollection: true, orderingKey })`.
  - **Privacy Rule for `?base-url=`**: Keep HTTP `GET /ap/actors/{id}/followers` empty (`{ items: [] }`) for anonymous or general requests. When `"request" in ctx && filter != null` (`?base-url=`), call `await ctx.getSignedKeyOwner()`, verify `signer.id.origin === filter.origin`, and return only followers belonging to `filter.origin`.
- **Standard Actor Collections and Outbox Cleanup**:
  - Register `setFeaturedDispatcher` to expose pinned notes and featured public documents (backed by `GET /actors/{publicId}/featured`).
  - Register `setFeaturedTagsDispatcher` to expose featured hashtags and serve `/tags/{tag}` targets instead of returning `404`.
  - Deduplicate `api.actorOutbox` calls between `.setFirstCursor` and `.setCounter` on `setOutboxDispatcher`, and add `.setLastCursor`.
- **Sidecar Hygiene and Interoperability**:
  - Add `doubleKnock` to Lane B Knowledge Federation outbox delivery (`sidecar/fedify/src/sidecar.ts` / `knowledge.ts`).
  - Split `sidecar/fedify/src/sidecar.ts` using `createFederationBuilder()` into focused modules (`actors.ts`, `collections.ts`, `inbox.ts`, `objects.ts`).
  - Set explicit `userAgent`, `documentLoaderTimeout`, `signatureTimeWindow`, `outboxRetryPolicy`, `inboxRetryPolicy`, and all 8 `kvPrefixes`.
  - Add `deno lint` checks to `deno task check` (with `@fedify/lint` kept as a manual non-locked audit so `eslint`/`argparse` `Python-2.0` does not enter `deno.lock`).

### `FN7`: Phase 2 — Fedify-Native Social, Moderation, and Tooling Expansion (Owner Decision 3)

All four Phase 2 feature sets are approved:

- **`FN7a` (Profile and Media)**:
  - Populate `Person.icon`, `Person.image`, `attachment` (`PropertyValue` metadata fields), and `Person.indexable` (aligned with `profile_public` per `GD7`/`GD8`).
  - Support outbound `Note` media attachments (`Image`, `Video`, `Audio`, `blurhash`, `sensitive`) and extract inbound `blurhash` in `timeline.ts`.
  - **Amendment to `RD11`**: Remove the prohibition on outbound `Note` media attachments. Keep `RD11` public-only visibility unchanged (no DMs or followers-only posts).
- **`FN7b` (Moderation — `Flag` and `Block`)**:
  - Store inbound `Flag` activities in a moderation report queue surfaced in `/admin/federation` (activating the existing `reject_reports` domain moderation option).
  - Support outbound `Flag` submission from Claire accounts/admins.
  - Support per-account `Block` and `Undo(Block)` in `/account/federation`, resolving deferred item `D1` in [`FEDERATION_REMOTE_READING_DESIGN.md`](FEDERATION_REMOTE_READING_DESIGN.md).
- **`FN7c` (Thread and Quote Integrity)**:
  - Call `InboxContext.forwardActivity` for replies to local objects so followers receive thread replies and ghost replies are prevented.
  - Verify inbound remote `QuoteAuthorization` objects (signature and target match).
  - Support `Add` and `Remove` activities paired with `featured` collections.
- **`FN7d` (Polls — `Question`)**:
  - Store and render inbound `Question` poll options (`oneOf` / `anyOf`), voter counts, and close times (`closed`).
  - Send outbound poll votes (`Create(Note)` with `name` and `inReplyTo`) and allow outbound poll authoring.
  - **Amendment to `RD11`**: Remove the prohibition on polls. Keep `RD11` public-only visibility unchanged.
- **Tooling and Traversal**:
  - Adopt `@fedify/testing` for mock federation unit and integration tests.
  - Replace manual first-page collection reading in `fills.ts` with `ctx.traverseCollection()`.

### `FN8`: Phase 3 — Official Deferrals and Explicit Exclusions (Owner Decision 4)

- **Officially Deferred to Phase 3** (enable later using native Fedify 2.4.6 APIs):
  - ActivityPub C2S: `setOutboxListeners`, `setInboxDispatcher`, `setMediaUploader`.
  - Portable Objects (FEP-ef61 / FEP-fe34): `mapPortableActorId`, `mapPortableOwner`, `setHashlinkMediaDispatcher`, `verifyPortableObject`, `portableInboxForwarding`, `fetchPortableMedia`.
  - Account Migration (`Move`): `movedTo`, `alsoKnownAs`, and `Move` inbox listener (absorbing the minimal continuity deferral from retired `SERVER_IDENTITY_CONTINUITY_IDEAS.md`).
  - Additional optional collections/extensions: `setLikedDispatcher`, item-level `setFollowingDispatcher`, `ctx.routeActivity`, `defineTask` polling consolidation, `EmojiReact`, `FeaturedCollection` (FEP-7aa9), and `Translation` (FEP-22cd).
- **Explicitly Excluded**:
  - `@fedify/relay` (Claire Bible does not operate a federation relay).
  - Non-SQLite KV and queue backends (`postgres`, `pglite`, `mysql`, `redis`, `amqp`, `denokv`, `cfworkers`).
  - External web framework adapters (`hono`, `express`, `fastify`, etc.; keep `Deno.serve`).
  - `benchmarkMode`.

### `FN9`: Preserved Claire Bible Architectural Invariants
The following rules remain unchanged across all phases:
- `FK1`, `FK2`, `FK7`: Claire owns all accounts, keys, auth, and content; sidecar calls Claire one-way over `data/run/federation.sock` (`HMAC-SHA256`); `fedify.db` holds transient KV and queues only.
- `K1`–`K10`: Single-FQDN multi-account namespace with optional `handle_host`, immutable numeric `public_id` actor IDs, sandboxed `usercontent` iframe, and HMAC-tokenized `media` proxy.
- `GD4`–`GD8`: Always-on federation for active accounts with `USERNAME`; `profile_public` controls discovery and indexing only.
- `RD11` (visibility core), `RD21`, `RD27`, `RD30`: Public-only remote posts (no DMs/followers-only), abstract-only `Article`s, multi-file SQLite isolation (`claire.db`, `auth.db`, `client.db`, `fedify.db`), and sidecar loopback for same-server actors.
- `KD1`–`KD15`, `KS1`–`KS10`: Personal vs shared KB isolation and `real` ↔ `fictional` worldview firewall.
- Console UI contract (`AGENTS.md`) and MIT/Apache-2.0/BSD/ISC sidecar dependency license allowlist.

### `FN10`: Complete Fedify 2.4.6 Feature Status Matrix

#### Group A — Core `Federation` Options, Queues, and Lifecycle

| Fedify 2.4.6 Capability | Status Before Design | Current Status | Current Location | Target Phase |
| :--- | :--- | :--- | :--- | :--- |
| `manuallyStartQueue` + `startQueue({ signal })` | Unwired (queue leak) | `Implemented (FNU0)` | `sidecar/fedify/src/sidecar.ts` (`#federationFor`) | `P0` |
| Split `queue: { inbox, outbox, fanout, task }` | Partial (single queue) | `Implemented (FNU0)` | `sidecar/fedify/src/queues.ts`, `main.ts` | `P0` |
| `ParallelMessageQueue(queue, workers)` | Unwired | `Implemented (FNU0)` | `sidecar/fedify/src/queues.ts` (`outbox`, 4 workers) | `P0` |
| `SqliteMessageQueue.getDepth()` | Workaround (raw SQL) | `Implemented (FNU0)` | `sidecar/fedify/src/queues.ts`, `main.ts` | `P0` |
| `circuitBreaker.onActivityDrop` | Partial (`onStateChange` only) | `Implemented (FNU0)` | `sidecar/fedify/src/sidecar.ts`, `server_reports.ts` | `P0` |
| `outboxRetryPolicy`, `inboxRetryPolicy`, `taskRetryPolicy` | Defaulted | `Implemented (FNU1)` | `sidecar/fedify/src/federation.ts` | `P1` |
| `meterProvider` (31+ OTel metrics) | Partial (1 metric stub) | `Implemented (FNU1)` | `sidecar/fedify/src/probes.ts` | `P1` (`FN4`) |
| `tracerProvider` + `FedifySpanExporter` (`./otel`) | Unwired | `Implemented (FNU2e)` | `sidecar/fedify/src/sidecar.ts` (`CLAIRE_FEDIFY_DEBUG=1`) | `P2` (dev) |
| `defineTask` / `enqueueTask` / `taskDeduplication*` | Unwired | `Deferred (FN8)` | Poll loops in `sidecar/fedify/src/main.ts` | `P3` |
| `documentLoaderFactory`, `contextLoaderFactory`, `authenticatedDocumentLoaderFactory`, `kvCache` | Workaround (`globalThis.fetch` + `preloadedContexts`) | `Implemented (FNU0, Retained Guard 1)` | `claire_contexts.ts`, `loopback.ts`, `private_network.ts`, `knowledge.ts`, `renditions.ts` | `Retain` |
| `userAgent`, `documentLoaderTimeout`, `trailingSlashInsensitive`, `permanentFailureStatusCodes` | Defaulted | `Implemented (FNU1)` | `sidecar/fedify/src/federation.ts` | `P1` |
| Remaining 4 `kvPrefixes` + `publicKeyTtl` / `httpMessageSignaturesSpecTtl` | Partial (4 of 8 prefixes) | `Implemented (FNU1)` | `sidecar/fedify/src/purge.ts`, `federation.ts` | `P1` |
| `createFederationBuilder()` | Unwired | `Implemented (FNU1)` | `sidecar/fedify/src/federation.ts`, `actors.ts`, `objects.ts`, `collections.ts`, `inbox.ts` | `P1` |
| `benchmarkMode` | Unwired | `Excluded (FN8)` | — | `Exclude` |

#### Group B — Actor, Object Dispatchers, Tombstone, and URI Routing

| Fedify 2.4.6 Capability | Status Before Design | Current Status | Current Location | Target Phase |
| :--- | :--- | :--- | :--- | :--- |
| Native `Tombstone` return → `410 Gone` | Workaround (`#gone`/`#goneNotes`) | `Implemented (FNU0)` | `sidecar/fedify/src/actors.ts`, `objects.ts` | `P0` |
| `setActorDispatcher.authorize` | Unwired | `Deferred (FN8)` | — | `P3` |
| `setObjectDispatcher.authorize` | Unwired | `Implemented (FNU6)` | `sidecar/fedify/src/objects.ts` (`authorizeRequestObject` on `ASObject` & `QuoteAuthorization`) | `P3` (done early in `FNU6`) |
| `setActorDispatcher.mapAlias` | Unwired | `Implemented (FNU1, FNU3a)` | `sidecar/fedify/src/actors.ts` (`/@{username}` & `/.well-known/apgateway/{did}...`) | `P1` |
| `setActorDispatcher.mapActorAlias(path, id)` | Unwired (`/ap/actors/server` used) | `Excluded (FN2 Lane B)` | `sidecar/fedify/src/actors.ts` (`/ap/actors/server` retained; Lane B KB actors stay external) | `Retain` |
| `setActorDispatcher.mapPortableActorId` | Unwired | `Implemented (FNU3a)` | `sidecar/fedify/src/actors.ts` | `P3` (done in `FNU3a`) |
| `ctx.getSignedKey()` / `ctx.getSignedKeyOwner()` / `ctx.isSignedByAudience()` | Workaround (`verifyRequestDetailed`) | `Implemented (FNU1, FNU6)` | `sidecar/fedify/src/collections.ts`, `objects.ts` | `P1` (`?base-url=`, `FNU6`) |
| `ctx.parseUri()` | Partial (`Follow` only) | `Implemented (FNU1)` | `sidecar/fedify/src/sidecar.ts`, `objects.ts` | `P1` |
| `Person` attributes (`icon`, `image`, `attachment` `PropertyValue`, `indexable`) | Partial (`discoverable` only) | `Implemented (FNU2c-1)` | `sidecar/fedify/src/actors.ts` (`buildPerson`) | `P2` (`FN7a`) |

#### Group C — Collection Dispatchers, Delivery, and Sync (FEP-8fcf)

| Fedify 2.4.6 Capability | Status Before Design | Current Status | Current Location | Target Phase |
| :--- | :--- | :--- | :--- | :--- |
| `ctx.sendActivity(..., "followers", { preferSharedInbox, syncCollection, orderingKey })` | Workaround (`deliveryRecipients`) | `Implemented (FNU1)` | `sidecar/fedify/src/sidecar.ts`, `notes.ts` | `P1` |
| `setFollowersDispatcher` (`filter`, `.setFirstCursor`, `.setLastCursor`, `.authorize`) | Partial (`.setCounter` only) | `Implemented (FNU1, FNU6/v91)` | `sidecar/fedify/src/collections.ts` (signed `?base-url=`, `.setFirstCursor`, `.setCounter`, `hide_collections`) | `P1` |
| `setFollowingDispatcher` (cursors, items) | Partial (total count only) | `Implemented (FNU3c/v91)` | `sidecar/fedify/src/collections.ts` (`.setFirstCursor`, `.setCounter`, `hide_collections`) | `P3` (done early) |
| `setOutboxDispatcher` (`.setLastCursor`, single fetch) | Partial (duplicate API calls) | `Implemented (FNU1)` | `sidecar/fedify/src/collections.ts` | `P1` |
| `setFeaturedDispatcher` | Unwired | `Implemented (FNU1, FNU7)` | `sidecar/fedify/src/collections.ts` (`objects` + pinned `note` items) | `P1` |
| `setFeaturedTagsDispatcher` | Unwired (`/tags/*` returns 404) | `Implemented (FNU1)` | `sidecar/fedify/src/collections.ts`, `src/claire/api/server.py` (`/tags/{tag}`) | `P1` |
| `setLikedDispatcher`, `setInboxDispatcher` | Unwired | `Deferred (FN8)` | — | `P3` |
| `setCollectionDispatcher` / `setOrderedCollectionDispatcher` | Workaround (raw Python JSON-LD) | `Implemented (FNU1, FN5)` | `sidecar/fedify/src/collections.ts` (`replies`/`likes`/`shares`; Lane B retained for `kb`/`themes`/`renditions`/`plus-ones`) | `P1` (`FN5`) |
| `ctx.traverseCollection()` | Workaround (manual paging) | `Implemented (FNU2a)` | `sidecar/fedify/src/fills.ts` | `P2` (`fills.ts`) |
| `sendActivity` (`fanout`, `normalizeExistingProofs`, `excludeBaseUris`) | Partial (`preferSharedInbox`, `orderingKey`) | `Implemented (FNU1)` | `sidecar/fedify/src/sidecar.ts`, `notes.ts` | `P1` |

#### Group D — Inbox, Outbox (C2S), and Media Listeners

| Fedify 2.4.6 Capability | Status Before Design | Current Status | Current Location | Target Phase |
| :--- | :--- | :--- | :--- | :--- |
| Typed `setInboxListeners.on(SpecificActivity, ...)` | Partial (single `Activity` catch-all) | `Implemented (FNU0, FNU2a, FNU3c)` | `sidecar/fedify/src/inbox.ts` (`Follow`, `Undo`, `Accept`, `Reject`, `Create`, `Update`, `Delete`, `Like`, `Announce`, `QuoteRequest`, `Flag`, `Block`, `Move`, `Add`, `Remove`) | `P0` |
| `setInboxListeners.withIdempotency(strategy)` | Unwired | `Implemented (FNU0)` | `sidecar/fedify/src/inbox.ts` (`"per-inbox"`) | `P0` |
| `setInboxListeners.onRequestFinished((ctx, report))` | Workaround (`AsyncLocalStorage` + regex) | `Implemented (FNU0)` | `sidecar/fedify/src/inbox.ts`, `sidecar.ts` | `P0` (`FN4`) |
| `InboxContext.forwardActivity(...)` | Unwired | `Implemented (FNU2a, FNU6)` | `sidecar/fedify/src/sidecar.ts` (`#forwardReply`) | `P2` (`FN7c`) |
| `ctx.routeActivity(...)` | Unwired | `Deferred (FN8)` | — | `P3` |
| `setOutboxListeners`, `setMediaUploader` | Unwired | `Deferred (FN8)` | — | `P3` |
| `setHashlinkMediaDispatcher` | Unwired | `Implemented (FNU3b, FNU7)` | `sidecar/fedify/src/federation.ts`, `src/claire/api/federation_routes.py` | `P3` (done in `FNU3b`) |

#### Group E — Discovery (WebFinger and NodeInfo)

| Fedify 2.4.6 Capability | Status Before Design | Current Status | Current Location | Target Phase |
| :--- | :--- | :--- | :--- | :--- |
| `setWebFingerLinksDispatcher` | Unwired (home intents missing) | `Implemented (FNU1)` | `sidecar/fedify/src/actors.ts` | `P1` |
| `ctx.lookupWebFinger()` / `@fedify/webfinger` | Workaround (Python HTTP fetch) | `Implemented (FNU1)` | `sidecar/fedify/src/sidecar.ts` (`/internal/webfinger`) | `P1` |
| `ctx.lookupObject()` | Partial (recipients of the follow, note, and interaction tasks only; no lookup for a person) | `Implemented (FNU1a, FNU2c-1, FNU3a)` | `sidecar/fedify/src/lookup.ts`, `sidecar.ts` (`/internal/lookup`) | `P1` (`FNU1a`) |
| `setNodeInfoDispatcher` (`localPosts`, `localComments`) | Partial (hardcoded `0`) | `Implemented (FNU1)` | `sidecar/fedify/src/actors.ts` | `P1` |
| `ctx.lookupNodeInfo()` / `getNodeInfo()` | Workaround (unsigned/no dev flag) | `Implemented (Retained Lane B)` | `sidecar/fedify/src/knowledge.ts` | `Retain` (Lane B) |

#### Group F — Security, Signatures, Proofs, and Portable Objects

| Fedify 2.4.6 Capability | Status Before Design | Current Status | Current Location | Target Phase |
| :--- | :--- | :--- | :--- | :--- |
| `inboxChallengePolicy` | Unwired | `Implemented (FNU2a)` | `sidecar/fedify/src/federation.ts` | `P2` |
| `firstKnock`, `signatureTimeWindow`, `maxHttpSignatures` | Defaulted (duplicate constant) | `Implemented (FNU1)` | `sidecar/fedify/src/federation.ts` | `P1` |
| `doubleKnock` on Lane B KF outbox | Partial (Lane A only) | `Implemented (FNU1)` | `sidecar/fedify/src/knowledge.ts` | `P1` |
| FEP-8b32 Object Integrity Proofs & LD Signatures | Connected (Lane A automatic) | `Implemented (FNU0, FNU3a)` | `sidecar/fedify/src/portable.ts` | `Retain` |
| FEP-ef61 Portable Objects & FEP-fe34 (`mapPortableOwner`, `verifyPortableObject`, `portableInboxForwarding`, `fetchPortableMedia`) | Unwired | `Implemented (FNU3a, FNU3b, FNU7)` | `sidecar/fedify/src/portable.ts`, `actors.ts`, `collections.ts`, `objects.ts`, `federation.ts`, `lookup.ts`, `src/claire/federation/media_proxy.py` | `P3` (done in `FNU3` & `FNU7`) |
| *(Fedify 2.4.6 gap)* RFC 9421 POST `content-digest` check | Partial (missing on standard inbox) | `Implemented (FNU0, Retained Guard 2)` | `sidecar/fedify/src/sidecar.ts` (Lane A + Lane B) | `P0` |
| *(Deno runtime gap)* Socket IP pinning + SSRF guard | Partial (KF POST only) | `Implemented (FNU0, Contract 1.39, Retained Guard 1)` | `sidecar/fedify/src/pinned_fetch.ts`, `private_network.ts`, `loopback.ts` | `Retain` |

#### Group G — `@fedify/vocab` 2.4.6 Activities, Objects, and Extensions

| Fedify 2.4.6 Capability | Status Before Design | Current Status | Current Location | Target Phase |
| :--- | :--- | :--- | :--- | :--- |
| `Flag` (inbound reports + outbound) | Partial (ignored or rejected) | `Implemented (FNU2b)` | `sidecar/fedify/src/inbox.ts`, `src/claire/api/accounts_routes/federation_moderation.py`, `src/claire/store/federation_reports.py` | `P2` (`FN7b`) |
| `Block` / `Undo(Block)` (per-account) | Unwired (domain-only) | `Implemented (FNU2b, FNU7)` | `sidecar/fedify/src/inbox.ts`, `src/claire/store/federation_blocks.py`, `/api/v1/accounts/{id}/{block,unblock}` | `P2` (`FN7b`, `FNU7`) |
| `Note`/`Article` media (`Image`/`Video`/`Audio`, `blurhash`, `sensitive`) | Partial (`blurhash: null` inbound) | `Implemented (FNU2c-1, FNU2c-2)` | `sidecar/fedify/src/notes.ts`, `timeline.ts`, `src/claire/federation/media_{images,daemon}.py` | `P2` (`FN7a`) |
| Remote `QuoteAuthorization` verification + `Add`/`Remove` | Partial (outbound/incoming request only) | `Implemented (FNU2a)` | `sidecar/fedify/src/quotes.ts`, `inbox.ts`, `objects.ts` | `P2` (`FN7c`) |
| `Question` polls (`oneOf`/`anyOf`/`closed`/`voters`) | Partial (text-only storage) | `Implemented (FNU2d)` | `sidecar/fedify/src/notes.ts`, `timeline.ts`, `src/claire/store/federation_polls.py` | `P2` (`FN7d`) |
| `Move` | Unwired | `Implemented (FNU3c, FNU7)` | `sidecar/fedify/src/inbox.ts`, `sidecar.ts`, `src/claire/federation/portable_migration.py`, `accounts.moved_locked` | `P3` (done in `FNU3c`, hardened in `FNU7`) |
| `Translation` (FEP-22cd) | Unwired | `Implemented (FNU6)` | `sidecar/fedify/src/notes.ts`, `objects.ts`, `timeline.ts`, `src/claire/translation/published.py` | `P3` (done in `FNU6`) |
| `EmojiReact`, `FeaturedCollection` (FEP-7aa9) | Unwired | `Deferred (FN8)` | — | `P3` |
| Non-public `audience` (`followers`, `direct`, `kb`, `unlisted`) | Unwired | `Implemented (FNU6, FNU7)` | `sidecar/fedify/src/notes.ts`, `objects.ts`, `timeline.ts`, `src/claire/api/accounts_routes/federation_notes.py` | `Exclude` (`RD11` amended by `FNU6`/`FNU7`) |

#### Group H — Official `@fedify/*` Ecosystem, Testing, and Operations

| Fedify 2.4.6 Package / Tool | Status Before Design | Current Status | Current Location | Target Phase |
| :--- | :--- | :--- | :--- | :--- |
| `@fedify/vocab-runtime` formal `deno.json` import | Partial (unaliased specifier) | `Implemented (FNU0)` | `sidecar/fedify/deno.json` | `P0` |
| `@fedify/lint` | Unwired | `Excluded (FNU2e, Option A)` | `sidecar/fedify/deno.json` (`deno lint` wired in `deno task check`; `@fedify/lint` manual audit only due to `Python-2.0` `argparse`) | `Opt-A` |
| `@fedify/testing` | Unwired | `Implemented (FNU2e)` | `sidecar/fedify/tests/` | `P2` |
| `@fedify/debugger` (`/__debug__`, dev only) | Unwired | `Implemented (FNU2e)` | `sidecar/fedify/src/sidecar.ts` (`CLAIRE_FEDIFY_DEBUG=1`) | `P2` |
| `@fedify/cli` | Unwired | `Implemented (FNU2e)` | `sidecar/fedify/README.md` | `P2` |
| `@fedify/relay`, non-SQLite drivers, framework adapters | Unwired | `Excluded (FN8)` | — | `Exclude` |

---

## 3. Implementation Plan, Contract, and Schema Impact (`FNU0`–`FNU7`)

### `FNU0`: Phase 0 — Sidecar Stability and Native Core Cleanup (Implemented 2026-12-09)
- **Sidecar files**: `sidecar/fedify/deno.json`, `deno.lock`, `README.md`, `src/claire_contexts.ts`, `src/queues.ts`, `src/main.ts`, `src/sidecar.ts`, `src/diagnostics.ts`, `src/probes.ts`, `src/server_reports.ts`, `src/pinned_fetch.ts`, `src/key_address.ts`, `src/knowledge.ts`, `src/renditions.ts`, plus `tests/{claire_context,diagnostics,mastodon_signature,notes,outbox,probes,queues,quotes,server_reports}_test.ts`, `e2e/availability_e2e.ts`, and `tests/test_drfed_docker.py`.
- **Internal API contract**: Preserved Contract `1.29` sealed wire shapes; `DeliveryRecord` emits `knock: 1` and `attempt: 1` for final native outcomes until the `1.30` contract bump.
- **SQLite (`fedify.db`)**: Added `fedify_msg_inbox`, `fedify_msg_outbox` (`ParallelMessageQueue(4)`), `fedify_msg_fanout`, and `fedify_msg_task`; legacy `fedify_message` migrates at startup and drops; queue depth uses `getDepth()`.
- **Verification**: `deno task check`, `deno task test`, `.venv/bin/pytest tests/test_fedify_sidecar.py`.

### `FNU1`: Phase 1 — Core S2S Convergence (Contract Bump `1.30`, Implemented 2026-12-09)
- **Sidecar files**: Split `sidecar.ts` via `createFederationBuilder()` into `src/actors.ts`, `src/objects.ts`, `src/collections.ts`, `src/inbox.ts`, and `src/federation.ts`. Wired `setWebFingerLinksDispatcher`, `mapAlias`, real `setNodeInfoDispatcher` counts, `setFeaturedDispatcher`, `setFeaturedTagsDispatcher`, `setOrderedCollectionDispatcher` (`replies`, `likes`, `shares`), `setFollowersDispatcher` signed `?base-url=` origin verification via `getSignedKeyOwner()`, `sendActivity(..., "followers", { syncCollection: true })`, `GET /internal/webfinger`, explicit runtime/retry/`kvPrefixes` (`ALL_KV_PREFIXES`), expanded `probes.ts` OTel counters, and Lane B `doubleKnock` in `knowledge.ts`. (`@fedify/lint` stays deferred until the offline Deno cache, `deno.lock`, and `THIRD_PARTY_LICENSES.md` sync online.)
- **Python & frontend files**:
  - `src/claire/api/federation_routes.py` & `federation_collection_routes.py`: bumped contract `1.30`; added `local_posts`/`local_comments` to `/config`, added `GET /actors/{public_id}/featured` and `GET /actors/{public_id}/featured-tags`, and converted `/objects/{id}/collections/{replies,likes,shares}` to structured `{ items, total, prev_cursor, next_cursor }` payloads with `?cursor=`.
  - `src/claire/federation/object_collections.py`: removed raw AS2 JSON-LD builders for `replies`, keeping Lane B helpers (`renditions`, `rendition_body_document`, `source_index`, `plus_ones`).
  - `src/claire/federation/activity_intents.py`, `src/claire/api/accounts_routes/post_interactions.py`, `docker-compose.yml`, & `src/bible/static/js/user_home_ap.js`: added `fetch_via_sidecar`, routed `/api/federation/intents` through `CLAIRE_FEDIFY_URL`, and replaced hardcoded `/authorize_interaction` links in User Home with `/api/federation/intents`.
  - `src/claire/api/server.py` & `security.py`: added public `GET`/`HEAD /tags/{tag}` route for featured tags.
- **Verification**: `deno task check`, `deno task test`, `.venv/bin/pytest tests/test_federation_routes.py tests/test_federation_object_collections.py tests/test_federation_opinions.py tests/test_post_interactions.py tests/test_federation_compose.py tests/test_route_surface_contract.py tests/test_api_security.py tests/test_fedify_sidecar.py`.

### `FNU1a`: Phase 1 Addition — Fediverse Lookup on Lane A (Contract Stays `1.30`, Implemented 2026-12-09)
- **Origin**: Owner request of 2026-12-09: an ActivityPub search for the command palette, inside what Fedify gives (the example of the owner: a typed user handle connects to the server and shows the profile). This unit is not one of the locked decisions `FN1`–`FN10`. It applies `FN1` (only what Fedify 2.4.6 gives), `FN2` (Lane A, no new guard), `FN6` (a read of another server goes through the sidecar, not through Python), and `FN9` to that request. The current state is in [`../implementation/FEDERATION.md`](../implementation/FEDERATION.md) Section 30.
- **Scope that Fedify gives**: `ctx.lookupObject()` with the signed loader `ctx.getDocumentLoader({ identifier })`: a handle goes through WebFinger, an address is read as a document. Fedify 2.4.6 has no search by words and no index of other servers. Thus the function is a lookup of one handle or one address, and its name in the page is "페디버스 조회" (Fediverse lookup), not "검색".
- **Sidecar files**: `src/lookup.ts` (new: `lookupTarget`, `fediverseLookup`), `src/sidecar.ts` (HMAC-signed `GET /internal/lookup`, next to `GET /internal/webfinger`), `src/timeline.ts` (`authorProfile`, one rule for `context.ts` and `lookup.ts`), `tests/lookup_test.ts`. The answer for a post is the normal form `TimelineObject` that exists (`normalObject`), and the answer for an actor uses `actorProfile` and `actorType`.
- **Python & frontend files**:
  - `src/claire/api/federation_internal.py`: `sidecar_endpoint` and `sidecar_get`, the one client of Claire for the sidecar. `fetch_via_sidecar` of `FNU1` (`activity_intents.py`, `post_interactions.py`) uses it too.
  - `src/claire/store/federation.py`: `address_host`, the one rule for the host of a handle or an address (the follow route and the lookup route; the sidecar has `actorAddressHost`).
  - `src/claire/api/accounts_routes/federation_lookup.py`, `__init__.py`, `src/claire/api/security.py`: `POST /api/federation/lookup` for a signed-in account. Python makes no request to another server and has no second path when the sidecar is not available (503 `lookup_unavailable`).
  - `src/claire/api/federation_routes.py`: `object_refusal`, one set of rules for an object from the inbox and for an object from a lookup.
  - `src/bible/static/js/command_palette.js`, `syndication_client.js`, `appbar.js`, `src/bible/static/css/syndication.css`, `src/bible/templates/partials/common_appbar.html`, `src/claire/i18n/locales/{en,ko}.json`: the lookup row of the palette, the profile view in stage 1 of `/syndication`, and the call of the palette with Ctrl+K (owner request of the same day; [`HOME_OVERVIEW_AND_CONTEXT_PANEL_DESIGN.md`](HOME_OVERVIEW_AND_CONTEXT_PANEL_DESIGN.md) Section 2).
- **Internal API contract**: The version stays `1.30`: no sealed shape of `/internal/federation/v1` changes, and `1.31` stays with `FNU2`. `GET /internal/lookup` is a route of the sidecar (the direction of `GET /internal/webfinger`); `tests/fixtures/federation_lookup/` fixes its shape for the two sides.
- **Invariants (`FN9`)**: `RD11` (only a public post gets an answer), `RD30` (a target on this server takes the loopback of the sidecar, with no local path), the rules for other servers (`suspend`, `limit`, unavailable), and Guard 1 of `FN2` as the follow task has it. No table and no schema change: an actor answer stores nothing, and a post answer is an item outside the home stream (`federation_timeline_items`, as `POST /api/federation/posts/item`).
- **Waits for Phase 2**: the avatar and the header of a profile (`FN7a`), `@fedify/testing` for `lookup_test.ts` (`FN7` tooling), and the per-account `Block` (`FN7b`), which must also refuse a lookup.
- **Decisions of the agent (not owner decisions)**: a request goes out only on Enter, not for each key; only a signed-in account can look up; the severity `limit` hides a post of an author that the account does not follow, and the profile stays visible; the numbers of a profile are the `totalItems` of the three collections; an answer stays in memory for 300 seconds, and one account gets 30 lookups in 60 seconds; the page parameters `object`, `uri`, and `inReplyTo` of the Activity Intent templates that `FNU1` published open the lookup view (before this unit no page code read them).
- **Verification**: `deno task check`, `deno task test`, `.venv/bin/pytest tests/test_federation_lookup.py tests/test_post_interactions.py tests/test_federation_routes.py tests/test_route_surface_contract.py tests/test_api_security.py`, and `e2e/fediverse_lookup.spec.js`.

### `FNU2`: Phase 2 — Social, Moderation, and Tooling Expansion (Waves 1–6, Implemented 2026-12-09)

Phase 2 executed sequentially in six owner-locked units (`FNU2a` through `FNU2e`):

- **`FNU2a` (Wave 1 — Contract `1.31`, `client.db` v15, Thread, Quote, and Collection Integrity, Implemented 2026-12-09)**:
  - `InboxContext.forwardActivity`: `TimelineEventResponse` / `TimelineDecision` adds `forward_actor_public_ids` (`string[]`) for reply `Create` activities targeting local objects so followers receive thread replies and ghost replies are prevented (`FN7c`).
  - Remote `QuoteAuthorization` verification: `TimelineObject` adds `quote_authorized` (`boolean | null`), persisted in `federation_timeline_items.quote_authorized` (`client.db` v15); the sidecar verifies remote `QuoteAuthorization` proofs (signature/origin and matching `interactingObject` and `interactionTarget`).
  - Inbound `Add` / `Remove` (`featured`): `InboxEvent` adds `target_iri` (`string | null`); the sidecar registers `.on(Add, ...)` and `.on(Remove, ...)` and Claire validates `object_iri` and same-origin `target_iri` in `/inbox-events`.
  - `ctx.traverseCollection`: `sidecar/fedify/src/fills.ts` (`readActorPosts`) moves from a manual `next` loop to `ctx.traverseCollection(...)` while keeping `MAX_REQUESTS`, `FILL_SECONDS`, same-origin, and `isBlocked` guards.
  - `inboxChallengePolicy`: configured in `sidecar/fedify/src/federation.ts` alongside the retained RFC 9421 POST `content-digest` guard (`FN2` Guard 2).

- **`FNU2b` (Wave 2 — Contract `1.32`, `claire.db` v77, `client.db` v16, Moderation: `Flag` and `Block`, Backend Implemented 2026-12-09)**:
  - `Flag` (`FN7b`): inbound `Flag` (`object_iris`, `report_content`) creates rows in `federation_reports` (`claire.db` v77, `src/claire/store/federation_reports.py`) while honoring `reject_reports` (`reports_rejected`), served via `/api/admin/federation/reports*` (`resolve`/`dismiss` with `admin_audit`); outbound `POST /api/federation/reports` enqueues anonymized (`SERVER_ACTOR_ID` = `"server"`) `flag` tasks on `/internal/federation/v1/client-tasks`.
  - Per-account `Block` and `Undo(Block)` (`FN7b`, resolving deferred item `D1`): `federation_account_blocks` in `client.db` v16 (`src/claire/store/federation_blocks.py`, cleaned in `purge_account` and `server_purge`), `/api/account/federation/blocks*` (`GET`/`POST`/`DELETE`) queuing `block`/`unblock` client tasks (`block` ack resolves `actor_iri` and removes follow/follower relationships), and block enforcement across `POST /api/federation/lookup` (`403 blocked_actor`), `/timeline-events`, `/inbox-events` (`Follow`), `/fill-objects`, and `/quote-events`.

- **`FNU2c-1` (Wave 3 — Contract `1.33`, `claire.db` v78, `client.db` v17, Profile and Still Image Media, Backend Implemented 2026-12-09)**:
  - Actor profile (`FN7a`): `claire.db` v78 adds `avatar_media_key`, `header_media_key`, `profile_fields_json` (max 4 `PropertyValue` items), `indexable`, and `federation_profile_media` (`src/claire/store/federation_profile_media.py`); `/api/account/profile*` (`src/claire/api/accounts_routes/federation_profile.py`) surfaces `GET`/`PATCH` and avatar/header upload/delete queuing `update_actor`; `ActorRecord` emits `icon`, `image`, `fields`, `indexable` (`Person.icon`/`image`/`PropertyValue`/`indexable`).
  - Still images (`FN7a`): `Pillow` (`src/claire/federation/media_images.py`) + `pillow-heif` + pure-Python BlurHash (`toot:blurhash` inbound and outbound), Mastodon 4.3+ image limits (`PNG`/`JPEG`/`WEBP`/`GIF` plus `AVIF` and `HEIC`/`HEIF` inputs converted to universal `JPEG`/`PNG` outputs — and animated `AVIF` or oversize `PNG` converted to `WEBP` — max 16 MiB and 4 per `Note`, avatar/header max 2 MiB capped at 400x400 / 1500x500, EXIF transposed and stripped, decompression-bomb cap `MAX_IMAGE_PIXELS`), `client.db` v17 `federation_media_uploads` + `federation_notes.attachments_json`, `POST`/`GET`/`PATCH /api/federation/media`, public `GET /media/federation/{media_id}`, `NoteRecord.attachments`, `Note` `sensitive` + `media_ids`, and `FNU1a` lookup actor `icon`/`image`/`fields`/`indexable` + attachment `media`.

- **`FNU2c-2` (Wave 4 — Contract `1.34`, Video and Audio Media, Implemented 2026-12-09)**:
  - Standalone FFmpeg LGPL Docker daemon (`sidecar/media/`, internal `default` network only, zero internet egress, read-only rootfs, HMAC-SHA256 authenticated `GET /healthz`, `POST /jobs`, `GET /jobs/{job_id}`, `DELETE /jobs/{job_id}` over shared `CLAIRE_MEDIA_STAGING_DIR`), async `POST` (`202`) / `GET /api/federation/media/{media_id}` pipeline (`503 media_processor_unavailable` when unconfigured or unreachable), and public `GET`/`HEAD /media/federation/{media_id}/poster`.
  - Mastodon 4.3+ video (`MP4`/`WEBM`/`MOV`/`M4V` -> H.264/AAC MP4 `faststart`, max 99 MiB, 1 per `Note`, `104 MiB` upload cap in `BodyLimitMiddleware`) and audio (`MP3`/`OGG`/`WAV`/`FLAC`/`OPUS`/`AAC`/`M4A`/`3GP`, max 40 MiB, 1 per `Note`), mutual exclusion (`mixed_media_kinds`, `too_many_attachments`, `media_not_ready`), video poster JPEG BlurHash (`toot:blurhash`), and Contract `1.34` `kind`, `poster_url`, and `duration` on `NoteAttachment` and `TimelineAttachment`.

- **`FNU2d` (Wave 5 — Contract `1.35`, `client.db` v18, `Question` Polls, Backend Implemented 2026-12-09)**:
  - `client.db` v18 (`src/claire/store/federation_polls.py`): adds `poll_json` columns to `federation_timeline_items` and `federation_notes`, `federation_poll_votes` table (cleaned in `client_db.purge_account` and note deletion), and `"vote"` kind on `federation_client_outbox`.
  - Contract `1.35` (`NoteRecord.poll`, `TimelineObject.poll`, `InboxEventRequest.vote_option`, `ClientTaskItem.kind = "vote"`): outbound `Note` with `poll` emits `@fedify/vocab` `Question` (`oneOf`/`anyOf`, `voters`, `endTime`/`closed`), inbound `Create(Note)` votes targeting local `Question` records deduplicate single/multi votes and trigger coalesced/throttled `update_note` broadcasts, and outbound votes enqueue `"vote"` tasks (or tally directly on same-server polls) while returning `own_votes` across timeline, note, and `FNU1a` lookup payloads.

- **`FNU2e` (Wave 6 — Official Fedify 2.4.6 Tooling and Dev Observability, Implemented 2026-12-09)**:
  - Dependencies and licenses (`sidecar/fedify/deno.json`, `deno.lock`, `THIRD_PARTY_LICENSES.md`): added `@fedify/testing@~2.4.6`, `@fedify/debugger@~2.4.6`, and `@opentelemetry/sdk-trace-base@2.12.0` (`Apache-2.0`); all 12 JSR and 33 npm packages match `PERMITTED_LICENSES` in `tests/test_federation_compose.py`. Following owner Option A decision, excluded `@fedify/lint` from `deno.lock` (`eslint` transitive `argparse@2.0.1` `Python-2.0` license) and wired built-in `deno lint` into `deno task check`, keeping `@fedify/lint` documented as an optional manual non-locked audit.
  - Dev-only debugger and OTel traces (`sidecar/fedify/src/sidecar.ts`, `src/main.ts`): reads `CLAIRE_FEDIFY_DEBUG` safely via `Deno.permissions.querySync` so production `Dockerfile` `--allow-env` stays unchanged; when `CLAIRE_FEDIFY_DEBUG=1`, attaches `@fedify/fedify/otel` (`FedifySpanExporter` + `BasicTracerProvider`) and serves `@fedify/debugger` at `/__debug__` (default OFF returning `404`).
  - Testing and CLI docs (`sidecar/fedify/tests/`, `README.md`): adopted `@fedify/testing` (`createFederation`, `createContext`) in `lookup_test.ts` (for remote `Question` poll parsing and `ap://` refusal), tested `/__debug__` off-by-default and enabled states in `sidecar_test.ts`, and documented `@fedify/cli` dev commands (`fedify lookup`, `fedify tunnel`, `fedify webfinger`, `fedify nodeinfo`).

- **Console UI & User Home UI (must obey `AGENTS.md` Console UI rules)**:
  - `/account/profile`: avatar (`icon`), header (`image`), custom profile links/fields (`PropertyValue`, max 4), and indexing notice.
  - `/account/federation`: per-account block list (`Block`/`Undo(Block)`).
  - `/admin/federation`: inbound `Flag` moderation report queue (honoring `reject_reports`).
  - User Home / `/syndication`: media composer & renderer, `Question` poll composer & voting UI, outbound `Flag` report action.
- **Verification**: `tests/test_console_ui_contract.py`, `e2e/console_ui_consistency.spec.js`, `@fedify/testing` sidecar suites, and E2E tests covering media attachments, polls, `Block`/`Flag`, and reply forwarding.

### `FNU3`: Phase 3 — FEP-ef61 / FEP-fe34 Portable Identity, Gateways, and Account Migration (`Waves 7–9`)

Owner-locked architectural decisions (2026-12-10):
- **Path strategy (1a)**: New Claire accounts use `/ap/actors/{public_id}` and `/ap/objects/{public_id}` as their default `portable_actor_path` / `portable_path`; accounts and objects imported from external Fedify Collective servers preserve their original relative paths under `/.well-known/apgateway/{did}{path}`.
- **Cutover scope (2a)**: Personal user actors and personal Lane A notes/objects switch from classic HTTP-only publishing to FEP-ef61 / FEP-fe34 Compatible Identifiers (`https://{gateway}/.well-known/apgateway/{did}{path}`) signed with per-account `did:key` Ed25519 Object Integrity Proofs. `SERVER_ACTOR_ID` (`/ap/actors/server`) and Lane B shared Knowledge Base actors / Knowledge Federation (`/ap/kb/...`, `knowledge.ts`, `renditions.ts`) remain on classic HTTP paths.

Phase 3 executes sequentially in three waves (`FNU3a`–`FNU3c`):

- **`FNU3a` (Wave 7 — Contract `1.36`, `auth.db` v11, `claire.db` v79, `client.db` v19, Compatible Identifier Core Cutover)**:
  - `auth.db` v11 (`src/claire/store/auth_db.py`, `actor_keys.py`): rebuild `actor_keys` with `CHECK (alg IN ('rsa2048', 'ed25519', 'portable_ed25519'))`; generate `did:key:z6Mk...` (multicodec `0xed 0x01` + 32-byte Ed25519 public key in base58btc) for personal accounts (`account_id >= 1`) via `portable_did_from_public_jwk`, `ensure_portable_key`, and `import_portable_key` while keeping `SERVER_ACTOR_ACCOUNT_ID` and negative KB actors on `('rsa2048', 'ed25519')`.
  - `claire.db` v79 (`src/claire/store/db.py`, `accounts.py`): add `portable_did` (unique partial index `WHERE portable_did IS NOT NULL`), `portable_actor_path`, `portable_gateways_json`, `aliases_json`, and `moved_to_iri` on `accounts`, plus `portable_path` on `federation_objects`. Auto-ensure `portable_ed25519` and `accounts.portable_did` on active personal accounts.
  - `client.db` v19 (`src/claire/store/client_db.py`, `federation_notes.py`): add `portable_path` on `federation_notes`.
  - Contract `1.36` (`src/claire/api/federation_routes.py`, `federation_note_routes.py`): extend `ActorKey.alg` with `"portable_ed25519"`, extend `ActorRecord` (`portable_did`, `portable_actor_path`, `gateways`, `aliases`, `moved_to`), extend `NoteRecord` / `ObjectRecord` (`portable_did`, `portable_path`), and add `GET /internal/federation/v1/portable?did=...&path=...` for Compatible Identifier path lookup (including imported custom paths).
  - Canonical `ap://` and gateway guards (`src/claire/federation/portable.py`, `store/federation.py`, `store/federation_blocks.py`, `ops/edge/claire/routes.conf`): normalize Compatible Identifiers and `ap://` / `ap+ef61://` URIs cleanly across local ownership, `iri_host` gateway domain moderation, canonical `ap://` per-account `Block`, and Edge routing (`location ^~ /.well-known/apgateway/`).
  - Sidecar (`sidecar/fedify/src/`): split `portable_ed25519` DID OIP signing (`signObject`) from gateway HTTP Signature keys (`rsa2048`/`ed25519`), wire `.mapPortableActorId` / `.mapPortableOwner`, enable `portableInboxForwarding` (`maxTargets: 5`, `ttl: 30d`, `deadline: 10s`), and support `ap://` / `ap+ef61://` / Compatible Identifiers in `lookup.ts` (`verifyPortableObject`, `haveSameFe34Origin`).

- **`FNU3b` (Wave 8 — Contract `1.37`, `claire.db` v80, `client.db` v20, Hashlink Media `hl:...`)**:
  - Canonical SHA-256 multibase digests (`zQm...`, multihash prefix `0x12 0x20` + base58-btc): computed in `src/claire/federation/portable.py` (`sha256_multibase`) on profile avatar/header upload, note image upload, and async video/audio + poster completion.
  - `claire.db` v80 (`src/claire/store/db.py`, `federation_profile_media.py`): add nullable `digest_multibase` and partial index on `federation_profile_media`.
  - `client.db` v20 (`src/claire/store/client_db.py`, `federation_media_uploads.py`): add nullable `digest_multibase` and `poster_digest_multibase` with partial indexes on `federation_media_uploads`.
  - Contract `1.37` (`src/claire/api/federation_routes.py`, `federation_note_routes.py`): extend `ActorMedia` (`digest_multibase`) and `NoteAttachment` (`digest_multibase`, `poster_digest_multibase`), and add `GET`/`HEAD /internal/federation/v1/hashlink/{digest}` streaming public active-actor profile media and attached non-deleted note media/posters (`200`/`206` with `Range` support, `404` for drafts, deleted notes, inactive accounts, or invalid digests).
  - Sidecar (`sidecar/fedify/src/`): wire `builder.setHashlinkMediaDispatcher` on `/.well-known/apgateway/hl:{digestMultibase}` proxying to `/internal/federation/v1/hashlink/{digest}`, and emit `https://{gateway}/.well-known/apgateway/hl:{digest}` URLs on portable actor `icon`/`image` (`actors.ts`) and portable `Note`/`Question` attachments and posters (`notes.ts`).
- **`FNU3c` (Wave 9 — Contract `1.38`, `claire.db` v81, Portable Identity Export/Import, Fedify Collective Import, `Move` Migration, and `/account/federation` UI)**:
  - Encrypted portable identity export/import (`src/claire/federation/portable_migration.py`, `src/claire/api/accounts_routes/federation_migration.py`): PBKDF2-HMAC-SHA256 (`600,000` iterations) + AES-256-GCM passphrase-protected `"claire-portable-v1"` JSON archive (`portable_did`, `actor_path`, `gateways`, `aliases`, `encrypted_key`, profile, followers, following, notes with attachments/polls), plus raw external Fedify Collective Ed25519 import (JWK or multibase) preserving `actor_path`, `gateways`, and `aliases` with duplicate DID refusal (`409 did_already_registered`) and step-up authentication.
  - `claire.db` v81 (`src/claire/store/db.py`, `federation.py`): expand `federation_outbox.kind` with `'move'`; Contract `1.38` extends `OutboxTaskItem.kind` (`"move"` sending DID-signed `Move` using `ActorRecord.moved_to`) and handles inbound `.on(Move, ...)` after `alsoKnownAs` verification (`federation_followers` and `federation_following` migration).
  - `/account/federation` Console UI (`AGENTS.md` Console UI rules): surface DID identity badge, Compatible ID copy, gateway & `alsoKnownAs` management, passphrase export/import + Fedify Collective import, and `Move` (`movedTo`) flow with Playwright E2E coverage.

- **Explicit Owner Review Items (for `FNU3b` / `FNU3c`)**:
  - Gateway hashlink streaming endpoint (`FNU3b`) serves locally stored public actor media and attached non-deleted note media/posters (`Range`/`206`/`HEAD`) without caching remote media on the gateway host.
  - Multi-gateway `portable_gateways_json` list management supports manual origin synchronization (`PATCH /api/account/federation/portable`) while preserving the host server at `gateways[0]`.
  - Outbound `Move` (`POST /api/account/federation/portable/move`) queues `move` and `update_actor` while keeping read access and blocking conflicting re-moves (`409 already_moved`).

### `FNU4`: Language Data and Reader Translation (Contract Stays `1.39`, `client.db` v21 and v23, Implemented 2026-12-13)

- **Origin**: Owner request of 2026-12-13, with two parts. (1) When a reader reads an ActivityPub note or document in a language that is different from the preferred language of the reader, the server shows a translation at once through the API of a translation service; without the automatic translation, a button translates. DeepL is necessary, and the agent selects up to three more services. (2) A published note and a published document must have language data, so that other servers can translate them; each missing element must be added. The owner asked for the recommended direction first and for the question of a new decision after it. This unit is not one of the locked decisions `FN1`–`FN10`. It applies `FN1` (the language maps are what Fedify 2.4.6 gives: `LanguageString`), `FN2` (Lane A objects; no new guard), and `FN9`. `Translation` of FEP-22cd stays deferred (`FN8`): that FEP is for a translation that an author publishes as an object, and this unit publishes no translation. The current state is in [`../implementation/FEDERATION.md`](../implementation/FEDERATION.md) Section 40.
- **Owner instruction of 2026-12-13 (after the first report), `TO1`**: the server stores the translated content of notes and documents, so that other users reuse it, also without the translation function turned on. The parts of the implementation that the instruction does not name are decisions of the agent (`TQ10` to `TQ12` below).
- **Sources (clean room)**: W3C ActivityStreams 2.0 (Section 4.7, natural language values: `contentMap`, `summaryMap`, `nameMap`, `und`), the documentation of Fedify (MIT), the documentation site of Mastodon (the `Translation` entity: content, content warning, poll options, and media descriptions; only public posts; the key `und` for a post without a language), the FEP index (FEP-22cd, FEP-9967, FEP-1311), and the public API documentation of DeepL, Google Cloud Translation, Azure Translator, LibreTranslate, Amazon Translate, and Papago (2026-12-13). No source code of a copyleft implementation was read.

#### Data graph: the language of a text

```mermaid
flowchart LR
  subgraph AUTHOR["Author on this server"]
    COMPOSE["Composer language field<br/>User Home: Automatic, then the preferred languages<br/>/syndication: a language tag"]
    PREF["Preferred languages of the account<br/>(else the server default language)"]
    RULE["Script rule<br/>translation/scripts.py"]
    DOCLANG["documents.lang, documents.meta.lang<br/>rendition body and summary: ko"]
  end
  COMPOSE -->|"a selected tag"| NOTELANG["federation_notes.language<br/>(NULL: not known)"]
  PREF --> RULE
  RULE -->|"first language that the text can have"| NOTELANG
  DOCLANG --> OBJLANG["ObjectRecord.name_language<br/>ObjectRecord.content_language"]
  NOTELANG --> NOTEREC["NoteRecord.language"]
  subgraph SIDECAR["Fedify sidecar, Lane A"]
    BUILDNOTE["buildNote<br/>content + contentMap<br/>summary + summaryMap"]
    BUILDART["buildArticle<br/>name + nameMap, summary + summaryMap,<br/>content + contentMap"]
    READLANG["postLanguage<br/>contentMap, then summaryMap, then nameMap<br/>(und is no language)"]
  end
  NOTEREC --> BUILDNOTE
  OBJLANG --> BUILDART
  BUILDNOTE --> REMOTE["Other servers"]
  BUILDART --> REMOTE
  REMOTE -->|"Create, Update, lookup, fill"| READLANG
  READLANG --> STORED["federation_timeline_items.language<br/>federation_opinions.language"]
  STORED --> VIEW["language of each item in a view"]
  NOTELANG --> VIEW
  OBJLANG --> VIEW
  VIEW --> DECIDE["Translation decision of the reader"]
```

#### Workflow graph: one translation

```mermaid
flowchart TD
  PAGE["A page shows a post<br/>(User Home, /syndication, Silvercord)"] --> STATE["translation.js reads GET /api/translations/state<br/>(only for a viewer with an account)"]
  STATE --> WANT{"Language of the post<br/>against the preferred languages"}
  WANT -->|"the first preferred language"| NOCTRL["No control"]
  WANT -->|"a language of the list (not the first),<br/>automatic translation off or unlisted"| BUTTON["Button: Translate"]
  WANT -->|"a language outside the list, no language,<br/>or automatic translation not_first"| VISIBLE["Request when the post comes into view"]
  BUTTON -->|"click: mode manual"| POST["POST /api/translations<br/>object, part, mode"]
  VISIBLE -->|"mode auto"| POST
  POST --> SOURCE{"Stored public object?<br/>sources.object_source"}
  SOURCE -->|"no"| E404["404 not_found"]
  SOURCE -->|"yes"| DECIDE{"service.decide<br/>language + script rule + automatic translation of the account"}
  DECIDE -->|"no text, same language, reader language"| NOTR["translated: false + reason"]
  DECIDE -->|"automatic request: automatic translation off,<br/>or language not known"| KEPT{"Stored translation of the object<br/>for the target language?"}
  KEPT -->|"no"| NOTR
  KEPT -->|"yes"| CHECK
  DECIDE -->|"translate"| PLAN["service.plan<br/>the mention row stays, marks translate=no,<br/>a long body in parts"]
  PLAN --> STORED{"Stored translation of the object<br/>for the target language?<br/>client.db stored_translations"}
  STORED -->|"yes"| CHECK
  STORED -->|"no"| LIMIT{"Daily limit and rate limit of the account"}
  LIMIT -->|"over"| E429["429 daily_limit or rate_limited"]
  LIMIT -->|"ok"| CALL["One request to the service<br/>(LibreTranslate: /detect first for a text without a language)"]
  CALL -->|"error"| E502["502 translation_failed + code"]
  CALL --> STORE["Store the translation with the address of the object,<br/>and count the use of the account"]
  STORE --> CHECK{"Source language (named, detected, or stored):<br/>possible by the script rule?<br/>a language that the reader reads?"}
  CHECK -->|"not possible, or the reader reads it"| NOTR
  CHECK -->|"ok"| FIELDS["service.build_fields<br/>clean HTML, segments, plain text, title,<br/>content warning, poll options, media descriptions"]
  FIELDS --> SHOW["The page shows the translation,<br/>the service, the source language, and Show original"]
  GONE["The object goes from this server<br/>(Delete of the author, retention, purge, withdrawal)"] --> DROP["Its stored translations are deleted"]
```

#### Part A: language data on the wire (Lane A, no contract change)

| Item | Gap that was found | Change |
| :--- | :--- | :--- |
| `L1` | The content warning of a note had no language (`summary` only). | `buildNote` writes `summary` with `summaryMap` when the note has a language. |
| `L2` | **Incoming language was lost.** An object with `content` and `contentMap` (the normal form of Mastodon and of this server) gives a plain string first in Fedify, and the sidecar read only the first value: `language` was NULL for such posts. | `timeline.ts::postLanguage` reads each value: the first language tag of the content that is not `und`, then of the summary, then of the name. Posts that are stored already keep NULL: the object is not stored, and the next `Update` or fetch gives the language. |
| `L3` | The default language of a new note was the interface language (`en` or `ko`), not the first preferred language; an English note of a Korean account got `ko`. | A new note without a selected language gets the first preferred language that its text can have by the script rule. When the rule excludes each preferred language, the note has no language (no `contentMap`), and a reader finds the language. An edit keeps the language. |
| `L4` | The composer of User Home had a fixed list `ko`, `en` and always sent `ko` first. | The list is "Automatic" (no language in the request, rule `L3`) and the preferred languages of the account. |
| `L5` | The cards of an own `Article` gave `language: null`, thus a reader could not get a decision for them. | The cards give the content language of the object (`published_text_languages`, the rule of the object path). |

Not changed, with the reason: a poll option and a media description get no `nameMap` (no convention is documented, and a vote names an option by its `name`); the actor profile gets no language map (the request names notes and documents); `Translation` of FEP-22cd (`FN8`).

#### Part B: reader translation

- **Services** (`src/claire/translation/providers.py`): `deepl` (API v2, header key; a key that ends with `:fx` uses the free host), `google` (Cloud Translation Basic v2, API key; Advanced v3 accepts no API key), `azure` (Translator, API version `2026-06-06`, key and optional region), and `libretranslate` (a server of the administrator; an open, self-hosted service). Each one takes HTML and several texts in one request. Not selected: Amazon Translate (Signature Version 4, one text of 10,000 bytes for each request, HTML only as a document) and Papago (two-part credential, 13 languages, one text of 5,000 characters for each request).
- **Settings of the server** (`src/claire/store/translation_settings.py`, console section `/admin/translation`): one service for the server, its key (encrypted, never in an answer), the address of a LibreTranslate server, the Azure region, the daily characters of an account, a test, and the use numbers. No environment variable. A change applies at once.
- **Setting of the account** (`client.db` `translation_account_settings`, card "Translation" on `/account/profile`): the automatic translation tells when the server sends a request to the service without the button: `off` (never; the default), `unlisted` (for a language that is not in the preferred languages), or `not_first` (for each language that is not the first preferred language). The target language is the first preferred language.
- **Source of the text** (`src/claire/translation/sources.py`): the server translates only a stored public object that the request names by its address: a note or a published document of this server (the card: title and abstract; the part `body`: the title, the summary, and the compiled body of the page of the document), or a stored public post of another server. The request has no text. Thus the service gets only text that is public on the network (`RD11`), and an account cannot use the service of the server for other text.
- **Decision** (`src/claire/translation/service.py::decide`) and the **script rule** (`src/claire/translation/scripts.py`): the rule gives only the fact "this text cannot be in language X" from the writing system (a text in kana is not Korean and not English). It never gives a language. A language of an object that its text cannot have is a wrong label, and the service then detects the language.
- **Stored translations (`TO1`) and limits** (`src/claire/store/translations.py`, `client.db` v21 and v23): `stored_translations` has one translation for one object (its address and its part) and one target language, with the hash of the source texts, the service, and the source language; it has no source text and no account. The server keeps a translation while its object is on this server: it has no time limit, and a change of the service does not delete it. Each reader with that target language gets it without a request to a service and without a count. A reader without the automatic translation gets it too: the page asks for each post in a language outside the preferred languages when the post comes into view, and the server answers such a reader only from the stored translations. After an edit of the object the hash is different, and the next translation replaces the stored one. The stored translations of an object go with the object: at the `Delete` of its author, at the delete of an own note, and in the daily cleanup after the retention run (a post without a timeline item or an opinion; an object of this server that is withdrawn or not public). `translation_usage` has the requests and characters of an account for each UTC day. A new request is refused over the daily characters of the account or over 60 requests in 60 seconds.
- **Pages** (`src/bible/static/js/translation.js`): one module for User Home, `/syndication`, and the Silvercord pages. It shows the button, starts the automatic request when a post comes into view (3 at a time), and switches between the translation and the original. The translated HTML of a service is cleaned on the server before a page gets it. A page asks for the translation state only for a viewer with an account, thus a visitor sends no request.

#### Decisions of the agent (not owner decisions; each one is a question for the owner)

| # | Decision in the code | Other option |
| :--- | :--- | :--- |
| `TQ1` | The three more services are Google Cloud Translation Basic, Azure Translator, and LibreTranslate. | Papago (strong for Korean) or Amazon Translate in place of one of them. |
| `TQ2` | One service and one key for the server; the administrator pays. | Each account can also store an own key. |
| `TQ3` | The automatic translation of an account is off until the person selects it. | On for each account when the server has a service. |
| `TQ4` | Each preferred list has English (decision `P4` of the preferred languages). Thus `unlisted` does not translate English, and `not_first` is the selection for a reader that wants English translated too. | A separate list "languages that I read" for the translation. |
| `TQ5` | A post without a language starts an automatic request only when the script rule tells that the text is in no language that the reader reads. A Latin-script post without a language (it can be English) gets the button only. | Always let the service detect the language (more requests), or never (the button only). |
| `TQ6` | Only a signed-in account gets a translation. | A visitor without an account gets it too (cost for the server). |
| `TQ7` | A document body is translated only for a published document of a public knowledge base (the ActivityPub object). | Also a document that only its owner reads. |
| `TQ8` | A new note whose text can be in no preferred language of the author is published without a language. | The first preferred language as before (a wrong label is then possible). |
| `TQ9` | 100,000 characters for each account and UTC day (the administrator changes it; 0 is no limit). | Other numbers. |
| `TQ10` (to `TO1`) | For a reader without the automatic translation, a stored translation shows alone only for a post in a language outside the preferred languages (as `unlisted`). A stored translation of a post in a language of the list (English) comes with the button, without a request to the service. | Show each stored translation alone, also for a language of the list. |
| `TQ11` (to `TO1`) | A stored translation has no time limit and stays after a change of the service. It goes only with its object (delete, retention, purge, withdrawal), and an edit of the object makes it unused. | A time limit, or a new translation after a change of the service. |
| `TQ12` (to `TO1`) | Only a signed-in account gets a stored translation, and only while the server has a translation service selected. | Also a visitor without an account (no cost for a stored translation), and also after the administrator selects "no translation". |

- **Not done, and known limits**: a body of a rendition of another Claire server (`remote_renditions`) has no translation and its item has no language; a post with a wrong language label that is the first preferred language of the reader shows no control; a service that does not support the target language gives the error `rejected` (the list of languages of a service is not read); only LibreTranslate was observed live (version 1.10.0, local container); the requests to DeepL, Google, and Azure agree with their documentation and are tested with a recorded shape only; LibreTranslate documents no "do not translate" mark, but version 1.10.0 obeys `translate="no"` (measured). With that local LibreTranslate server, the path was observed in a browser from the service selection on `/admin/translation` to the automatic translation of Japanese notes on User Home and on a Silvercord note page (2026-12-13).
- **Verification**: `deno task check`, `deno task test`, `.venv/bin/pytest tests/test_translation.py tests/test_e2e_federation_outbound.py tests/test_user_home_threads.py tests/test_post_interactions.py tests/test_federation_opinions.py tests/test_route_surface_contract.py tests/test_api_security.py tests/test_console_ui_contract.py tests/test_i18n_catalog.py`, and `e2e/translation_stream.spec.js`, `e2e/translation_silvercord.spec.js`.

### `FNU5`: Sign-In of Client Applications — Mastodon-Compatible Client API (Contract Stays `1.39`, `claire.db` v84, `client.db` v22, Implemented 2026-12-13)

- **Origin**: Owner request of 2026-12-13: a person must be able to sign in to the ActivityPub account of Claire Bible with the Flare application (`https://github.com/flaresocialapp/Flare`); the work must consider compatibility with the functions that Fedify gives; the agent designs and implements by its recommendation, draws the data graph and the workflow graph for quality control, and reports at the end so that the owner can decide. This unit is not one of the locked decisions `FN1`–`FN10`. It applies `FN1` (no own ActivityPub behaviour), `FN2` (each federation effect goes through Lane A), `FN8` (ActivityPub C2S stays deferred), and `FN9` to that request. Each choice of this unit is a decision of the agent (table `FQ1`–`FQ16` below) until the owner decides. The current state is in [`../implementation/FEDERATION.md`](../implementation/FEDERATION.md) Section 41.
- **What Flare needs (observed)**: Flare has no ActivityPub client-to-server function. For a fediverse server it speaks the client API of Mastodon or the API of Misskey. The requests of the released desktop build 1.8.0 were recorded in a sandbox against a recording server (2026-12-13; method and evidence in `FEDERATION.md` Section 41.1). Thus the sign-in of Flare needs the OAuth endpoints and the client API of Mastodon on this server.
- **Sources (clean room)**: the documentation site of the Mastodon API (`docs.joinmastodon.org`: OAuth, scopes, the entities `Application`, `Token`, `Account`, `CredentialAccount`, `Status`, `MediaAttachment`, `Poll`, `Relationship`, `Notification`, `Marker`, `Instance`, `V1::Instance`, `Context`, `Search`, and the methods of these routes), the documentation of Fedify (MIT), RFC 6749, RFC 7636, RFC 8252 (Section 7.1, own schemes of native applications), RFC 8707, RFC 9207, and the network requests of the released Flare binary. Flare and Mastodon are AGPL-3.0: no source code of them, and of no other copyleft implementation, was read.

#### What Fedify 2.4.6 gives for this request

| Need of a client application | Fedify 2.4.6 | This unit |
| :--- | :--- | :--- |
| Server detection | `setNodeInfoDispatcher` (NodeInfo 2.1; `software.name` must match `^[a-z0-9-]+$`) | No change: the sidecar answers `/.well-known/nodeinfo` and `/nodeinfo/2.1` with the software `claire-bible`. The detection of the client API is `GET /api/v2/instance` and `GET /api/v1/instance` of Claire. |
| Account lookup by handle | WebFinger, `ctx.lookupObject` | Used as it is: a search for one handle or one address goes through the fediverse lookup of `FNU1a` (the sidecar). |
| Sign-in (OAuth 2.0) | Nothing. Fedify has no authorization endpoint, no token endpoint, and no client registration; an application gives its own check in `.authorize(...)`. | The OAuth server of Claire (`BO2`) gets a second API family. No second server. |
| Mastodon client API (`/api/v1/*`, `/api/v2/*`) | Nothing. | An adapter in Claire (Python) over the stores and the route functions of the federation client. |
| ActivityPub C2S (`setOutboxListeners` since 2.2, `setInboxDispatcher`, `setMediaUploader` since 2.4) | Given, with the check of the application in `.authorize(...)` | Not used: Flare does not speak C2S, and `FN8` defers C2S. When C2S comes, its `.authorize(...)` can check a token of this OAuth server through the internal API (`FK2`); the OAuth work of this unit (applications with an own redirect scheme, an audience for each API) is the part that C2S needs too. |
| Delivery of a post, a like, a boost, a follow | `ctx.sendActivity`, queues, signatures | Used as it is: this unit makes only the tasks of the client outbox that exist; the sidecar sends them (Lane A). |

#### Data graph: sign-in data and the data of one answer

```mermaid
flowchart LR
  subgraph APP["Client application (Flare)"]
    REG["POST /api/v1/apps"]
    AUTHZ["GET /oauth/authorize<br/>(browser of the person)"]
    TOK["POST /oauth/token"]
    CALLS["/api/v1/*, /api/v2/*<br/>Authorization: Bearer"]
  end
  subgraph CLAIRE["claire.db"]
    OC["oauth_clients<br/>api = mastodon, scopes, website,<br/>redirect_uris, digest of the secret"]
    PEND["oauth_pending_requests<br/>(a person without a session signs in first)"]
    CODE["oauth_codes<br/>resource = {origin}/api/mastodon,<br/>scope names of the API,<br/>code_challenge: empty or S256"]
    TOKEN["oauth_tokens<br/>digest of the token, resource, scope,<br/>no end time, no refresh token"]
    ACC["accounts, federation_followers,<br/>federation_objects, federation_profile_media"]
  end
  subgraph CLIENT["client.db"]
    ITEMS["federation_timeline_items<br/>(status id = item id)"]
    NOTES["federation_notes, federation_media_uploads,<br/>federation_poll_votes"]
    FOLLOW["federation_following"]
    OUTBOX["federation_client_outbox<br/>(tasks for the sidecar)"]
    ACTORS["mastodon_api_actors<br/>(account id = number of an actor address)"]
    MARK["mastodon_api_markers"]
  end
  REG --> OC
  AUTHZ --> PEND --> CODE
  AUTHZ --> CODE
  OC -.->|"registered scopes and addresses"| CODE
  TOK -->|"one use"| CODE
  TOK --> TOKEN
  CALLS -->|"audience, account state, scope"| TOKEN
  CALLS -->|"read: entities.Builder"| ITEMS
  CALLS --> NOTES
  CALLS --> FOLLOW
  CALLS --> ACC
  CALLS --> ACTORS
  CALLS --> MARK
  CALLS -->|"change: the route functions of the pages"| ROUTES["/api/federation/notes, /timeline/{id}/favourite,<br/>/boost, /vote, /context, /following, /media, /lookup"]
  ROUTES --> ITEMS
  ROUTES --> NOTES
  ROUTES --> FOLLOW
  ROUTES --> OUTBOX
  OUTBOX --> SIDECAR["Fedify sidecar, Lane A<br/>Create, Update, Delete, Like, Announce,<br/>Follow, Undo, vote, lookup, thread fetch"]
  SIDECAR <--> REMOTE["Other servers"]
  SIDECAR -->|"timeline-events, context-objects"| ITEMS
  NODEINFO["Fedify NodeInfo 2.1<br/>software claire-bible"] -.->|"server detection"| APP
  MCP["MCP clients<br/>resource = {origin}/mcp"] -.->|"other audience: no token is valid for both"| TOKEN
```

#### Workflow graph: one sign-in

```mermaid
sequenceDiagram
  participant F as Flare
  participant B as Browser of the person
  participant S as Fedify sidecar
  participant C as Claire (oauth.py, mastodon_api)
  F->>S: GET /.well-known/nodeinfo, then the NodeInfo document
  F->>C: GET /api/v2/instance, GET /api/v1/instance
  F->>C: POST /api/v1/apps (client_name, redirect_uris = flare://..., scopes)
  C-->>F: client_id, client_secret (stored as a digest)
  F->>B: open /oauth/authorize?client_id&response_type=code&redirect_uri&scope
  B->>C: GET /oauth/authorize
  alt the browser has no session
    C-->>B: 303 /login?tx=... (password, or an IdP of /admin/idp)
    B->>C: sign in, then GET /oauth/authorize?tx=...
  end
  C-->>B: consent page: application, account, scopes, "no access to the knowledge bases"
  B->>C: POST /oauth/authorize (approve, same origin)
  C-->>B: 302 flare://Callback/SignIn/Mastodon?code=...&iss=...
  B->>F: the operating system gives the address to Flare
  F->>C: POST /oauth/token (client_id, client_secret, redirect_uri, code)
  C-->>F: access_token (audience {origin}/api/mastodon, the granted scope)
  F->>C: GET /api/v1/accounts/verify_credentials (Bearer)
  F->>C: GET /api/v1/timelines/home, /api/v1/notifications, ...
```

#### Workflow graph: one request of the client API

```mermaid
flowchart TD
  REQ["Request with Authorization: Bearer"] --> TOKEN{"Token of the audience<br/>{origin}/api/mastodon,<br/>not revoked?"}
  TOKEN -->|"no (also: an MCP token, a session cookie)"| E401["401 {error}"]
  TOKEN -->|"yes"| ACCT{"Account accepts credentials?"}
  ACCT -->|"no"| E401
  ACCT -->|"yes"| SCOPE{"Token has the scope<br/>of the route?"}
  SCOPE -->|"no"| E403["403 {error}"]
  SCOPE -->|"yes"| KIND{"Read or change?"}
  KIND -->|"read"| BUILD["entities.Builder<br/>stored items, notes, follows, accounts<br/>cleaned HTML, media proxy addresses"]
  KIND -->|"change"| CALL["The route function of Claire that the pages use,<br/>as the owner of the account of the token"]
  CALL --> RULES{"Rules of Claire<br/>(actor state, moderation rules, limits, RD11)"}
  RULES -->|"refused"| EERR["The status and the error code of Claire"]
  RULES -->|"ok"| TASK["Row and task in one transaction of client.db"]
  TASK --> SIDE["Sidecar sends the activity (Lane A)"]
  TASK --> BUILD
  BUILD --> OUT["Entity of the Mastodon API"]
```

#### Part A: the OAuth server gets a second API family (`src/claire/api/oauth.py`, `claire.db` v84)

| Item | Change |
| :--- | :--- |
| `A1` | `oauth_clients` gets `api` (`mcp` for each row that exists, `mastodon` for an application), `website`, and `scopes`. `POST /api/v1/apps` registers an application (public, 60 registrations in 60 seconds for a client address, as `/oauth/register`). The secret is stored as a digest (`BO3`). |
| `A2` | The audience of a token of this API is `{origin}/api/mastodon` (an identifier, not a route). The audience of an MCP token stays `{origin}/mcp`. The API family of a `client_id` fixes the audience: an application cannot ask for the MCP resource, and the device flow and the refresh grant refuse an application. A code gives a token only to a client of its own family. |
| `A3` | An application can register an address with an own scheme (RFC 8252 Section 7.1; Flare: `flare://Callback/SignIn/Mastodon`) and `urn:ietf:wg:oauth:2.0:oob` (the page shows the code). The match is exact. A list of known schemes that a browser or an operating system handles itself is refused; the list cannot be complete, so the consent page shows the full redirect address, and the browser asks the person before it opens another program. An MCP client keeps its rule (`https` and loopback `http` only). The consent answer adds the scheme to the CSP `form-action` of that one answer. |
| `A4` | PKCE is optional for an application (Flare sends no challenge). A request with a challenge must use `S256`, and its token request needs the verifier. An MCP client must use PKCE, as before. |
| `A5` | The scopes are the scope names of the Mastodon API (`read`, `write`, `follow`, `push`, `profile`, `read:*`, `write:*`; no `admin:*`), stored as they are. A request must stay inside the scopes that the application registered. Each route names the scope that it needs. |
| `A6` | The token has no end time and no refresh token; the answer is the documented `Token` entity. It ends by `POST /oauth/revoke`, by a revocation on `/account/mcp` (the list shows the application, its scope, and its audience), or with the account (`XD3`). |
| `A7` | An account without a USERNAME is not an actor: it gets no code for an application (403 on the consent step). |

#### Part B: the client API (`src/claire/api/mastodon_api/`, `client.db` v22)

- **Routes**: `src/claire/api/mastodon_api/routes.py::ROUTE_KEYS` is the list. Server data (`/api/v2/instance`, `/api/v1/instance`), application (`/api/v1/apps`, `/api/v1/apps/verify_credentials`), accounts (`verify_credentials`, by number, `statuses`, `relationships`, `lookup`, `followers`, `following`, `follow`, `unfollow`), timelines (`home`, `bookmarks`, `favourites`), statuses (read, thread, new, edit, delete, favourite, boost, bookmark, poll and vote), notifications, markers, media upload, search, preferences, and the lists that are empty for each account of this server.
- **Token check in the handler**: the routes are `public` in `ROUTE_POLICY`, because a refusal must have the form of this API (401 or 403 with `{"error"}`), not the 404 that hides a Claire route. `security._validate_oauth_token` checks the MCP audience, thus a token of this API is no credential on any other route.
- **One code path for a change** (`_internal`): a route that changes data calls the route function of Claire that the pages use, as the owner of the account of the token. The rules (actor state, moderation rules, limits, `RD11`), the rows, and the tasks for the sidecar are those of the pages; `RD30` holds (no path for an account of this server only).
- **Identifiers**: a status `id` is the ID of the timeline item of the caller. An item that a boost brought is a status of the announcer with the post in `reblog`; the post in `reblog` has the item ID plus 2^62, so that a client application stores two entities. The boost of the caller itself has the item ID plus 2^61. An account `id` is a number of `mastodon_api_actors` (`client.db` v22): Claire has no table of the actors of other servers, and the API needs a number in a path. A number is valid only for the account that got it, so that the numbers do not show which actors another account sees.
- **Content**: the HTML of a post is cleaned on the server (`usercontent.sanitize_remote_html`). A media file of another server has the address of the media proxy of the caller (`FEDERATION.md` Section 21). An `Article` shows its title, its abstract, and its link in `content`.

#### Decisions of the agent (not owner decisions; each one is a question for the owner)

| # | Decision in the code | Other option |
| :--- | :--- | :--- |
| `FQ1` | Flare gets the client API of Mastodon in Claire (Python). ActivityPub C2S of Fedify stays deferred (`FN8`). | No support for Flare until a client application speaks C2S. |
| `FQ2` | A token of this API has no end time and no refresh token (the documented behaviour of the API; Flare sends no refresh request). This is different from `BO3` (1 hour and a refresh token), which stays for MCP. | An end after a time without use (for example 90 days): the person then signs in again in the application. |
| `FQ3` | PKCE is optional for an application of this API. | PKCE for each client: Flare 1.8.0 then cannot sign in. |
| `FQ4` | An application can register an address with an own scheme and the `oob` address. | `https` and loopback only: Flare then cannot sign in. |
| `FQ5` | Each program can register an application without a sign-in (the behaviour of the API, and of `/oauth/register`). A token needs the consent of a signed-in person. | A list of permitted applications that the administrator keeps. |
| `FQ6` | `version` of the server data is `4.3.0 (compatible; claire-bible {version})`: the documented shapes of these routes are those of Mastodon 4.3. NodeInfo keeps `claire-bible`. | Another version text; or `mastodon` as the NodeInfo software name (not true). |
| `FQ7` | A status request with a visibility other than `public` is refused with 422 (`RD11`: a note of this server is public). | Publish it as public (a text for a small audience then becomes public). |
| `FQ8` | `GET /api/v1/timelines/public` does not exist: Claire has no stream of all accounts of the server. The "Local" tab of Flare shows an error. | A stream of the public notes of the accounts with a public profile. |
| `FQ9` | The notifications are the mentions and the replies that the account got (the items with `mention` = 1). A like, a boost, and a new follower are not in the list. | Add them from `federation_object_reactions` and `federation_followers` (they have the actor address only, no profile). |
| `FQ10` | An author of another server has the neutral avatar of this server: a timeline item stores the name and the handle of its author only (`TimelineActor`). | Add the icon to `TimelineActor` (a contract change, the sidecar, and the media proxy). |
| `FQ11` | A search text that is one full handle or one `https` address starts the fediverse lookup, also without `resolve=true` (Flare sends no `resolve`). Another text finds only the accounts of this server with a public profile. | Lookup only with `resolve=true`: Flare then finds no account of another server. |
| `FQ12` | A new grant of an application makes no notification. The grant is in the list of `/account/mcp`. | A notification of the kind of `agent_write_grant`, and an own list for applications. |
| `FQ13` | The read position of a client application (`markers`) is stored in `client.db`. | No marker routes. |
| `FQ14` | The read of a thread asks for the thread fetch of the item, as the thread view of a page does. | A read that never makes a task. |
| `FQ15` | The CORS policy does not change: a client application in a browser (another origin) cannot use this API. A native application sends no `Origin`. | Open CORS for these routes. |
| `FQ16` | The server data name `wss://{host}` as the streaming address, the documented place of one; Claire has no streaming route, and a connection gets 404. | Add a streaming route; or give an empty text (an application with a strict reader can then fail). |

- **Disposition and progress on `FQ7`, `FQ9`, `FQ10` (`FNU6` / `FNU7`)**: `FQ7` was amended in `FNU6` (`private` -> `followers`, `direct` -> `direct`) and completed in `FNU7` to map `unlisted` -> `unlisted` while continuing to exclude/refuse `kb`. `FQ9` was completed in `FNU7` by expanding `GET /api/v1/notifications` from mentions-only to `mention`, `favourite`, `reblog`, and `follow` with monotonic cursor IDs. `FQ10` was completed in `FNU6`/`FNU7` via `federation_remote_actors` (`client.db` v24 + `gateways_json` in v26) and proxied remote avatars/headers on timeline, notification, block, and conversation entities.
- **Not done, and known limits**: no streaming; no push (`push` is a scope name without a route); no lists, filters, mutes, or scheduled posts through this API; `GET /api/v1/accounts/{id}/statuses` gives one page (newest items of that author that the caller has, or pinned own notes with `?pinned=true`); the `followers` and `following` lists exist for the own account only; the counters of a post of another server are 0; the creation time of an actor of another server is the Unix epoch; a media address of another server is valid for one hour (the media token); the idempotency keys and the registration limit are in the memory of one process. (`FNU7` added `unlisted`, `PATCH /api/v1/accounts/update_credentials`, `/api/v1/conversations*`, expanded `/api/v1/notifications`, `/api/v1/statuses/{id}/{pin,unpin}`, `?pinned=true`, `/api/v1/accounts/{id}/{block,unblock}`, and `/api/v1/blocks`.)
- **Verification**: `.venv/bin/pytest tests/test_mastodon_api.py tests/test_builtin_oauth21.py tests/test_oauth_flow.py tests/test_oauth_cimd.py tests/test_token_oauth_mcp_isolation.py tests/test_route_surface_contract.py tests/test_api_security.py tests/test_schema_v83_client_judgement_requests.py tests/test_client_db.py`, the browser test `e2e/mastodon_api_sign_in.spec.js`, and the live run with the released Flare 1.8.0 binary against two servers of the development network (`FEDERATION.md` Section 41.9: sign-in, home timeline, a like that the other server got, a post, a mention as a notification, a search by handle, and a profile).
- **Quality steps of this unit**: the observation of the real application before the design (no source code), the data graph and the workflow graphs above, tests at the interfaces, the browser test (it found that the consent form sent a PKCE method without a challenge), one independent review of the change (it found no critical or high defect; its medium and low findings are fixed: a query parameter name was cut, so `?visibility=direct` did not stop a post; the account numbers were the same for all accounts; the deny form of a narrow scope; the ID of an own boost; a time outside the calendar; the audience of a token request; two 500 answers; the `prev` link of the favourites; the write-grant step of the agent guide), and the live run.

### FNU6: Syndication Non-Public Audience & FEP-22cd Translations (Implemented 2026-12-16)

- **Origin and Scope**: Locked owner decisions (2026-12-16) extending Claire Bible with non-public note audiences (`followers`, `direct`, and designated shared KB `kb`) and FEP-22cd multilingual translation publication and ingestion. Targets Internal Federation Contract `1.41`, `claire.db` v92, and `client.db` v25. Amends `FN8` (FEP-22cd `Translation` deferral) and `FN9` (`RD11` public-only scope and `RD16` non-public auto-reply).

#### Locked Owner Decisions (2026-12-16)

1. **Decision 1 (Option A — Coalesced Lane A + On-Demand Lane B FEP-22cd Publication)**: Lane A (`Article` and public `Note`/`Question`) exposes stored `source_hash`-valid translations on `GET` and triggers a 60s coalesced `Update` activity (`lease_until` delay `now + 60.0`) when a new translation is stored for a public document or note. Lane B (`claire:RenditionBody` at `/ap/objects/{id}/body`) exposes `inLanguage` plus a FEP-22cd `translations` manifest and serves `/ap/objects/{id}/body/translations/{lang}` (`claire:RenditionBodyTranslation`) for on-demand probing by signed server actors. Publishing paths make zero outbound translation API calls.
2. **Decision 2 (Option B — Local + Cross-Server Designated Shared KB Authoring)**: Designated Shared KB (`visibility="kb"`) supports both local shared KB authoring (local active `kb_memberships` and active `kf_grants`, refusing `@mention` of non-members on local KBs with `422 non_member_mention`) and cross-server remote collaborator authoring via `/ap/kb/{number}/inbox` with HTTP Signature and OIP (`verifyPortableObject`) verification plus KB `#main-key` relay fanout (`POST /internal/federation/v1/kb-inbox-events`, deduplicated in sidecar KV per `(kb_number, activity_id)`) to remote `kf_grants` collaborators.
3. **Decision 3 (Syndication-Only Frontend Boundary + Mastodon/Flare Visibility Mapping)**: "Syndication-only" applies to Claire Bible's frontend: User Home (`/@username`), `/tags/{tag}`, Silvercord permalinks and opinions, and public ActivityPub collections remain strictly `public`-only. The backend Mastodon/Flare client API maps `public` <-> `public`, `followers` <-> `private`, and `direct` <-> `direct`, explicitly refuses `unlisted` with `422`, and excludes `kb` from all Flare read and write endpoints.
4. **Decision 4 (Option A — Non-Public Isolation & Auto-Reply Retirement)**: Non-public notes (`direct`, `followers`, `kb`) never publish FEP-22cd translations, use account-isolated `private_translations` with manual-click-only translation (no automatic translation), exclude media from `hl:` hashlink (`404` on `/internal/federation/v1/hashlink/{digest}`) while serving authorized `/media/federation/{media_id}` with `Cache-Control: private, no-store`, and retire `federation.auto_reply.text` (`_private_notices` / `auto_reply`) for accepted non-public posts (silent drop only for unauthorized or blocked senders).

#### FEP-22cd Priority Order

1. **Priority 1 — Claire Bible documents**: Publish Lane A `Article` `nameMap`/`contentMap` plus `fep-22cd:translations`, publish Lane B `claire:RenditionBody` `inLanguage` plus `translations` manifest and `/ap/objects/{id}/body/translations/{lang}`, and reuse `part="body"` translations at zero cost for `part="post"` summaries and titles on remote rendition ingest.
2. **Priority 2 — Claire Bible notes**: Publish `contentMap`/`summaryMap` plus `fep-22cd:translations` for public `Note` and `Question` objects, including poll option `oneOf`/`anyOf` `nameMap` and attachment `nameMap` alt text when already translated in `stored_translations`.
3. **Priority 3 — Other ActivityPub servers**: Parse plain `content`/`summary`/`name` fallback, `contentMap`/`summaryMap`/`nameMap` (`langmap`), and `fep-22cd:translations` into `remote_object_translations`, enforcing DoS caps of at most 16 languages per object and 64 KiB per `content_html`.

#### Data Graph: Audience Visibility, KB Relay, and Translation Isolation

```mermaid
flowchart LR
  subgraph AUTHOR["Authoring (Claire / Flare)"]
    SYND["/syndication Compose (public, followers, direct, kb)"]
    FLARE["Mastodon / Flare API (public, private->followers, direct; no kb)"]
    KBDB["claire.db: kb_memberships, kf_grants, kf_received_grants"]
  end
  subgraph CLIENTDB["client.db v25"]
    NOTES["federation_notes (visibility, target_kb_id, target_kb_iri, direct_recipients_json)"]
    ITEMS["federation_timeline_items (visibility, target_kb_iri, direct_recipients_json)"]
    PUBTR["stored_translations (public only, source_updated_at)"]
    PRIVTR["private_translations (account_id-scoped, manual only)"]
    REMTR["remote_object_translations (fep22cd / langmap)"]
  end
  subgraph SIDECAR["Fedify Sidecar (Lane A & Lane B)"]
    LANEA["Lane A Objects & Notes (to/cc/audience; NO bto/bcc; public FEP-22cd)"]
    KBINBOX["/ap/kb/{number}/inbox (HTTP Sig + OIP verify, #main-key relay)"]
    LANEB["Lane B /ap/objects/{id}/body (inLanguage, translations, /body/translations/{lang})"]
  end
  SYND --> NOTES
  FLARE --> NOTES
  KBDB -->|"local + remote grants"| NOTES
  NOTES --> LANEA
  LANEA -->|"public only + public FEP-22cd"| REMOTE["Remote AP Servers"]
  LANEA -->|"non-public (followers, direct, kb)"| REMOTE
  REMOTE -->|"non-public / kb"| KBINBOX
  KBINBOX -->|"kb-inbox-events + relay"| ITEMS
  REMOTE -->|"Create / Update / langmap / FEP-22cd"| ITEMS
  REMOTE -->|"FEP-22cd / langmap (<=16 langs, <=64KiB)"| REMTR
  PUBTR -->|"public only, 0 API calls"| LANEA
  PUBTR -->|"public only, inLanguage + manifest"| LANEB
  ITEMS -->|"non-public manual click only"| PRIVTR
```

#### Workflow Graph: Authorization, KB Relay, and Coalesced FEP-22cd Updates

```mermaid
flowchart TD
  REQ["Inbound GET /ap/objects/{id} or /.well-known/apgateway/{did}/ap/objects/{id}"] --> PUBCHECK{"Public Article or visibility=public?"}
  PUBCHECK -->|"yes"| SERVE_PUB["Return object + stored FEP-22cd translations"]
  PUBCHECK -->|"no"| SIGCHECK{"Signed HTTP request (getSignedKeyOwner)?"}
  SIGCHECK -->|"no"| R401["401 Unauthorized (onNotAcceptable -> 406, no 303)"]
  SIGCHECK -->|"yes"| AUTHZ{"isSignedByAudience AND authorize-object?"}
  AUTHZ -->|"denied"| R404["404 Stealth-Deny (Cache-Control: private, no-store; Vary: Accept, Signature)"]
  AUTHZ -->|"allowed"| R200["200 Object without FEP-22cd (Cache-Control: private, no-store)"]

  KBIN["Inbound POST /ap/kb/{number}/inbox"] --> DIGEST["Verify RFC 9421 content-digest + HTTP Sig + OIP"]
  DIGEST --> KBAPI["POST /internal/federation/v1/kb-inbox-events"]
  KBAPI -->|"accepted"| FANOUT["Write local kb_memberships timelines + #main-key relay to remote kf_grants"]
  KBAPI -->|"unauthorized or blocked"| DROP["Silent drop (no auto_reply)"]

  TRANS["Reader stores new public translation (stored_translations)"] --> COALESCE["Enqueue Update with 60s lease_until coalesce"]
  COALESCE -->|"after 60s"| SENDUPD["Lane A Update with source_hash-valid LanguageString + Translation[]"]
  READ_BODY["Remote Claire server probes Lane B /body"] -->|"if translations manifest has lang"| PROBE["Signed GET /ap/objects/{id}/body/translations/{lang} -> reuse part=post"]
```

#### Contract `1.41` and Schema Summary (`claire.db` v92, `client.db` v25)

- **Internal Contract `1.41`**: Adds `PublishedTranslation` and `ReceivedTranslation`; extends `NoteRecord` (`visibility`, `target_kb_iri`, `direct_recipients`, `kb_recipients`, `kb_relay_inbox`, `translations`), `ObjectRecord` (`translations`), `TimelineObject` (`visibility`, `target_kb_iri`, `direct_recipients`, `translations`), and `TimelineEventRequest` (`relayed_by_kb_iri`); adds `POST /internal/federation/v1/authorize-object`, `POST /internal/federation/v1/kb-inbox-events`, `GET /internal/federation/v1/objects/{id}/body/translations/{lang}?signer=...`, and sidecar `GET /internal/remote-body-translation?body_iri=...&lang=...`.
- **`claire.db` v92**: Adds `language` and `translations_manifest_json` to `remote_renditions` and creates `remote_rendition_translations` (with `AFTER DELETE` cleanup trigger and `body_hash`-change invalidation). Public documents schedule 60s coalesced `Update` broadcasts via `federation_outbox.lease_until` when new `stored_translations` arrive.
- **`client.db` v25**: Adds `visibility`, `target_kb_id`, `target_kb_iri`, and `direct_recipients_json` to `federation_notes` and `federation_timeline_items` (with `(account_id, visibility, id DESC)` and `(account_id, target_kb_iri, id DESC)` indexes); public notes schedule 60s coalesced `update_note` broadcasts via `federation_client_outbox.lease_until`; adds `stored_translations.source_updated_at`; creates `private_translations` and `remote_object_translations`.

#### 14 Leakage Vectors to Seal

1. **Anonymous AP & Gateway Object Fetch**: Replace `.authorize(() => true)` on `ASObject` and `QuoteAuthorization` with per-request audience authorization (`getSignedKeyOwner`, `isSignedByAudience`, `POST /internal/federation/v1/authorize-object`); return `401` if unsigned, `404` stealth-deny with `Cache-Control: private, no-store` and `Vary: Accept, Signature` if forbidden, and `406` in `onNotAcceptable` when no permalink exists (no `303` redirect).
2. **Public Actor Collections**: Filter `/ap/actors/{id}/outbox`, `/featured`, and `/featured-tags` strictly to `visibility='public'`.
3. **Public Object Collections & Quote Objects**: Restrict `/ap/objects/{id}/replies`, `/likes`, `/shares`, and `quoted_object` to `visibility='public'` and forbid quoting non-public items (`422`).
4. **Wire Addressing (`bto`/`bcc`) & Outbound Actions**: Never emit `bto` or `bcc` on wire activities or objects; forbid boosting (`Announce`, `403`) non-public items; restrict non-public poll votes strictly to the poll author (`preferSharedInbox: false`).
5. **User Home Profile, Timeline, Thread, & Parent Resolution**: Filter `user_home.py` (`_note_stats`, `_local_reply_entries`, `_resolve_parent_post` for both `federation_notes` and `federation_timeline_items`, `build_user_home_timeline`, `_resolve_own_post`) to `visibility='public'` so a public reply never exposes a non-public parent.
6. **Public Hashtag Pages (`/tags/{tag}`)**: Filter `federation_notes` queries in `server.py` to `visibility='public'`.
7. **Silvercord Note Permalinks (`/silvercord/{token}`)**: Refuse permalink creation (`permalinks.ensure_note_token`) and rendering (`_note_item_page` -> `404`) for non-public notes.
8. **Silvercord Opinions & Opinion Delivery**: Exclude non-public items from public opinions (`opinions.py`, `_record_delivered_opinions`, `opinion_actions.py`, `post_interactions.py`, and `/opinions` routes).
9. **Reply Forwarding (`FN7c`)**: Only execute `_timeline_reply_forwards` and sidecar `#forwardReply` when both the reply and its parent are `visibility='public'`.
10. **Hashlink Media (`hl:` / `setHashlinkMediaDispatcher`)**: Return `404` on `/internal/federation/v1/hashlink/{digest}` for non-public note media and omit `hl:` URLs from non-public notes.
11. **Media Proxy (`/media/federation/{media_id}`)**: Require an authorized viewer for non-public note media and return `Cache-Control: private, no-store` instead of public immutable caching.
12. **Translation Cache & External Provider Leakage**: Isolate non-public translations per account in `private_translations`, disable automatic translation on non-public items, never write non-public text to global `stored_translations` or publish it via FEP-22cd, and remove cross-account fallback in `_remote_source`.
13. **Cross-Account Fill Copy, Lookup, & Public Thread Walks**: Keep `federation_fills.py::_copy`, sidecar `fills.ts`, `lookup.ts` (`not_public`), and `context.ts` ancestor/descendant walks strictly `visibility='public'`.
14. **NodeInfo Counts, Portable Export, & Mastodon/Flare `kb` Boundary**: Exclude non-public notes from public NodeInfo `localPosts`/`localComments` and public `statuses_count`, preserve visibility safely in `portable_migration.py` without exposing non-public items publicly, and exclude `kb` from all Mastodon/Flare client API reads and writes.

### `FNU7`: Post-Convergence Boundary Hardening & Parity (Implemented 2026-12-17)

- **Origin and Scope**: Post-convergence hardening and parity pass across Internal Federation Contract `1.42`, `claire.db` v94, and `client.db` v26, completing `FNU3` portability boundary hardening, `unlisted` note visibility, pinned notes, and Mastodon/Flare parity items (`FQ7`/`FQ9`/`FQ10` progress).
- **`FNU3` Portability Hardening**:
  - **Hashlink (`hl:`) verification & multi-gateway failover (`src/claire/federation/portable.py`, `src/claire/store/federation_media.py`, `src/claire/federation/media_proxy.py`, Contract `1.42`)**: Added `decode_sha256_multibase`, `extract_hashlink_digest`, and `hashlink_gateway_url`. `TimelineActor` and `InboxActorProfile` propagate `gateways` (`string[]`, max 16) into `federation_remote_actors.gateways_json` and `federation_media_cache.fallback_gateways_json` (`client.db` v26). `MediaFetcher.fetch(url, *, fallback_gateways=())` deduplicates up to 4 gateway candidates with `PinnedTransport` + `private_network` checks, verifies SHA-256 multibase digests (failing over on `hash_mismatch`), and filters moderation-rejected fallback gateways in `MediaProxy.serve`.
  - **`claire-portable-v1` media binary bundling (`src/claire/federation/portable_migration.py`)**: `export_portable_bundle(..., include_media=True)` embeds `media_blobs` up to 25 MiB total (`MAX_BUNDLE_MEDIA_TOTAL_BYTES`) and 10 MiB per blob (`MAX_BUNDLE_MEDIA_BLOB_BYTES`) alongside `media_omitted_count`, `media_total_bytes`, and `profile.avatar_digest`/`header_digest`. `import_portable_bundle` validates every media digest before any write (`PortableMigrationError(400, "invalid_media_digest")`), writes blobs via `LocalMediaStore`, inserts `federation_profile_media` + `federation_media_uploads`, and relinks profile keys and note attachments.
  - **Post-`Move` read-only account lock (`claire.db` v94)**: Adds `accounts.moved_locked` (`0`/`1`). `initiate_move(..., lock_after_move=True)` locks the source account after queueing `move` and `update_actor`; write federation endpoints (`POST/DELETE /api/federation/following*`, note create/edit/delete/pin, timeline favourite/boost/vote) refuse locked accounts with `409 {"error": "account_moved"}` while reads and blocks stay active. Step-up authenticated `POST /api/account/federation/portable/unlock` clears `moved_locked` and `moved_to_iri` and queues `update_actor`, surfaced in `/account/federation`.
- **`unlisted` Visibility (`client.db` v26, Contract `1.42`)**:
  - Added `"unlisted"` across `federation_notes` and `federation_timeline_items` (`client.db` v26), Internal Contract `1.42`, sidecar `notes.ts` (`to: followers`, `cc: [PUBLIC_COLLECTION, ...mentions, ...(audience ? [audience] : [])]`), `classifyVisibility`, `isPubliclyFetchableVisibility`, `/syndication`, and Mastodon/Flare (`"unlisted"` <-> `"unlisted"`).
  - `unlisted` notes remain publicly fetchable (including Silvercord permalinks, `actor_featured`, and `hl:` media), while staying excluded from `/tags/{tag}` and `/actors/{public_id}/featured-tags`.
- **Pin / Unpin Notes (`client.db` v26)**:
  - Added `federation_notes.pinned_at` (`idx_federation_notes_pinned`) and `POST/DELETE /api/federation/notes/{note_id}/pin` (up to 5 `public`/`unlisted` non-deleted own notes; `422 pin_not_public` / `max_pinned_reached`).
  - `GET /internal/federation/v1/actors/{public_id}/featured` prepends pinned notes (`kind="note"`) before featured KB documents (`kind="object"`), and Mastodon/Flare exposes `POST /api/v1/statuses/{id}/pin`, `POST /api/v1/statuses/{id}/unpin`, `Status.pinned`, and `GET /api/v1/accounts/{id}/statuses?pinned=true` (`max_pinned_statuses=5` in `/api/v2/instance`).
- **Mastodon / Flare Parity (`FQ7`/`FQ9`/`FQ10` Progress)**:
  - Added `PATCH /api/v1/accounts/update_credentials` (display name, note/summary, discoverable, indexable, `fields_attributes`, avatar, header), `GET /api/v1/conversations` + `POST .../read` + `DELETE ...` (grouped `direct` timeline items), expanded `GET /api/v1/notifications` (`mention`, `favourite`, `reblog`, `follow` ordered by monotonic cursor IDs with proxied `federation_remote_actors` avatars), and `POST /api/v1/accounts/{id}/{block,unblock}` + `GET /api/v1/blocks` + `Relationship.blocking`.

---

## 4. Conflicting Document Disposition Ledger (2026-12-08)

Every federation, ActivityPub, Fedify, User Home, Threads, Renditions, Domain Block, and Knowledge Federation artifact in `docs/design/`, `docs/ideas/`, and `docs/design/prototypes/` was audited for reference importance and conflict with `FN1`–`FN10`:

| Disposition | Artifact | Rationale |
| :--- | :--- | :--- |
| **Created** | `docs/design/FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md` | Authoritative Fedify 2.4.6 convergence design (`FN1`–`FN10`). |
| **Deprecated ("폐기")** | `docs/design/PUBLIC_DOMAIN_BLOCK_LIST_DESIGN.md` | Targets retired `federation_domain_blocks` table and deleted console tab; `D1`/`BQ6` resolved by `FN7b`. Kept with supersession header for historical `BQ2`/`BQ4`/`BQ5` context. |
| **Amended (`KEEP_WITH_AMENDMENT`)** | `docs/design/ACCOUNT_IDP_AND_FEDIFY_SIDECAR_INTEGRATION_DESIGN.md` | Retains `FD*`/`FK*` invariants; amended for 2.4.6 baseline, split queues, and `FN7b` moderation. |
| **Amended (`KEEP_WITH_AMENDMENT`)** | `docs/design/FEDERATION_GO_LIVE_DESIGN.md` | Retains `GD1`–`GD8`/`GF1`–`GF20`; §9.1 `diagnostics.ts` traffic superseded by `FN4`, `GD7`/`GD8` extended with `Person.indexable` (`FN7a`), §13 aligned to Lane A/B. |
| **Amended (`KEEP_WITH_AMENDMENT`)** | `docs/design/FEDERATION_REMOTE_READING_DESIGN.md` | Retains `RD1`–`RD30` core; `RD11` outbound media/poll bans superseded by `FN7a`/`FN7d`, `RD11` public-only and `RD16` auto-reply amended by `FNU6` (Syndication `followers`/`direct`/`kb` and Mastodon/Flare `private`/`direct`), `D1` superseded by `FN7b`, `RD9`/`RS6` amended by `FN6` `syncCollection`, `RT9` superseded by `FN3` `Tombstone`. |
| **Amended (`KEEP_WITH_AMENDMENT`)** | `docs/design/DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md` | Retains `ED*`/`O*`; `ED11` `replies`/`likes`/`shares` JSON-LD superseded by `FN5`, §7 reply forwarding rejection superseded by `FN7c`, `ED13` extended by `FN6`, `ED5` Lane B `claire:RenditionBody` extended by `FNU6` (`inLanguage`, FEP-22cd `translations`, `/body/translations/{lang}`). |
| **Amended (`KEEP_WITH_AMENDMENT`)** | `docs/design/FEDERATED_SERVER_MANAGEMENT_DESIGN.md` | Retains `SD1`–`SD6`/`A1`–`A8`; §6.2/§7.2 `diagnostics.ts` superseded by `FN4`, §8.4/`OP4` `Flag` gap superseded by `FN7b`. |
| **Amended (`KEEP_WITH_AMENDMENT`)** | `docs/design/KNOWLEDGE_FEDERATION_DESIGN.md` | Retains `KD1`–`KD15`/`KS1`–`KS10`; aligned to Lane B + `FN6` KF `doubleKnock` + `FN8` relay exclusion. |
| **Amended (`KEEP_WITH_AMENDMENT`)** | `docs/design/USER_HOME_ACTIVITYPUB_DESIGN.md` | Retains Proposal B & `PI1`–`PI11`; profile/activities extended by `FN6`/`FN7`, §5.8 rules 2 & 7 converged via `FN6`. |
| **Amended (`KEEP_WITH_AMENDMENT`)** | `docs/design/USER_HOME_THREADS_DESIGN.md` | Retains `UHT-1`–`UHT-4`; `replies` transport moved to `FN5`, `forwardActivity` added (`FN7c`), media/polls added (`FN7a`/`FN7d`). |
| **Amended (`KEEP_WITH_AMENDMENT`)** | `docs/design/DATA_STORE_LAYOUT_DESIGN.md`, `CONSOLE_LAYOUT_DESIGN.md`, `SHARED_KNOWLEDGE_BASES_AND_THEMES_DESIGN.md`, `PUBLISH_VIEW_AND_PREVIEW_DESIGN.md` | Minor alignment notes for `fedify.db` split queues, Phase 2 console tabs, and removal of incinerated prototype links. |
| **Retained (No Conflict)** | `docs/ideas/ATTRIBUTION_DOMAINS_IDEAS.md`, `docs/ideas/PUBLIC_SITE_INDEXING_IDEAS.md`, `docs/design/PUBLIC_ROOT_DIRECTORY_KB_DESIGN.md`, `docs/design/SILVERCORD_RENDERING_DESIGN.md`, `docs/design/prototypes/recent_activity_prototypes.html`, `console_modern_prototype.html`, `silvercord_rendering_prototype.html` | Accurate for Fedify 2.4.6 (`O23`), awaiting owner evaluation (`KD15`), or non-federation layout baselines. |
| **Retained (Test-Locked)** | `docs/design/prototypes/federation_client_prototype.html` | Hard-asserted on disk by `tests/test_prototype_host.py`; retire together with `prototype_host.py` in a future cleanup. |
| **Incinerated ("소각" — Deleted)** | `docs/ideas/SERVER_IDENTITY_CONTINUITY_IDEAS.md`, `docs/ideas/RETIRED_PARTNERSHIP_IDEAS.md` | Zero-decision custom Track X / excluded Relay idea (`FN8`). |
| **Incinerated ("소각" — Deleted)** | `docs/design/prototypes/{shared_knowledge_federation,shared_knowledge_ui,console_and_shared_knowledge,federated_servers,user_home_activitypub,user_home_thread_variants,user_home_thread,document_renditions,publish_preview}_prototype.html` (9 files) | Already implemented or depicting removed `federation` switch / retired tabs / pre-Phase-2 UI. |
