# Management of Federated Servers (`FEDERATED_SERVER_MANAGEMENT_DESIGN`)

- **Document Identifier**: `DESIGN-FEDERATED-SERVER-MANAGEMENT-20261208`
- **Status**: Implemented (Units `FS1` to `FS7`, verified against `HEAD e4aa3d10`, `SCHEMA_VERSION = 95`): `claire.db` `v76` (`federation_known_servers`, `federation_domain_moderation`, `federation_server_purges`), `src/claire/federation/known_servers.py`, `src/claire/api/accounts_routes/federation_servers.py`, and `/admin/federation`. Current behaviour: [`FEDERATION.md`](../implementation/FEDERATION.md) (§29, §31), [`KNOWLEDGE_FEDERATION.md`](../implementation/KNOWLEDGE_FEDERATION.md) (§10, §14.4), [`SCHEMA_VERSIONING.md`](../implementation/SCHEMA_VERSIONING.md) (`v76`), and [`ACCOUNTS.md`](../implementation/ACCOUNTS.md) (§5.9). The owner decisions SD1 to SD6 of Section 2 are locked (2026-12-08). The items of Section 3 are decisions of the agent that wrote this design; the owner can change each one. Section 13 records the open points (`OP1`–`OP4`). *(Amended 2026-12-08 by [`FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md`](FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md): `FN4` replaces `diagnostics.ts` fetch wrapping in Sections 6.2 and 7.2 with Fedify native `meterProvider`, `onRequestFinished`, `onOutboxError`, and `onActivityDrop`; `FN7b` resolves `OP4` with inbound `Flag` report queue and outbound `Flag`.)*
- **Date**: 2026-12-08 · Base Commit `e2807aac`
- **Related Documents**:
  - [`FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md`](FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md) (`FN4`, `FN7b`)
  - [`KNOWLEDGE_FEDERATION_DESIGN.md`](KNOWLEDGE_FEDERATION_DESIGN.md) Sections 6.2, 6.3, and 6.5 (known servers, admin controls, console). This design replaces the rule of Section 6.2 that only a Claire server becomes a known server, and it does the later step "limit" of KD8.
  - [`PUBLIC_DOMAIN_BLOCK_LIST_DESIGN.md`](PUBLIC_DOMAIN_BLOCK_LIST_DESIGN.md) (superseded 2026-12-08; `BQ6` resolved by `FN7b`). This design gives the data that it needs: the severity, a public comment, and the choice to obfuscate the domain name (its question BQ3).
  - [`KNOWLEDGE_FEDERATION.md`](../implementation/KNOWLEDGE_FEDERATION.md) Sections 10 and 14.4, and [`FEDERATION.md`](../implementation/FEDERATION.md) Sections 4.3, 5.6, and 7.5 (what exists now).

---

## 1. Problem

Facts of the code (2026-12-08):

1. The tab "Known servers" of `/admin/federation` reads the table `kf_known_servers`. Only the code of the knowledge federation and the admin entry make a row (`known_servers.note_server`). The account federation (`federation_routes.py`: `_decide`, `_decide_timeline`, `client_task_ack`) calculates the host of the other server for the block check and does not record it.
2. Thus a mention, a reply, a like, or a follow between an account of this server and an account of a Mastodon-compatible server makes no known server. The owner saw this on `claire.bible`: the list was empty after an exchange with two other servers.
3. The sidecar reads each known server as a Claire server (`knowledge.ts` `readServer`): a server without the server actor `/ap/actors/server` gets the error `server_actor_invalid`.
4. `remote_renditions.request_set` asks each known server for `/ap/sources/{key}`, and `public_observatory` shows the known servers on the root page. The two assume that each known server is a Claire server.
5. There is one moderation level, the domain block (`federation_domain_blocks`). It refuses each exchange. It deletes nothing.
6. The sidecar uses `onOutboxError` only. It does not use the Fedify handler of permanent delivery failures, and Claire keeps no delivery state of a server. A follower on a server that is gone stays, and deliveries to it continue.

The owner did not ask for the limit of item 1. It came from the text of the KF1 design.

## 2. Owner Decisions (2026-12-08)

| ID | Decision |
| :--- | :--- |
| SD1 | The management of ActivityPub servers and the management of the knowledge federation of Claire Bible are one function. A known server is each ActivityPub server that this server had a contact with. |
| SD2 | A server whose contact this server refused (a domain rule, or a signature that failed) is a known server too. |
| SD3 | The connections of the knowledge federation on the root page show Claire Bible servers only. |
| SD4 | The removal of a server is a purge: it deletes all information that this server keeps about that server. |
| SD5 | Each server has an availability state. When the deliveries to a domain fail on 7 days with no success, the state is `unavailable`: this server makes no delivery to that domain until a delivery comes from it, and it records the dates. In the 7 days the state is `failing`. The admin can start the deliveries again before the other server sends something. |
| SD6 | The admin moderates each server: a severity (`none`, `limit`, `suspend`), "reject media files", "reject reports", and "obfuscate domain name". The texts of the owner are in Section 8. |

## 3. Decisions of the Agent (for owner review)

