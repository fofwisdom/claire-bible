# Response Time

Basis: the commit that adds this document (2026-12-12) · Readers: agents that change request handling, page delivery, client data loads, or the measurement of response times.

This document tells what the code does now to keep the response of each control of the website short, and how the response time is measured. Anchors are file paths and symbol names. Evidence tags follow [`PRINCIPLES.md`](../PRINCIPLES.md) F1: [code], [measured], [decision], [unverified].

## 1. Target

- **[decision]** Each function control (button) of the website responds within 250 ms.
- **[code] Reading of the target in the implementation.** A control whose work the server does alone (a read, a small write, a change of page) shows its result within 250 ms. A control whose work needs a language model, a fetch from another server, or a media conversion cannot end in 250 ms: it shows a visible acknowledgement within 250 ms (§6). The budget value 250 ms is `DEFAULT_BUDGET_MS` in `src/claire/ops/request_latency.py`.

## 2. Measurement

| Means | What it measures | Where |
| :--- | :--- | :--- |
| Access line | The time of each request in the API process | `SafeAccessLogMiddleware` (`src/claire/api/security.py`), logger `claire.api.access`, file `<log directory>/claire/api.log` |
| Interaction line | The time of each control response in the browser: first visible change and complete response | `src/bible/static/js/interaction_timing.js`, logger `claire.web.interaction`, same file (§6) |
| Summary | Totals (`requests` and `requests_excl_health`), daily trend (`by_day`), last 24 hours (`recent_24h`), since latest API start (`since_restart`), each route, bursts of requests (page views), repeated routes in a burst, each control, all against the budget | `claire request-latency [--days N] [--budget-ms <ms>] [--json]` (`src/claire/ops/request_latency.py`); member `diagnostics/request_latency.json` of the server-wide Support Bundle |
| Event loop and host | Loop lag, memory, load | `claire/host-api.log` (`src/claire/ops/host_runtime.py`) |

The format of the lines, the route labels, the burst rule, and the keys of the summary are in [`TELEMETRY.md`](TELEMETRY.md) §3.9. The access line does not have the time of the edge service, of the network, and of the browser; the interaction line has them.

## 3. Request cost in the API process

### 3.1 DB change token [code]

`db_change_token(db_file)` (`src/claire/store/db.py`) gives a value that changes when a connection of this process or of another process commits a change to the DB file, or when another file takes the place of the DB file. The token is the device and the inode of the file, the number of the change watch, and `PRAGMA data_version` of that watch. A change watch is a read-only connection for the file that stays open (`_change_watches`, at most `_CHANGE_WATCH_LIMIT` files). `data_version` of a connection changes only for a commit of another connection that changed the DB; a read does not change it. The cost of one call is one `stat` and one PRAGMA [measured: 3.75 µs, 2026-12-12].

Rules for a cache that uses the token:

- Get the token before the read of the DB, and keep it with the value. Use the value only while a new token is equal. `None` (no file, or the read failed) means: read the DB.
- Cache only a value that is a function of the rows of that one DB file and of values in the cache key. A value that also needs another DB file, a file on disk, or the current time must not use the token alone.

Side effects [measured]: while a watch is open, the `-wal` and `-shm` files of the DB stay on the disk, also after the other connections close (a read-only connection cannot make the last checkpoint). `PRAGMA journal_mode=DELETE` on a watched file fails with "database is locked"; the product sets that mode only on a backup destination. A commit to `claire.db` at each request makes the caches of §3.2 read again at each request: `validate_oauth_binding` (`src/claire/store/accounts.py`) writes `oauth_tokens.last_used_at` when the last use of an OAuth token is 1 s or more ago, thus the requests of an MCP or agent client do that [code]. A browser session writes only at half of its life time.

### 3.2 Caches on the token [code]

