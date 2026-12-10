# Fedify Sidecar

The sidecar is the ActivityPub protocol adapter of Claire Bible. Claire is canonical: the sidecar reads all account data through the internal federation API and stores only a remote-document cache and a message queue. Design: [`ACCOUNT_IDP_AND_FEDIFY_SIDECAR_INTEGRATION_DESIGN.md`](../../docs/design/ACCOUNT_IDP_AND_FEDIFY_SIDECAR_INTEGRATION_DESIGN.md).

## Layout

| Path | Content |
| :--- | :--- |
| `src/internal_api.ts` | Signed client for the internal federation API of Claire, with sealed response shapes |
| `src/sidecar.ts` | Sidecar HTTP entrypoint, `Sidecar` lifecycle, signed `GET /internal/webfinger` and `GET /internal/lookup`, task pollers, server rules, and self-checks |
| `src/actors.ts`, `src/objects.ts`, `src/collections.ts`, `src/inbox.ts`, `src/federation.ts`, `src/portable.ts` | Fedify 2.4.6 `FederationBuilder` modules: WebFinger FEP-3b86 + `mapAlias`, NodeInfo 2.1 counts, `Person` media/fields/`indexable`/FEP-ef61 `mapPortableActorId`, `gateways`, `alsoKnownAs`, `movedTo`, `Article`/`Note`/`Question` polls (`Image`/`Video`/`Audio` + `toot:blurhash`/`toot:focalPoint`)/`Tombstone`/`QuoteAuthorization`, `followers` (`?base-url=` FEP-8fcf sync), `following`, `outbox`, `featured`, `tags`, `replies`/`likes`/`shares` `setOrderedCollectionDispatcher` + `mapPortableOwner`, `setHashlinkMediaDispatcher` (`/.well-known/apgateway/hl:...`), DID `signObject` proofs, typed inbox listeners (including `Move`), and explicit runtime/`inboxChallengePolicy`/`portableInboxForwarding`/`kvPrefixes` options |
| `src/lookup.ts` | Fediverse lookup for Claire with `ctx.lookupObject`: the profile of an actor, or the normal form of a public post |
| `src/queues.ts` | Role-split SQLite message queues (`fedify_msg_inbox`, `fedify_msg_outbox`, `fedify_msg_fanout`, `fedify_msg_task`), `ParallelMessageQueue(4)`, and one-time legacy `fedify_message` migration |
| `src/claire_contexts.ts` | Single registration module for local Claire JSON-LD v1–v3 documents in Fedify `preloadedContexts` |
| `src/probes.ts`, `src/diagnostics.ts` | Answer attribution, public host DNS probes, traffic counters, Fedify native `federationMeterProvider`, and heartbeat diagnostics (`onOutboxError`, `circuitBreaker.onActivityDrop`) |
| `src/knowledge.ts`, `src/claire_context_v1.json` | Federation of shared knowledge: the local copy of the Claire context document, the collections `/ap/kb` and `/ap/themes`, and the reads of known servers ([`KNOWLEDGE_FEDERATION.md`](../../docs/implementation/KNOWLEDGE_FEDERATION.md) Section 10.6) |
| `src/server_reports.ts` | The sums for the reports about other servers: the final outcome of each delivery attempt and each refused inbox request, for each host, since the last report |
| `src/purge.ts` | Exports `HOST_KV_PREFIXES` (4 host-scoped keys for server purge) and `ALL_KV_PREFIXES` (all 8 Fedify 2.4.6 KV prefixes) |
| `src/main.ts` | Entry point: log, database, Unix socket client, heartbeat, the loops (tasks, reads, reports about other servers), the last report at `SIGTERM` or `SIGINT`, HTTP listener |
| `src/log.ts` | Log lines (`logInfo`, `logWarn`, `logError`), the daily log file of `CLAIRE_FEDIFY_LOG_FILE`, and the LogTape sink. The source uses no `console` |
| `tests/` | Tests against the contract fixtures in `tests/fixtures/federation_contract/` of the repository, plus mock federation/context checks using `@fedify/testing` |