| ID | Decision | Reason |
| :--- | :--- | :--- |
| A1 | "Fail on 7 days" is: a failed delivery on 7 different UTC days, with no good delivery between them. It is not "7 × 24 hours after one failure". | One failure and a second failure a month later must not make a server `unavailable`. The Fedify circuit breaker keeps a held activity for 7 days and tries the host again in that time, so a server that is down gets a failure on each day. |
| A2 | A failed delivery is an attempt that does not get an HTTP 2xx answer. | The words of SD5. A server that answers 403 to each delivery for 7 days gets no more deliveries, which is correct. |
| A3 | Only an inbound request with a valid signature ends `unavailable`. | A request without a valid signature can come from a third party. |
| A4 | A server that is known only from refused requests without a valid signature has the mark "not verified". This server does not read it (no NodeInfo request) until the admin asks or a verified contact comes. At most 100 new rows of this kind are made in one hour. | SD2 lets a third party put a domain name of its choice in the list. Without A4 the third party could also make this server send requests to that domain, and fill the list without limit. |
| A5 | The table of domain blocks becomes the table of the moderation rules. Each block that exists becomes a rule with the severity `suspend` and keeps its effect. The tab "Domain blocks" goes; the rules are in the tab "Known servers". | SD6 gives the severity. One place for the servers and their rules. |
| A6 | A new `suspend` deletes the data of the accounts of the domain in the account federation (posts, media, profile data, follows). The copies of documents in the knowledge bases stay (CT7, CT19); their revisions stop. A purge (SD4) deletes the copies too. | The text of SD6 for `suspend`. CT7 and CT19 are owner decisions about contributions. See open point OP1. |
| A7 | The names of the code change: the table `kf_known_servers` becomes `federation_known_servers`, the module moves to `claire.federation.known_servers`, the admin routes are below `/api/admin/federation/servers`. The old route names stop at once. | The list is not a part of the knowledge federation only. There are no external API clients. |
| A8 | A local action to an `unavailable` server (follow, reply, like) makes no delivery. The account sees the reason `server_unavailable`. | The words of SD5. See open point OP2. |

## 4. Guidance of Fedify (2.4.6)

Fedify keeps no list of the other servers. The application makes the list. The table shows what Fedify gives and how this design uses it. The sources are the Fedify manual pages `inbox`, `send`, `circuit-breaker`, `nodeinfo`, `deploy`, and `opentelemetry`.

| Fedify | What the manual says | Use in this design |
| :--- | :--- | :--- |
| Inbox listeners | An activity reaches a listener only after the signature check. | Claire records the contact in the transaction that processes the activity (Section 6.1). |
| `onUnverifiedActivity` (2.1.0) | Gives the reason of a failed signature check: `noSignature`, `invalidSignature`, `keyFetchError`. | The sidecar has this record already (contract 1.26). It gives the host to Claire as a refused contact (Section 6.2). |
| `onRequestFinished` (2.4.0) | Runs one time for each inbox request. It is not atomic with database writes, and a queue worker does not run it. | *(Amended 2026-12-08 by `FN4`)* Used for inbox verification/rejection telemetry and diagnostics instead of `AsyncLocalStorage` and response-text regexes, while inbox listeners still write canonical contacts. |
| `setOutboxPermanentFailureHandler` (2.0.0) | Runs one time for a permanent failure (404 and 410 are the default) with `inbox`, `statusCode`, and `actorIds`. The example removes the followers of that inbox. With the circuit breaker it also runs with the reason `circuit-breaker-ttl`. | The sidecar registers it and gives the result to Claire. Claire removes the followers of a 404 or 410 (Section 7.4). |
| Circuit breaker (2.3.0, on by default) | One state for each remote inbox host. It opens after five failures in sequence in ten minutes, tries one message after the recovery delay, and drops a held activity after seven days. Network errors and HTTP 5xx count; 4xx and 429 do not. | It stays on with its default values. It protects the queue in the short term. The availability state of Section 7 is the rule of the admin for the long term. |
| `ctx.lookupNodeInfo()` (1.4.0) | Returns the NodeInfo of a server, or `undefined`. Timeout 10 seconds, limit 16 MiB, option `parse: "best-effort"`. | The read of a known server (Section 6.4), in place of the own NodeInfo code of `knowledge.ts`. |
| Deployment guide | "Apply domain-level blocklists at the inbox listener." Followers of a server that is gone: "prune orphan follower records yourself." | The sidecar and Claire check the rules as now. Section 7.4 removes the followers. |

Two points need a check in the Fedify types at the implementation: how to register the callback of a circuit state change (the manual names `onStateChange` and shows no code), and if `lookupNodeInfo` uses the pinned fetch and the private address check of the sidecar. If `lookupNodeInfo` does not, the read keeps the own code and only drops the server actor condition.

## 5. Terms

| Term | Korean | Definition |
| :--- | :--- | :--- |
| Known server | 알려진 서버 | A domain of an ActivityPub server that this server had a contact with, or that the admin added. One row for each normalized domain. |
| Claire server | Claire 서버 | A known server with a good read: the NodeInfo software name is `claire-bible` and the server actor `/ap/actors/server` is valid. Only a Claire server takes part in the knowledge federation. This is a calculated value, not a column. |
| Contact | 접촉 | An inbound request to an inbox, or a delivery of this server. A verified contact has a valid signature. |
| Availability | 가용성 | The delivery state of a server: `available`, `failing`, `unavailable` (Section 7). |
| Moderation rule | 중재 규칙 | The decision of the admin for a domain and its subdomains: severity and three options (Section 8). |
| Purge | 퍼지 | The removal of a known server with all data that this server keeps about it (Section 9). |