| Cache | Value | Before |
| :--- | :--- | :--- |
| `SqliteNamespaceDirectory._current` (`src/claire/api/namespace.py`) | The snapshot of accounts, user name tombstones, knowledge bases, and the server mode | The snapshot was read again about 3 times for each request |
| `KnowledgeBaseManager.reload` (`src/claire/store/knowledge_base.py`) | The rows of `knowledge_bases` | Each read method read all rows: about 4 times for each request. A legacy input (`themes.json`, `themes/*/claire.db`) is now read at the first load after the next DB change |
| `IngestServicePool.get_service` (`src/claire/ingest/service.py`, `_provider_context_state`) | The ingest service of a knowledge base with the provider context of the account. The state is the token of `claire.db`, the provider settings, and the key rows of the account in `auth.db` (`provider_keys.key_rows_state`, no decryption) | Each request that used the service resolved the provider context: a key decryption, a record in `provider_key_decryptions`, and a write to `auth.db` |
| `_GRAPH_BODIES` (`DbBodyCache`, `src/claire/api/response_cache.py`, used by `get_graph` in `src/claire/api/v1/graph.py`) and `graph_body_cache` (`src/claire/api/server.py`, used by `graph_data` on `GET /graph`) | The finished JSON body of a knowledge base graph for one key: file, knowledge base, each request parameter, each permission result, the viewer account (for `get_graph`), the locale. At most 48 MiB, least recently used first out. Uses two-tier revalidation (`peek`, `get_or_revalidate`, and `put` with `secondary_token`): `db_change_token` on the event loop, then `graph_content_token` / `graph_content_token_from_conn` (`src/claire/store/db.py`) in a worker thread | Each request built the body; later, any non-graph write (such as `document/seen`, `document/pin`, or `oauth_tokens.last_used_at`) invalidated the graph cache |
| `kb_collection_cache` (`DbBodyCache`, 8 MiB, `kb_collection_route` in `src/claire/api/server.py`) | The `ETag` and finished JSON body of `GET /kb` for the `claire.db` and `auth.db` change tokens, namespace, origin, filters, paging, viewer account, scope, and provider identity | Each `200` and `304` request rebuilt the payload and ran per-KB queries; cold builds now batch counts and metadata in SQL |
| `documents_list_cache` (`DbBodyCache`, 16 MiB, `documents_list_route` in `src/claire/api/server.py`) | The finished JSON body of `GET /documents` for the `claire.db` change token, knowledge base, visibility and source flags, and query parameters | Each request queried and built the document page |
| `contributions_cache` (`DbBodyCache`, 8 MiB, `handle_account_contributions` in `src/claire/api/contributions_routes.py`) | The `ETag` and finished JSON body of `GET /api/contributions` for the `claire.db` change token, account, origin, collection URL, paging, and auth scope | Each `200` and `304` request ran N+1 lookups per contribution and offer; cold builds now batch queries across documents, accounts, revisions, offers, remote KBs, and outbox rows |

A route that only reads the knowledge base uses `_get_theme_settings(request)` (`src/claire/api/server.py`): the part of `_get_theme_ctx` without the ingest service. Such a route prepares no provider context.

The provider context that the pool keeps does not see these changes: the state of the master key, and the seal of a key row of the old rule (`key_version` 201). A service that was blocked by `ProviderKeyRejected` stays blocked until `claire.db` or the key row changes.

### 3.3 Compression [code]

`CompressionMiddleware` (`src/claire/api/compression.py`) is in `wrap_public_web_app` inside the access log, thus `duration_ms` has the time of the compression. The rules (gzip level 4, 1 KB to 16 MiB, text media types, only an answer with `Content-Length`, `Vary: Accept-Encoding`, `ETag` not changed) are in the module text. The edge service sends the answer of Claire without a change (`ops/edge/nginx.conf`), thus the compression is in Claire.

A route that sends a request through the public application again and reads the body (`_dispatch_workspace` in `src/claire/api/server.py`) must send the inner request without `Accept-Encoding`.

### 3.4 Connection option [code]

The TCP listeners of the API get `TCP_NODELAY` (`sock.setsockopt` in the start code of `src/claire/api/server.py`); each accepted connection gets the option from its listener. Without it, each request after the first one on a connection took 40 ms more: the body segment waited for the acknowledgement of the header segment [measured: 48 ms → 4 ms for a 3 ms request on one connection, 2026-12-12]. The Unix socket of the edge listener has no such wait.

### 3.5 Browser catalog text [code]

`browser_catalog_json` (`src/claire/i18n/catalog.py`) makes the JSON text of one locale and one scope one time for each process.