## Commands

Run the commands from this directory. Runtime: Deno 2.9 with the frozen lock file `deno.lock`.

```bash
deno task test
```

```bash
deno task check
```

`deno task check` runs `deno check --frozen src/main.ts tests/ e2e/` and `deno lint`. The `@fedify/lint` plugin stays outside `deno.json` and `deno.lock` because its `eslint` dependency tree pulls `argparse@2.0.1` (`Python-2.0`), which is outside the permitted license set (`MIT`, `Apache-2.0`, `ISC`, `BSD`, `0BSD`). You can run a manual `@fedify/lint` check out-of-band during development (audited with zero `@fedify/lint/*` violations across `src/`).

The Python test `tests/test_fedify_sidecar.py` runs the same tests and starts the sidecar with a real Claire process.

## Dev Observability and CLI Workflows

- **Fedify Debugger Dashboard (`CLAIRE_FEDIFY_DEBUG=1`)**: Disabled by default in production (`404` on `/__debug__`; read via `Deno.permissions.querySync` so production `--allow-env` restrictions do not fail). When `CLAIRE_FEDIFY_DEBUG=1` is set in development (for example with `--allow-env` covering `CLAIRE_FEDIFY_DEBUG` and OpenTelemetry `OTEL_*` variables), the sidecar enables `@fedify/fedify/otel` (`FedifySpanExporter` + `BasicTracerProvider`) and wraps the federation with `@fedify/debugger` at `/__debug__`.
- **Testing Utilities (`@fedify/testing`)**: Unit tests in `tests/lookup_test.ts` use `createFederation` and `createContext` from `@fedify/testing` alongside `@fedify/vocab` helpers to isolate remote lookups and `Question` poll parsing.
- **Official `@fedify/cli` Workflows**: During local development, use the standalone Fedify CLI to inspect local/remote endpoints and expose localhost inboxes over HTTPS without bundling CLI dependencies into the production container:
  - `fedify lookup https://localhost:8790/ap/actors/116412345678901234` (inspect serialized `Person`, `Note`, or `Question`)
  - `fedify webfinger acct:alice@claire.example.com` (check JRD links and aliases)
  - `fedify nodeinfo https://claire.example.com` (check NodeInfo 2.1 counts)
  - `fedify tunnel 8790` (expose a local dev instance for remote federation testing)

## Public Paths

`GET`: `/.well-known/webfinger` (with FEP-3b86 + OStatus links and `/@{username}` alias mapping), `/.well-known/apgateway/{did}/...` (FEP-ef61 Compatible Identifier gateway for portable actors, objects, collections, and preserved imported paths), `/.well-known/apgateway/hl:{digest}` (immutable FEP-ef61 hashlink media endpoint with `GET`/`HEAD` streaming and `Range` support), `/.well-known/nodeinfo`, `/nodeinfo/2.1`, `/ap/actors/{public_id}`, `/ap/actors/server`, `/ap/actors/{public_id}/followers` (`totalItems` only for anonymous requests; matching-authority items for signed `?base-url=` sync), `/ap/actors/{public_id}/following`, `/ap/actors/{public_id}/outbox`, `/ap/actors/{public_id}/featured`, `/ap/actors/{public_id}/tags`, `/ap/objects/{object_public_id}`, `/ap/objects/{id}/{replies,likes,shares}`, `/ap/quote-authorizations/{id}`, and, for a request that a server actor signed, `/ap/kb` and `/ap/themes`. `GET /internal/webfinger?resource=...` resolves remote WebFinger JRD through `ctx.lookupWebFinger` over HMAC internal auth. `POST`: `/ap/actors/{public_id}/inbox`, `/.well-known/apgateway/{did}.../inbox`, `/ap/inbox`, and `/ap/kb/{number}/inbox` (knowledge activities only). A wrong method returns 405. Deleted objects, purged actors, and revoked quote authorizations return HTTP 410 with a native Fedify `Tombstone`. Federation has no disable switch: Claire decides which accounts are actors, and the server actor and knowledge endpoints remain active in both modes.