The word "block" stays only as the name of the effect of the severity `suspend` on the exchange.

## 6. Known Servers

### 6.1 How a Server Becomes Known

One function records a contact: `known_servers.note_contact(conn, domain, *, source, verified, now)`. It makes the row when there is none and keeps the first `source`. The caller owns the transaction.

| Source | Event | Place |
| :--- | :--- | :--- |
| `remote_activity` | A verified inbound activity of the account federation that Claire accepts or ignores: follow, post, mention, reply, like, boost, quote, update, delete. | `federation_routes.py`: `_decide`, `_decide_timeline`, and the quote event, after the host check |
| `remote_contribution`, `remote_curation` | As now. Each other verified activity of the knowledge federation now makes a row too (source `remote_activity`). | `knowledge/journal.py` (in place of `touch_contact`), `knowledge/handlers.py` |
| `remote_rejected` | An inbound request that this server refused: a rule with `suspend`, or a signature that failed (SD2). | Claire for a refusal of Claire (`blocked_domain`); the sidecar for its own refusals (Section 6.2) |
| `local_follow`, `local_read`, `local_join`, `local_curation`, `local_contribution` | As now. `local_follow` now also is a follow of an account. | `client_task_ack` (the resolved actor of a follow), the code of the knowledge federation |
| `local_delivery` | This server made a delivery to an inbox of the domain. | The delivery results of the sidecar (Section 7.2) |
| `admin`, `default` | As now. | Admin route; start of the `api` process |
| `existing_data` | The migration found the domain in the data of this server. | Section 6.3 |

A row of this server itself is never made.

### 6.2 Refused Contacts from the Sidecar

The sidecar refuses some requests before Claire sees them: a failed signature check and a domain that the sidecar knows as suspended. *(Amended 2026-12-08 by `FN4`: capture via Fedify `onUnverifiedActivity`, `onRequestFinished`, and `onActivityDrop` instead of `diagnostics.ts`.)* New internal route:

- `POST /server-contacts` with `{"contacts": [{"host", "kind": "rejected", "reason", "verified", "count", "last_at"}]}`. The sidecar sends the sum for each host and reason one time each 60 seconds. `verified` is true when the signature was valid (a refusal because of a rule).
- The host of a request with a failed signature is the host of the key ID of the signature, else the host of `actor` in the body. A request with no usable host makes no contact.
- Claire applies A4: a row from a contact that is not verified has `verified_at` NULL. At most 100 new rows of this kind in one hour; the others are counted in the log and not stored.

### 6.3 Migration

One step of a new `claire.db` version. It completes without operator action and keeps each row.

1. `ALTER TABLE kf_known_servers RENAME TO federation_known_servers`, then the new columns of Section 6.5.
2. Each row that exists gets `verified_at = created_at`.
3. The step adds a row with the source `existing_data` for each host in: `federation_followers.actor_iri`, `kf_kb_followers`, `kf_follows.domain`, `kf_remote_knowledge_bases.domain`, and, from `client.db`, `federation_following.actor_iri` and `federation_timeline_items.author_iri`. `created_at` is the oldest time of the rows of that host. These rows are verified. Thus the servers that the owner expected are in the list after the update, with no new contact.
4. The table `federation_domain_blocks` becomes `federation_domain_moderation` (Section 8.2).

### 6.4 Read of a Known Server

1. The sidecar reads NodeInfo of each known server that is verified, is not suspended, and is not `unavailable`: `ctx.lookupNodeInfo(origin, { parse: "best-effort" })`. A good read stores `software_name`, `software_version`, and the number of users. A Claire server is due each day, each other server each 7 days.
2. Only when the software name is `claire-bible` does the sidecar read the server actor as now. A good read stores `server_actor_iri`. A server of another software has no error because of a missing server actor.
3. A failed read stores the error code as now. A failed read is not a failed delivery and does not change the availability.
4. The admin can ask for a read now (Section 10). This is the only read of a server that is not verified.

### 6.5 Columns

`federation_known_servers` keeps the columns of `kf_known_servers` and gets:

| Column | Meaning |
| :--- | :--- |
| `verified_at REAL` | The time of the first verified contact, an admin entry, or the default entry. NULL: known only from requests that are not verified (A4). |
| `last_rejected_at REAL`, `last_rejected_reason TEXT`, `rejected_count INTEGER NOT NULL DEFAULT 0` | The refused requests of the domain (SD2). |
| `user_count INTEGER` | From NodeInfo, when the read gives it. |
| `delivery_last_success_at REAL`, `delivery_last_failure_at REAL`, `delivery_last_error TEXT` | The last results of deliveries. |
| `delivery_failing_since REAL` | The time of the first failed delivery after the last good one. NULL: no failure since the last success. |
| `delivery_failure_days INTEGER NOT NULL DEFAULT 0`, `delivery_last_failure_day TEXT` | The number of different UTC days with a failed delivery since the last success, and the last such day (`YYYY-MM-DD`). |
| `delivery_unavailable_at REAL` | The time at which the server became `unavailable`. NULL: not `unavailable`. |
| `delivery_restarted_at REAL`, `delivery_restarted_by TEXT` | The last end of `unavailable`: the time, and `admin:{account_id}` or `inbound`. |