## 4. Page delivery [code]

The workspace page, the syndication page, and the shared document page name page bundles with a hash in the address; a browser gets a bundle one time for each release. The detail is in [`GRAPH_ENGINE.md`](GRAPH_ENGINE.md) §15.2 and §15.3. The page of a request has the markup, the values of the request, and the i18n catalog. On initial load of the syndication and workspace views, `GET /kb`, `GET /api/contributions`, `GET /documents`, and `GET /graph` serve cached responses (and `304 Not Modified` on `/kb` and `/api/contributions` without DB work when the `ETag` matches) via the caches of §3.2.

## 5. Client data loads [code]

One view of the workspace page sends each read one time. The places that keep that true:

- `fetchWorkspaceHome` (`src/bible/static/js/user_home_ap.js`): no load before the workspace decided the scope of the session; a load of the same key that is in flight serves the later draws of the home view; only the newest load draws. A forced load (after a write) always sends new requests.
- `renderHomeThemes` (`src/bible/static/js/app.js`): `homeThemesRequest` holds the request in flight.
- `stats`: the first scope decision uses the request of the start code (`bootStatsRequest`); `enterHome` waits for the request that its own `setCenterView` call started.
- `sharedDocJson(key, load)` (`app.js`, used by `reader.js`): one request for one document while it is in flight. Nothing is kept after the answer.
- `pollTimeline(true)` at the start of `syndication_client.js` does not load the quotes that `Compose.init()` loads at the same time.
- `pollForUpdates` (`app.js`): a hidden page with no ingest to follow sends no request; the `visibilitychange` listener polls when the page shows again.

No client code keeps an answer for a time: a helper holds only a request that is in flight.

## 6. Interaction timing and acknowledgement

- **[code] Recorder.** `src/bible/static/js/interaction_timing.js` (global `ClaireInteractionTiming`) is in the three page bundles and in each server template with controls (`console_shell.html`, the public pages, `private_profile.html`, `note_item.html`). It makes one record for each `click` on a control and for each `change` of a `select`, and one `navigation` record for each page load. The exact method for `ack_ms` (first visible change) and `duration_ms` (complete response: no request of the control in flight and 100 ms without a new one) is in the header of the file and in [`TELEMETRY.md`](TELEMETRY.md) §3.9.
- **[code] Privacy.** A record has the label of the control (tag name plus id, `data-action`, `name`, or first class; no text, no value, no `href`) and paths without a query string. The server changes each path into a route label before it writes the line.
- **[code] Route.** `POST /api/interaction-timing` (`src/claire/api/routes/interaction_timing.py`) checks each record and writes one line of the logger `claire.web.interaction` for each. It writes no DB row. Records of a request without a signed-in account are dropped (answer 204): an anonymous client must not be able to fill the log. An anonymous page view still sends one request, because no page value tells the script if an account is signed in.
- **[code] Acknowledgement.** When a control still has a request in flight 150 ms after the event, the recorder shows a progress bar at the top edge of the viewport (`.claire-interaction-progress` in `src/bible/static/css/theme.css`) and sets `aria-busy="true"` on the control, until the response is complete. Thus a control whose request is slow shows a visible change within the budget [measured in `e2e/interaction_timing.spec.js`: `ack_ms` 160 for a request of 600 ms]. The bar counts as the first visible change of the record; `duration_ms` has the full time.
- **[code] Unread bodies and streams.** When a `fetch` promise fulfills with a non-streaming `Content-Type` (not `text/event-stream` or `application/x-ndjson`), `drainResponse` in `src/bible/static/js/interaction_timing.js` clones and drains the response body with a 25 ms Resource Timing grace window (`BODY_GRACE_MS`) so callers that read only `r.ok` or `r.status` do not wait for `HARD_LIMIT_MS` (30000 ms). Fire-and-forget callers in `src/bible/static/js/reader.js` (`markDocumentSeen`) and `src/bible/static/js/app.js` (`togglePin`, `toggleHide`, `confirmPurgeMatrix`) also cancel unused bodies directly, and `app.js` / `reader.js` coalesce concurrent graph and document refreshes. A request whose answer is a stream still holds the interaction until the stream ends or 30 s.
- **[code] Limits.** A navigation that a script starts after a DOM change is not linked to its click. Only Chromium was observed.
- **[code] Tests.** `tests/test_interaction_timing_route.py`, `e2e/interaction_timing.spec.js`.