Fedify verifies each inbox activity. Claire makes the decision for each verified activity through `POST /inbox-events` of the internal API. The reference is `docs/implementation/FEDERATION.md` Section 4.3.

The sidecar reads the outbox tasks of Claire each 5 seconds, gives each task to Fedify as a `Create`, `Update`, or `Delete` of an `Article`, or `Update`/`Delete`/`Move` of a `Person`, for `"followers"` via `ctx.sendActivity(..., "followers", ..., { syncCollection: true })` (FEP-8fcf `Collection-Synchronization`), and then acknowledges the task. Inbound `Move` activities verify target `alsoKnownAs` (`aliases`) before forwarding to `/inbox-events`. Lane B knowledge outbox deliveries (`deliverKnowledgeTask`) perform `rfc9421` <-> `draft-cavage-http-signatures-12` `doubleKnock` with 90-day KV caching. The reference is Section 4.4 of the same document.

## Rules and Reports for Other Servers

Contract 1.38 of the internal API (building on Contracts 1.29–1.37, [`FEDERATED_SERVER_MANAGEMENT_DESIGN.md`](../../docs/design/FEDERATED_SERVER_MANAGEMENT_DESIGN.md) Sections 6.2, 6.4, 7, 9, and 14.3, and [`FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md`](../../docs/design/FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md)).

| Internal route | Use in the sidecar |
| :--- | :--- |
| `GET /server-rules` (in place of `/domain-blocks`) | The lists `suspended`, `unavailable`, `reject_media`, and `purged`. The sidecar keeps them in memory and reads them again when `server_rules_etag` of `GET /config` changes. A domain of `suspended` and its subdomains are handled as a blocked domain. A host of `unavailable` (exact host) gets no delivery: its followers are not recipients, a task of the knowledge federation for it gets no attempt and no acknowledgement, and a client task or an interaction task whose target is on it is acknowledged as `rejected` with `server_unavailable`. Inbound requests of such a host are processed as each other request. The sidecar does not use `reject_media`. |
| `POST /delivery-results` | One time each 60 seconds and at the stop: the sum of the delivery attempts for each host since the last report, collected from Fedify `federationMeterProvider`, `onOutboxError`, and knowledge outbox outcomes. A failed attempt is an attempt without an HTTP 2xx answer. `last_error` is the HTTP status as text, or `dns`, `tls`, `timeout`, `connect`, or `other`. The hosts in `unavailable` of the answer get no delivery at once. |
| `POST /server-contacts` | One time each 60 seconds and at the stop: the sum of the refused inbox requests for each host and reason. `verified` is false for a failed signature check and true for an activity of a suspended domain with a valid signature (reason `blocked_domain`). |
| `POST /delivery-gone` | Each inbox that Fedify gave up (`setOutboxPermanentFailureHandler`): reason `http` with the status 404 or 410, or reason `circuit-breaker-ttl` with the status `null`. |
| `POST /knowledge-server-reads` | NodeInfo is read for each known server; the server actor is read only when the software name is `claire-bible`. The result has `user_count` (`usage.users.total` of NodeInfo). |

A report that Claire did not get keeps its sums for the next report. The circuit breaker of Fedify stays on with its default values; each change of the state of a host logs one line (`circuit breaker of {host}: {state} -> {state}`), and `circuitBreaker.onActivityDrop` logs and records 7-day dropped deliveries. For each host in `purged` that is newer than the last purge of that host in this process, the sidecar deletes the entries of the Fedify store that have the host in their key.

## Dependencies

A dependency must have the MIT, Apache-2.0, BSD, or ISC license. `@fedify/vocab-runtime` (`~2.4.6`), `@fedify/testing` (`~2.4.6`), `@fedify/debugger` (`~2.4.6`), and `@opentelemetry/sdk-trace-base` (`2.12.0`) are pinned in `deno.json` alongside `@fedify/fedify`. Do not set `allowPrivateAddress` outside the dev-mode gate in `src/sidecar.ts`: a test fails if `allowPrivateAddress: true` appears or any other file sets it.