`last_contact_at` is the time of the last verified inbound contact.

### 6.6 Uses That Are for Claire Servers Only

| Code | Change |
| :--- | :--- |
| `remote_renditions.request_set` | Asks only the Claire servers (and the servers of a cached rendition, as now). |
| `public_observatory` (root page, SD3) | Shows only the Claire servers that have no rule `limit` or `suspend`. |
| `remote_kbs.lease_reads` | No change: it needs `server_actor_iri` already. |
| `user_home`, `opinions`, `store.federation.follower_servers` | No change: they select `software_name = 'claire-bible'` already. They read the new table name. |

## 7. Availability (SD5)

### 7.1 States

The state is calculated from the columns of Section 6.5.

| State | Condition | Deliveries |
| :--- | :--- | :--- |
| `available` | `delivery_failing_since` is NULL. | Made. |
| `failing` | `delivery_failing_since` is not NULL and `delivery_unavailable_at` is NULL. The console shows the number of failed days (1 to 6 of 7). | Made. |
| `unavailable` | `delivery_unavailable_at` is not NULL. | Not made (Section 7.3). |

Changes:

1. A failed delivery (A2) sets `delivery_last_failure_at` and `delivery_last_error`. When `delivery_failing_since` is NULL, it gets the time of the failure. When the UTC day of the failure is not `delivery_last_failure_day`, `delivery_failure_days` goes up by 1.
2. When `delivery_failure_days` becomes 7 (A1), `delivery_unavailable_at` gets the time.
3. A good delivery sets `delivery_last_success_at` and clears `delivery_failing_since`, `delivery_failure_days`, and `delivery_last_failure_day`.
4. A verified inbound request from the domain while it is `unavailable` (A3) clears the four columns of the failure state and sets `delivery_restarted_at` with `delivery_restarted_by = 'inbound'`. While the state is `failing`, an inbound request changes nothing: only a good delivery shows that deliveries work.
5. The admin action "Restart deliveries" does the same as item 4 with `admin:{account_id}`, and writes an `admin_audit` row `federation.server_delivery_restart`. If the next deliveries fail, the count starts again at day 1.

### 7.2 Delivery Results from the Sidecar

*(Amended 2026-12-08 by `FN4`: standard AP deliveries replace `FederationDiagnostics.wrap` per-knock fetch wrapping with Fedify native `meterProvider` metrics and `onOutboxError`; Lane B KF outbox keeps direct reporting.)* The sidecar sees each outbound inbox POST in `FederationDiagnostics.wrap`. New internal route:

- `POST /delivery-results` with `{"results": [{"host", "succeeded", "failed", "last_success_at", "last_failure_at", "last_error"}]}`: the sum for each host since the last report, one time each 60 seconds and at the stop of the sidecar. `last_error` is the HTTP status or the error class (`dns`, `tls`, `timeout`, `connect`, `other`).
- Claire applies Section 7.1 for each host in the order failure, then success, by the two times. A host that is not a known server gets a row with the source `local_delivery`.
- A report that is lost (the sidecar stopped without a report) loses the results of 60 seconds at most. The state is right again at the next result.

### 7.3 No Delivery to an Unavailable Server

1. The internal route `/domain-blocks` becomes `/server-rules`: `{"suspended": [...], "unavailable": [...], "reject_media": [...]}` with one entity tag (`server_rules_etag` in `config`, a new contract version). The sidecar keeps the lists in memory as it keeps the blocks now.
2. The sidecar removes a recipient whose inbox host is `unavailable` in the same places where it removes a blocked recipient (`deliveryRecipients`, the tasks of the knowledge federation, the client tasks). Fedify gets no activity for that host.
3. Claire makes the final check when it gives recipients and tasks. A task of the knowledge federation for an `unavailable` server stays `pending` with no attempt; after a restart it goes out. A client task of an account (follow, reply, like) is `rejected` with `server_unavailable` (A8).
4. Inbound requests of an `unavailable` server are processed as normal, and item 4 of Section 7.1 ends the state.
5. A follower on an `unavailable` server stays a follower.

### 7.4 Inboxes That Are Gone

The sidecar registers `federation.setOutboxPermanentFailureHandler`. New internal route `POST /delivery-gone` with `{"inbox", "status", "reason", "actor_ids"}`:

- Status 404 or 410: Claire removes the followers with these actor addresses (`federation_followers`, `kf_kb_followers`), as the Fedify manual shows. The server stays a known server.
- Reason `circuit-breaker-ttl`: Claire removes nothing. The availability state covers this case.

## 8. Moderation of a Server (SD6)

### 8.1 Texts of the Owner

- **Severity.** `limit` makes posts from accounts at this domain invisible to anyone who isn't following them. `suspend` removes all content, media, and profile data for this domain's accounts from this server. `none` is for a rule that only rejects media files.
- **Reject media files.** Removes locally stored media files and refuses to download any in the future. Irrelevant for suspensions.
- **Reject reports.** Ignores all reports coming from this domain. Irrelevant for suspensions.
- **Obfuscate domain name.** Partially obfuscates the domain name in the list if advertising the list of domain limitations is enabled.