## 7. Measured [measured, 2026-12-12]

Development computer (16 cores; about 2.5 to 3 times faster than the production host for one request), one API process, a knowledge base with 585 documents, 3544 entities, and 5645 relations. Median of 9 requests, milliseconds, new connection for each request.

| Request | Before | After |
| :--- | ---: | ---: |
| `GET /@{username}/` (workspace page) | 31.7 (1.6 MB) | 12.7 (60 KB gzip) |
| `GET /@{username}/stats` | 10.8 | 3.5 |
| `GET /@{username}/documents?limit=31…` | 12 | 6.7 |
| `GET /@{username}/home-profile` | 13.3 | 6.7 |
| `GET /@{username}/home-timeline` | 7.6 | 3.3 |
| `GET /api/me/ingest-queue` | 9.3 | 4.1 |
| `GET /api/v1/kbs/{kb}/graph` (2.17 MB JSON) | 241 | 10.6 (177 KB gzip); 110 for the first request after a DB change |
| A 3 ms request on a connection that is in use | 48 | 4 |

One view of the workspace page in Chromium: 32 data requests before, 19 after. `DOMContentLoaded` of the workspace page: 470 to 690 ms before (each view); after, about 440 ms for the first view of a release (the browser gets the bundles, and KaTeX, DOMPurify, and the fonts from other hosts) and 60 to 80 ms for each later view; the data of a later view is complete after about 230 ms. A later view of a console page: `DOMContentLoaded` 40 to 55 ms, data complete after 55 to 75 ms.

The production data that started the work (Support Bundle of 2026-12-12, 3 CPUs, 3380 requests in 6 hours): p50 46.7 ms, p95 70.3 ms, p99 262.6 ms, 38 requests over 250 ms; one page view sent 25 to 50 requests in a burst, with the same route 3 to 5 times. The numbers of the production server after this change are **[unverified]**: read them with `claire request-latency` or a new Support Bundle.

## 8. Known limits

- The i18n catalog is in each page (174 KB to 360 KB before compression): `t()` works before all network requests ([`I18N.md`](I18N.md)).
- A file of `/static/` that is not a page bundle has an address without a version and no `Cache-Control`. The browser decides how long it keeps the file; after a release it asks again for each file of a console page.
- The pages load fonts from Google Fonts. Their response times are not under the control of the server. KaTeX and DOMPurify come from this server (`src/bible/static/vendor/`) since 2026-12-14; before, they came from `unpkg.com`.
- `get_kb_manager(settings)` makes a new manager for each call (1.2 ms on the development computer); about 40 call sites use it.
- Two-tier `graph_content_token` revalidation keeps `_GRAPH_BODIES` and `graph_body_cache` valid across non-graph writes (`document/seen`, `document/pin`, `oauth_tokens.last_used_at`), while `kb_collection_cache`, `documents_list_cache`, and `contributions_cache` still invalidate on any commit to `claire.db` (`kb_collection_cache` also invalidates on `auth.db` commits).
- `graph_content_token` with `include_layers=True` hashes cross-layer bridge, theme, and cross-KB target tables to prevent stale layer views, so a cross-KB graph edit invalidates layered graph caches.
- `request_latency.py` (`by_day`, `recent_24h`, `since_restart`, `requests_excl_health`) reads only uncompressed log files still on disk (`since_restart` requires `host-api.log` start records).
- The three document lists of the home view (`documents` with three queries) and the five count requests of the home stage strip are separate requests.
- Console pages and `/syndication` ask for `/stats` and get a redirect (308) to the path with the user name: two requests for one answer.
- A control whose work needs a language model, another server, or a media conversion has only the acknowledgement of §6 within the budget.
- Shorter response times showed two things that depended on slow requests: the merge job runners of one process ran at the same time (corrected with `_MERGE_JOB_RUN_LOCK`, [`THEMES.md`](THEMES.md)), and one E2E spec read the address of the permalink workspace before the reader opened. Code or a test that depends on the order of two requests can fail more often now.