### 8.2 Data

`federation_domain_blocks` becomes `federation_domain_moderation` (A5). A rule applies to its domain and to each subdomain, as a block does now. When more than one rule applies to a host, the highest severity applies, and each option that one of the rules has applies. Thus a weaker rule of a subdomain does not end the `suspend` of a parent domain, and the lists that the sidecar gets are exact.

| Column | Meaning |
| :--- | :--- |
| `domain TEXT PRIMARY KEY` | As now. |
| `severity TEXT NOT NULL CHECK (severity IN ('none', 'limit', 'suspend'))` | Each row that exists gets `suspend`. |
| `reject_media INTEGER NOT NULL DEFAULT 0`, `reject_reports INTEGER NOT NULL DEFAULT 0`, `obfuscate INTEGER NOT NULL DEFAULT 0` | The three options. |
| `note TEXT NOT NULL DEFAULT ''` | As now: private text of the admin. |
| `public_comment TEXT NOT NULL DEFAULT ''` | The reason for a public list (`public_reason` of the public list design). 200 characters at most. |
| `created_at`, `created_by` | As now. |
| `updated_at REAL NOT NULL`, `updated_by INTEGER NOT NULL` | The last change. |

A rule with the severity `none` and no option is not stored: the admin route deletes the row. `federation_store.blocking_domain` stays as the name of the check for `suspend`; a new function `moderation_rule(conn, host)` gives the rule that applies.

### 8.3 Effect of Each Severity

| Area | `none` | `limit` | `suspend` |
| :--- | :--- | :--- | :--- |
| Inbound activities and deliveries | Normal | Normal | Refused and not made, as a domain block now |
| Timeline of an account that follows the author | Normal | Normal | No items |
| A post that comes without a follow of the author: a mention, a reply, a boost by a followed account, a context item | Normal | No item and no notification for an account that does not follow the author | No items |
| Opinions on the public page of a published document (Silvercord) | Shown | Not shown to a reader that is not signed in; shown to an account that follows the author | Deleted |
| Follows in the two directions | Normal | Normal | Ended: the followers and the follows of the domain are deleted. No `Undo(Follow)` goes out: the rule applies when the deletion runs, and it permits no delivery |
| Knowledge federation (Claire server) | Normal | Each offer waits for a review, also with `kb_auto_contribution` on; the knowledge bases of the server get no computed membership of a local theme (a pin of the admin stays); the server is not on the root page (KD8, SD3) | No exchange, as now |
| Stored data of the domain | Kept | Kept | Deleted when the rule starts: timeline items, opinions, reactions, media, profile data, quote authorizations, notifications that name the domain. Copies of documents in knowledge bases stay (A6). |

A change from `suspend` to a lower severity brings no data back.

### 8.4 Options

- **Reject media files.** When the option starts, Claire deletes the entries of `federation_media_cache` whose URL host is in the domain, with their files. The media proxy refuses a fetch for such a host (`media_rejected`), also for an avatar. With `suspend` the option has no added effect; the console shows it as off and not active.
- **Reject reports.** *(Amended 2026-12-08 by `FN7b` of [`FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md`](FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md): Phase 2 adds an inbound `Flag` report queue in `/admin/federation` and outbound `Flag` sending, activating this option.)* With the option, a `Flag` from the domain gets the decision `rejected` with `reports_rejected` and does not enter the report queue.
- **Obfuscate domain name.** The public list of the limited domains is a proposal ([`PUBLIC_DOMAIN_BLOCK_LIST_DESIGN.md`](PUBLIC_DOMAIN_BLOCK_LIST_DESIGN.md)); no public list exists now. This design stores the option and gives the function `obfuscated_domain(domain)`: each label keeps its first character, each other character of a label that is not the last label becomes `*` (`social.example.org` gives `s*****.e******.org`). A public list shows that text and the SHA-256 digest of the domain. The console shows the result next to the switch.

## 9. Purge (SD4)

`POST /api/admin/federation/servers/{domain}/purge` with `{"confirm": "<domain>"}`. The confirmation must be the domain. The purge deletes, for the domain (not for its subdomains):

| Store | Data |
| :--- | :--- |
| `claire.db` | The row of the known server; followers from the domain (`federation_followers`, `kf_kb_followers`); the records of its shared knowledge bases with theme memberships, document lists, read state, and reads; the follows of this server to its knowledge base actors; offers, grants, and received grants of its actors; the tasks for it that wait; the rows of the inbox journal from it; body readers; cached renditions and rendition indexes of it; the copies of its documents in knowledge bases of this server (A6, OP1) |
| `client.db` | Follows to the domain (`federation_following`); timeline items whose author or announcer is on the domain; opinions, reactions, and quote authorizations of its actors; the tasks for it that wait; media cache entries of its hosts with their files; notifications that name an actor of the domain |
| Sidecar | The Fedify cache entries of the host (public keys, documents, signature form, circuit state), by a new internal task that the sidecar takes |

Rules:

1. The moderation rule of the domain stays. A purge of a suspended server keeps it suspended.
2. No activity goes to the purged server (no `Undo`, no `Delete`).
3. The answer gives the number of deleted rows of each kind. An `admin_audit` row `federation.server_purge` keeps the domain and the numbers.
4. The purge of the rows is one transaction for each database; the files of the media are deleted after the commit. A purge that stops in the middle can be started again and completes.
5. The server becomes known again at its next contact, with a new row and no old data.
6. The old route `DELETE /api/admin/federation/known-servers` and its smaller removal go.

## 10. Admin Routes

All routes: admin only (`_system("admin", "none")`), the same origin, a session with a recent sign-in for each change, and an `admin_audit` row for each change. The old routes `/api/admin/federation/known-servers` and `/api/admin/federation/domain-blocks` stop.

| Route | Function |
| :--- | :--- |
| `GET /api/admin/federation/servers?filter=&q=&cursor=` | The list. `filter`: `all`, `claire`, `failing`, `unavailable`, `limit`, `suspend`, `unverified`. The answer has the number of servers of each filter. One server: domain, verified, software, version, Claire server (boolean), source, times, availability with its dates and failed days, and the rule that applies (with the domain of the rule). |
| `GET /api/admin/federation/servers/{domain}` | One server with the numbers of its data (followers, follows, stored posts, opinions, media entries and bytes, documents of knowledge bases) and, for a Claire server, the data of the knowledge federation that the tab shows now. |
| `POST /api/admin/federation/servers` | The admin adds a domain, as now. |
| `PUT /api/admin/federation/servers/{domain}/moderation` | Body: `severity`, `reject_media`, `reject_reports`, `obfuscate`, `note`, `public_comment`. A domain that is not a known server becomes one (source `admin`). `DELETE` on the same path removes the rule. |
| `POST /api/admin/federation/servers/{domain}/delivery-restart` | Section 7.1 item 5. 409 `not_unavailable` when the server is not `unavailable`. |
| `POST /api/admin/federation/servers/{domain}/read` | Asks for a read now (Section 6.4 item 4). |
| `POST /api/admin/federation/servers/{domain}/purge` | Section 9. |

## 11. Console

`/admin/federation` has three tabs: "Switches and state", "Known servers", "Inbox journal". The tab "Domain blocks" goes (A5). The page follows the console rules of `AGENTS.md` (`ClaireConsoleUI`, `.console-subcard`, native switches, `.pref-btn`). The prototype shows the layout and each state.

1. **List.** A search field, filter chips with numbers, and the field to add a domain. A row shows the domain, the software, and the badges: "Claire", the availability when it is not `available`, the severity when it is not `none`, and "not verified".
2. **Detail.** Subcards in this sequence: overview, availability, moderation, knowledge federation, purge.
   - Overview: software, version, how the server became known, first and last contact, last refusal, numbers of the data, "Read now".
   - Availability: the state, seven marks for the failed days, the dates, and "Restart deliveries" when the state is `unavailable`.
   - Moderation: the severity as a radio group with the texts of Section 8.1, the three switches, the private note, the public comment, "Save". With `suspend`, the two switches that have no effect are not active. A change to `suspend` asks for a confirmation that lists what is deleted.
   - Knowledge federation: for a Claire server, the data that the tab shows now. For each other server, one line: the server is not a Claire Bible server.
   - Purge: the list of what is deleted with numbers, and a dialog in which the admin types the domain.
3. All texts are catalog keys in `en` and `ko` from the start.

## 12. Work Units

| Unit | Scope | Completion criterion |
| :--- | :--- | :--- |
| FS1 | Schema version, the two table changes, the backfill, the store functions, the moves of names (A7) | Migration tests: rows kept, blocks become `suspend`, hosts of existing data become known servers |
| FS2 | Contacts: `note_contact` in the Claire paths, `POST /server-contacts`, the limit of A4 | A test of each source; a refused and an unsigned request make the right rows |
| FS3 | Read with `lookupNodeInfo`, server actor only for `claire-bible`, the Claire-only uses of Section 6.6 | A sidecar test against a server without a server actor: no error; the root page and the rendition reads skip it |
| FS4 | Availability: `POST /delivery-results`, the state changes, `/server-rules`, no delivery to `unavailable`, restart, `POST /delivery-gone` with the Fedify handler | Store tests of each change with a clock; an end-to-end test with two sidecars: 7 failed days, no further delivery, an inbound request ends the state |
| FS5 | Moderation: the rule, the effects of `limit` and `suspend`, the three options | Tests of each row of Section 8.3 and each option |
| FS6 | Purge | A test that fills each store and finds no row and no file of the domain after the purge; the rule stays |
| FS7 | Admin routes, console tab, `en` and `ko` keys, removal of the old routes and of the tab "Domain blocks" | Route security matrix; one Playwright test: list, filter, rule change, restart, purge |
| FS8 | Documents: `FEDERATION.md`, `KNOWLEDGE_FEDERATION.md`, `SCHEMA_VERSIONING.md`, `API_HTTP_CONTRACT.md`, the wording of `KNOWLEDGE_FEDERATION_DESIGN.md` Sections 6.2, 6.3, and 6.5 | The documents tell what exists |

Sequence: FS1, FS2, FS3 (the list is correct and visible), then FS4, FS5, FS6, FS7, FS8.

## 13. Open Points

| ID | Point | Value in this design |
| :--- | :--- | :--- |
| OP1 | Does a purge delete the copies of the documents of that server in the knowledge bases of this server (contributions that reviewers accepted, and curated documents)? | Yes: SD4 says all information. The other reading keeps them with the credit "deleted account" (CT7, CT19), as after a `Delete` of an actor. |
| OP2 | An account follows or answers an account on an `unavailable` server. | No delivery; the account sees `server_unavailable`, and the admin can restart (A8). The other choice lets this local action try one delivery. |
| OP3 | The public list of limited domains is not decided ([`PUBLIC_DOMAIN_BLOCK_LIST_DESIGN.md`](PUBLIC_DOMAIN_BLOCK_LIST_DESIGN.md), BQ1 to BQ6). | "Obfuscate domain name" and the public comment are stored and have no public effect until that design is decided. |
| OP4 | Reports (`Flag`) are not received now. | *(Resolved 2026-12-08 by `FN7b`)* Phase 2 adds an inbound `Flag` moderation report queue and outbound `Flag`, activating `reject_reports`. |
| OP5 | An actor of another server can name an inbox on a third server. The failed deliveries to that inbox count for the third server, and after 7 days with no good delivery to it that server is `unavailable`: a follow or a reply of a local account to it is refused until a verified request comes from it or the admin restarts deliveries. | No protection now. Two choices: the second choice of OP2 (a local action tries one delivery), or a failure counts only for an inbox on the host of its actor. |

## 14. Implementation Pins

The units of Section 12 are implemented in parallel. These names and shapes are fixed, so that each unit can use the work of another unit.

### 14.1 Versions

| Item | Value |
| :--- | :--- |
| `claire.db` schema version | 76 (`_migrate_v76_federated_servers`) |
| `client.db` schema version | No change (14) |
| Internal API contract version (Claire and sidecar) | `1.29` |

### 14.2 Store Layer (unit FS1)

`src/claire/federation/known_servers.py` (the module moves from `federation/knowledge/known_servers.py`; the old path goes). Table `federation_known_servers` with the columns of Section 6.5 and `read_requested_at REAL` (the admin asked for a read).

| Function | Contract |
| :--- | :--- |
| `note_contact(conn, domain, *, source, now, verified=True, inbound=False, added_by=None) -> tuple[KnownServer, bool]` | Takes the place of `note_server`. Makes the row or keeps it with its first `source`. `verified` sets `verified_at` when it is NULL. `inbound and verified` sets `last_contact_at` and ends `unavailable` (Section 7.1 item 4, `delivery_restarted_by = 'inbound'`). |
| `note_rejected(conn, domain, *, reason, verified, count, now) -> bool` | Section 6.2. Sets `last_rejected_at`, `last_rejected_reason`, adds `count` to `rejected_count`. Makes a row with the source `remote_rejected` when there is none. False when the limit of A4 stops a new row that is not verified. A verified refusal is an inbound contact for item 4 of Section 7.1 only when the rule is not `suspend`. |
| `record_delivery_results(conn, domain, *, succeeded, failed, last_success_at, last_failure_at, last_error, now) -> KnownServer` | Section 7.1 items 1 to 3. Makes a row with the source `local_delivery` when there is none. |
| `restart_delivery(conn, domain, *, by, now) -> bool` | Section 7.1 item 5. False when the server is not `unavailable`. |
| `availability(server) -> Literal["available", "failing", "unavailable"]` | Section 7.1. |
| `unavailable_domains(conn) -> list[str]` | In the order of the domain. |
| `is_claire(server) -> bool`, `claire_servers(conn) -> list[KnownServer]` | `software_name == "claire-bible"` and `server_actor_iri` is not NULL. |
| `lease_reads`, `record_read(..., server_actor_iri: str | None, user_count: int | None)`, `record_read_error`, `request_read(conn, domain, *, now=None) -> bool` | Section 6.4. |
| `remove_server`, `get_server`, `list_servers`, `server_view`, `add_default_server` | As now, with the new columns in the view. |
| `backfill_existing_data(conn, client, *, own_host, now) -> int | None` | Section 6.3 item 3, at the start of the `api` process. |

`src/claire/store/federation.py`. Table `federation_domain_moderation` (Section 8.2) and table `federation_server_purges (domain TEXT PRIMARY KEY, purged_at REAL NOT NULL)`.

| Function | Contract |
| :--- | :--- |
| `moderation_rule(conn, host) -> ModerationRule | None` | The rule of the host or of a parent domain with the highest severity (equal severities: the most specific one). `ModerationRule`: `domain`, `severity`, `reject_media`, `reject_reports`, `obfuscate`, `note`, `public_comment`, `created_at`, `created_by`, `updated_at`, `updated_by`. |
| `blocking_domain(conn, host) -> str | None` | As now: the domain of a rule with `suspend` that applies. |
| `limiting_domain(conn, host) -> str | None`, `rejects_media(conn, host) -> bool`, `rejects_reports(conn, host) -> bool` | From the rule that applies. `rejects_media` and `rejects_reports` are False with `suspend`. |
| `set_moderation_rule(conn, domain, *, severity, reject_media, reject_reports, obfuscate, note, public_comment, by, now) -> tuple[ModerationRule | None, ModerationRule | None]` | The rule before and after. A rule with `none` and no option is deleted (after: None). |
| `get_moderation_rule(conn, domain) -> ModerationRule | None`, `remove_moderation_rule(conn, domain) -> bool`, `list_moderation_rules(conn) -> list[ModerationRule]` | `get_moderation_rule` gives the rule stored for the domain, not a rule of a parent domain. |
| `obfuscated_domain(domain) -> str` | Section 8.4. |
| `server_rules(conn) -> dict` and `server_rules_etag(conn) -> str` | The answer of `GET /server-rules` (Section 14.3) and its entity tag. |
| `record_server_purge(conn, domain, *, now)`, `recent_server_purges(conn, *, now) -> list[tuple[str, float]]` | Rows older than one day go. |

`add_domain_block`, `remove_domain_block`, `list_domain_blocks`, and `domain_blocks_etag` go.

`src/claire/federation/moderation.py`: `limit_hides(conn, client, *, account_id: int | None, author_iri: str) -> bool`. True when a rule with `limit` applies to the host of the author and the account (None: a reader that is not signed in) has no accepted follow of the author in `federation_following`.

`src/claire/federation/server_purge.py` (units FS5 and FS6). The caller owns the two transactions and deletes the returned media files after the commits.

| Function | Contract |
| :--- | :--- |
| `suspend_cleanup(conn, client, domain, *, now) -> PurgeResult` | The deletions of `suspend` (Section 8.3) for the domain and its subdomains. |
| `reject_media_cleanup(client, domain) -> PurgeResult` | Section 8.4. |
| `purge_server(conn, client, domain, *, now) -> PurgeResult` | Section 9, for the domain only. Calls `record_server_purge`. |
| `server_counts(conn, client, domain) -> dict[str, int]` | The numbers that the console shows and that a purge deletes: the keys of `PurgeResult.deleted` without `server`, and `media_bytes`. |
| `suspend_counts(conn, client, domain) -> dict[str, int]` | The numbers that `suspend_cleanup` deletes for the domain and its subdomains, without a deletion: the keys of `PurgeResult.deleted`, and `media_bytes`. |
| `delete_media_files(settings, store_keys) -> int` | Deletes the media files after the two commits of the caller. |

`PurgeResult`: `deleted: dict[str, int]` (keys: `followers`, `following`, `timeline_items`, `opinions`, `reactions`, `quote_authorizations`, `notifications`, `media_entries`, `client_tasks`, `knowledge_bases`, `listed_documents`, `kb_followers`, `kb_follows`, `offers`, `grants`, `outbox_tasks`, `journal_rows`, `renditions`, `document_copies`, `server`) and `media_store_keys: list[str]`.

### 14.3 Internal API (contract 1.29)

All routes are sealed models, as the routes that exist.

| Route | Shape |
| :--- | :--- |
| `GET /config` | `domain_blocks_etag` becomes `server_rules_etag`. |
| `GET /server-rules` (in place of `/domain-blocks`) | `{"suspended": [domain], "unavailable": [domain], "reject_media": [domain], "purged": [{"host", "at"}]}`, each list in the order of the domain. A rule domain covers its subdomains; `unavailable` and `purged` are exact hosts. |
| `POST /server-contacts` | `{"contacts": [{"host", "reason", "verified": bool, "count": int, "last_at": float}]}` (1 to 200 items). Answer `{"stored": int, "skipped": int}`. |
| `POST /delivery-results` | `{"results": [{"host", "succeeded": int, "failed": int, "last_success_at": float or null, "last_failure_at": float or null, "last_error": text or null}]}` (1 to 200 items). Answer `{"recorded": int, "unavailable": [host]}`: the hosts that this report made `unavailable`. |
| `POST /delivery-gone` | `{"inbox", "status": int or null, "reason": "http" or "circuit-breaker-ttl", "actor_ids": [iri]}`. Answer `{"removed_followers": int}`. |
| `POST /knowledge-server-reads` (the route that exists) | `server_actor` can be null with `ok` true (a server that is not a Claire server). New field `user_count`: int or null. |

Sidecar: a host in `unavailable` gets no delivery; a host in `suspended` is handled as a blocked domain now; for each entry of `purged` that is newer than the last one that the sidecar handled, the sidecar deletes the circuit state of the host and the cache entries that it can find by the host.

### 14.4 File Scopes of the Parallel Units

| Unit | Files |
| :--- | :--- |
| Store (FS1) | `store/db.py`, `store/federation.py`, `federation/known_servers.py`, `federation/moderation.py`, the changes of names in each importer, `SCHEMA_VERSIONING.md` |
| Sidecar (sidecar parts of FS2, FS3, FS4, FS6) | `sidecar/fedify/**` |
| Wiring (Claire parts of FS2, FS3, FS4; the checks of `limit` and of reports in the inbox paths) | `api/federation_routes.py`, `api/knowledge_federation_internal.py`, `federation/knowledge/*.py` (the calls of `note_contact`), `federation/remote_renditions.py`, `api/routes/public_observatory.py` |
| Effects and purge (FS5, FS6) | `federation/server_purge.py`, `federation/opinions.py`, `federation/media_proxy.py`, the `limit` rule of the knowledge federation, the media and notification stores |
| Admin and console (FS7) | `api/accounts_routes/federation_servers.py` (new; the admin parts of `knowledge_federation.py` and `federation.py` move), `api/security.py`, `console_federation_panels.py`, `console_admin.js`, `en.json`, `ko.json` |
