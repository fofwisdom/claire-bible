# Private Network Federation Allowlist Design

- Status: Implemented (Contract 1.39; verified across backend, Fedify sidecar, media proxy, and `/admin/federation` console UI — see [`docs/implementation/FEDERATION.md`](../implementation/FEDERATION.md) Section 39)
- Scope: Admin-managed FQDN allowlist for private-network ActivityPub federation (Fedify sidecar) and remote media proxy (Claire backend), bounded Related Host Discovery, and blocked-subdomain feedback notices.
- Principles: `docs/PRINCIPLES.md` (`A4`, `B1`, `B2`, `B4`, `C1`, `C2`, `C4`, `G1`, `G2`), `AGENTS.md` (Console UI rules), and Fedify sidecar security rule `FS1`.

---

## 1. Purpose and Owner Decisions

Claire Bible blocks all requests to private network addresses by default to prevent Server-Side Request Forgery (SSRF). Self-hosted deployments inside corporate intranets, homelabs, or mesh VPNs (such as Tailscale or WireGuard) need to federate with ActivityPub servers that resolve to RFC 1918, CGNAT, or IPv6 ULA addresses without disabling global SSRF protection.

All five owner decisions are fixed as follows:

1. **Decision 1a — Default Exact FQDN Matching and Related Host Discovery**:
   - Each allowlist entry matches only the exact normalized ASCII FQDN by default (for example, `ap.internal.example`).
   - The Admin UI provides a **Related Host Discovery** action where the administrator enters an FQDN or handle (`@user@fqdn`).
   - The sidecar executes one bounded discovery pass in strict sequence: `host-meta` -> `webfinger` -> `nodeinfo` -> `actor` (when a handle resolves an actor URL).
   - Discovery never adds hosts automatically. It returns candidate FQDNs with their discovery sources, DNS IP class, and current allowlist state so the administrator confirms individual checkboxes explicitly.
   - During the bounded discovery pass, private-network fetches are permitted only for the target FQDN (`seed_host`), its strict subdomains (`*.seed_host`), and already-allowlisted hosts. Loopback, link-local, cloud metadata (IMDS), unspecified, multicast, and arbitrary third-party private hosts remain strictly blocked.
2. **Decision 1b — Optional Per-Entry Subdomain Toggle (Default OFF)**:
   - Each allowlist entry stores `include_subdomains: boolean` with default `false`.
   - When an administrator explicitly turns `include_subdomains` ON (for dedicated ActivityPub sub-zones such as `fedi.corp.local`), both `fedi.corp.local` and any strict subdomain (`*.fedi.corp.local`) match.
3. **Decision 1c — Blocked-Subdomain Notice and One-Click Add (Auxiliary)**:
   - When the Fedify sidecar or the Claire remote media proxy blocks a request whose host resolves to a permitted private IP range and whose hostname is a strict subdomain of an existing allowlisted FQDN with `include_subdomains=false`, the component records the blocked host (deduplicated and rate-limited).
   - The Admin UI shows these notices in a bounded list with one-click **Add host** and **Dismiss** / **Clear all** actions.
   - Why strict subdomain only: matching arbitrary sibling domains under a shared parent suffix (such as `other.corp.local`) would cause noise and false positives on shared zones. Sibling hosts are discovered safely through Related Host Discovery (Decision 1a).
4. **Decision 2 — Strict IP Range Policy**:
   - For matching allowlisted FQDNs only, permit RFC 1918 (`10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`), CGNAT / Tailscale (`100.64.0.0/10`), and IPv6 ULA (`fc00::/7`), including IPv4-mapped IPv6 (`::ffff:0:0/96`) wrapping those IPv4 ranges.
   - Always block loopback, link-local / cloud metadata IMDS, unspecified, multicast, broadcast, documentation, benchmarking, and other non-public ranges—even for allowlisted FQDNs and even during discovery.
   - For non-allowlisted hosts, keep default-deny blocking for all non-public IP addresses.
   - Reject IP literals, wildcards, schemes, paths, ports, credentials, single-label names, `localhost` / `*.localhost`, and this server's own `canonical_origin` or `handle_host` as allowlist entries.
5. **Decision 3 — Media Proxy Integration**:
   - `src/claire/federation/media_proxy.py` honors the admin-managed private network FQDN allowlist (including `include_subdomains`) and enforces the same strict no-loopback and no-IMDS rule. It does not route admin allowlist entries through `src/claire/ingest/fetchers/http.py::check_ip_safety` allowlist matching, because that legacy ingest matcher permits loopback addresses when a host matches `CLAIRE_PRIVATE_NETWORK_ALLOWLIST`.

---

## 2. Mermaid Data Graphs

### 2.1 Graph 1 — End-to-End Architecture and Data Sync

```mermaid
flowchart LR
    Admin["Admin Browser (/admin/federation)"] -->|"GET/POST/PATCH/DELETE /api/admin/federation/private-allowlist*"| ClaireAPI["Claire API (federation_private_allowlist.py)"]
    ClaireAPI -->|"Read/Write JSON (version 1)"| SettingsDB[("claire.db server_settings[federation_private_allowlist]")]
    ClaireAPI -->|"Write audit rows"| AuditDB[("auth.db admin_audit")]
    ClaireAPI -->|"Read/Prune/Dismiss (A4)"| BlockedFile[("data/run/federation_private_blocked.json")]
    ClaireAPI -->|"HMAC GET /internal/discover-hosts"| SidecarInternal["Fedify Sidecar Internal Handler"]
    SettingsDB -->|"Read entries + compute ETag"| InternalAPI["Claire Internal API (/internal/federation/v1)"]
    InternalAPI -->|"GET /config (5s cache, server_rules_etag)"| Sidecar["Fedify Sidecar (Deno)"]
    InternalAPI -->|"GET /server-rules (on ETag change)"| Sidecar
    Sidecar -->|"POST /private-blocked (60s + 5s debounce)"| InternalAPI
    InternalAPI -->|"Merge & cap (max 50, 24h TTL)"| BlockedFile
    SettingsDB -->|"Read allowlist per fetch"| MediaProxy["Claire MediaProxy (media_proxy.py)"]
    MediaProxy -->|"Record blocked subdomain"| BlockedFile
    Sidecar -->|"Loopback -> SSRF Guard -> realFetch"| RemoteAP["Private/Public ActivityPub Peers"]
    MediaProxy -->|"Per-hop check_media_address"| RemoteMedia["Private/Public Remote Media Hosts"]
```

### 2.2 Graph 2 — Per-Hop SSRF Verdict Flow (Deno Sidecar and Python Media Proxy)

```mermaid
flowchart TD
    Start["Outbound Request or Redirect Hop (URL)"] --> Parse["Parse URL: check http/https scheme and non-empty hostname"]
    Parse -->|"Invalid scheme or host"| DenyInvalid["DENY (invalid URL)"]
    Parse -->|"Valid"| OwnCheck{"Own canonical_origin or handle_host? (Sidecar loopbackFetch)"}
    OwnCheck -->|"Yes"| InProcess["Handle in-process (no network)"]
    OwnCheck -->|"No"| DevSwitch{"Dev global switch active? (CLAIRE_ENVIRONMENT=development AND CLAIRE_ALLOW_PRIVATE_NETWORKS=true)"}
    DevSwitch -->|"Yes"| AllowDev["ALLOW (development test bypass)"]
    DevSwitch -->|"No"| DNS["Resolve ALL IPs (A + AAAA, verbatim)"]
    DNS -->|"DNS error or empty"| DenyDNS["DENY (dns error)"]
    DNS -->|"IP list"| Unwrap["Unwrap IPv4-mapped IPv6 (::ffff:0:0/96) and classify every IP"]
    Unwrap --> AnyProhib{"Any IP in strictly_prohibited? (loopback, IMDS, link-local, multicast, unspecified, reserved)"}
    AnyProhib -->|"Yes"| DenyProhib["DENY immediately (never allow, never record blocked-subdomain)"]
    AnyProhib -->|"No"| AllPublic{"All IPs in public?"}
    AllPublic -->|"Yes"| AllowPub["ALLOW (public internet)"]
    AllPublic -->|"No (at least one permitted_private)"| IsLiteral{"Hostname is IP literal?"}
    IsLiteral -->|"Yes"| DenyLit["DENY (IP literals never match FQDN allowlist)"]
    IsLiteral -->|"No"| MatchAllow{"Matches allowlist? (exact host OR include_subdomains=true parent)"}
    MatchAllow -->|"Yes"| AllowPriv["ALLOW (permitted private FQDN)"]
    MatchAllow -->|"No"| ParentCheck{"Strict subdomain of allowlisted host with include_subdomains=false?"}
    ParentCheck -->|"Yes"| RecordBlocked["Record blocked-subdomain event (deduplicated, rate-limited)"]
    RecordBlocked --> DenyPriv["DENY (throw UrlError / blocked_address)"]
    ParentCheck -->|"No"| DenyPriv
```

### 2.3 Graph 3 — Bounded Related Host Discovery Pipeline

```mermaid
flowchart TD
    Input["Admin submits FQDN or @user@fqdn"] --> Validate["Validate target (reject IP literal, localhost, own host; 10 req/min rate limit)"]
    Validate -->|"Invalid"| Err400["Return 400 or 429"]
    Validate -->|"Valid"| CallSidecar["Claire calls HMAC GET /internal/discover-hosts?target=..."]
    CallSidecar --> Scope["Build Discovery Scope: seed_host + *.seed_host + persistent allowlist (deadline 15s, max 8 HTTP requests, 5s/req, max 3 redirects, 256 KiB/body)"]
    Scope --> Step1["Step 1: GET /.well-known/host-meta on seed_host -> extract lrdd template host"]
    Step1 --> Step2{"Handle given? (@user@seed_host)"}
    Step2 -->|"Yes"| WF["Step 2: GET WebFinger JRD (template if in scope else /.well-known/webfinger) -> extract link hosts and self actor URL"]
    Step2 -->|"No"| Step3["Step 3: GET /.well-known/nodeinfo on seed_host -> follow schema 2.1/2.0 href if in scope -> extract software and href host"]
    WF --> Step3
    Step3 --> Step4{"self actor URL found AND host in discovery scope?"}
    Step4 -->|"Yes"| Actor["Step 4: GET actor document (retry once signed with server actor on 401) -> extract id, inbox, sharedInbox, icon, image, publicKey hosts"]
    Step4 -->|"No"| Classify["Deduplicate candidate hosts (max 32) and run DNS-only IP classification on each host"]
    Actor --> Classify
    Classify --> Enrich["Claire enriches candidates with already_allowed, selectable, and reason"]
    Enrich --> UI["Admin UI renders checkboxes (checked by default only for ip_class=private and selectable=true; NEVER auto-added)"]
    UI --> Confirm["Admin explicitly clicks Add selected hosts -> POST /api/admin/federation/private-allowlist (reauth + audit)"]
```

### 2.4 Graph 4 — Blocked-Subdomain Feedback Loop

```mermaid
sequenceDiagram
    participant Peer as Remote Private Peer
    participant Sidecar as Fedify Sidecar
    participant Claire as Claire Internal API
    participant File as data/run/federation_private_blocked.json
    participant Admin as Admin UI (/admin/federation)

    Sidecar->>Peer: Outbound fetch/delivery to media.ap.internal.example (10.0.1.5)
    Note over Sidecar: ssrfGuardFetch denies private IP; detects parent ap.internal.example (include_subdomains=false)
    Sidecar->>Sidecar: Buffer {host, parent_host, context, count, last_at} (max 50 hosts)
    Sidecar->>Claire: POST /internal/federation/v1/private-blocked (5s debounce or 60s report)
    Claire->>Claire: Verify parent_host against server_settings allowlist
    Claire->>File: Atomic merge (max 50 entries, 24h TTL)
    Admin->>Claire: GET /api/admin/federation/private-allowlist
    Claire-->>Admin: Return entries + blocked_events
    Admin->>Claire: Click "Add host" -> POST /api/admin/federation/private-allowlist
    Claire->>Claire: Save media.ap.internal.example in server_settings + write admin_audit
    Claire->>File: Auto-prune newly allowed host from blocked_events
    Sidecar->>Claire: GET /internal/federation/v1/config (5s poll) -> new server_rules_etag
    Sidecar->>Claire: GET /internal/federation/v1/server-rules -> updated private_allowlist
    Note over Sidecar: Subsequent requests to media.ap.internal.example succeed
```

---

## 3. Shared FQDN Normalization and IP Classification Policy

Both Python (`src/claire/federation/private_network.py`) and Deno TypeScript (`sidecar/fedify/src/private_network.ts`) MUST implement the exact rules below.

### 3.1 FQDN Validation Rules

Function: `normalize_private_allowlist_host(raw: str) -> str` (Python) and `normalizeAllowlistHost(raw: string): string | null` (Deno).

1. Input must be a string. Strip leading/trailing whitespace, convert to lowercase, and strip at most one trailing dot (`.`).
2. Reject immediately if input contains any whitespace, scheme separator (`://`), slash (`/`), query (`?`), fragment (`#`), colon (`:`), at-sign (`@`), bracket (`[`, `]`), wildcard (`*`), or control character (`ord(ch) < 32` or Unicode categories `Cc`, `Cf`, `Zl`, `Zp`). Error code: `invalid_host`.
3. Reject IP literals (IPv4 dotted-quad or IPv6):
   - Parse with `ipaddress.ip_address` (Python) / `node:net::isIP` (Deno). Also reject numeric-only last label (e.g. `10.0.0.1` or integer IP `2130706433`). Error code: `ip_literal_not_allowed`.
4. Encode internationalized domain names to ASCII via IDNA (`encode("idna").decode("ascii")` in Python; `new URL("https://" + value).hostname` in Deno).
5. Enforce DNS syntax:
   - Total length `1..253` ASCII characters.
   - Must contain at least two labels (`"." in normalized`). Single-label names (such as `localhost`, `db`, `fedify`) are rejected with `invalid_host`.
   - Each label matches `^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$` (1..63 chars, no leading/trailing hyphen).
   - Reject `localhost` and any subdomain `*.localhost` with `invalid_host`.
6. Own-server rejection (checked at API boundary against `canonical_origin` host and `handle_host`):
   - Reject if `host == own_origin_host` or `host == own_handle_host`.
   - If `include_subdomains` is `true`, also reject if `own_origin_host` or `own_handle_host` ends with `"." + host` (prevents allowlisting a parent zone that covers this server itself).
   - Error code: `own_host_not_allowed`.

### 3.2 Allowlist Matching Semantics

Given normalized target `hostname` and allowlist entries `[{host, include_subdomains}, ...]`:

- **Matches allowlist** (`host_matches_allowlist`):
  - Returns `true` if `hostname` is not an IP literal AND there exists an entry `e` such that `hostname == e.host` OR (`e.include_subdomains is True` AND `hostname.endswith("." + e.host)`).
- **Blocked-subdomain parent lookup** (`find_blocked_parent`):
  - If `host_matches_allowlist(hostname, entries)` is `true`, return `None`.
  - Otherwise, find all entries `e` where `e.include_subdomains is False` AND `hostname.endswith("." + e.host)`.
  - Return the entry with the longest `e.host` (most specific parent), or `None` if no such entry exists.

### 3.3 Exact 3-Way IP Classification Table

Every resolved IP address is first normalized:
- Strip IPv6 zone identifier if present (for example `%eth0`); an address with a zone identifier is link-local and classified as `strictly_prohibited`.
- If the IPv6 address is in `::ffff:0:0/96` (IPv4-mapped IPv6), unwrap the lower 32 bits to its IPv4 address and classify using the IPv4 table below.

| Class | IPv4 CIDRs | IPv6 CIDRs | Behavior |
|---|---|---|---|
| `strictly_prohibited` | `127.0.0.0/8` (Loopback), `169.254.0.0/16` (Link-Local / IMDS), `0.0.0.0/8` (Unspecified), `224.0.0.0/4` (Multicast), `240.0.0.0/4` (Reserved + Broadcast `255.255.255.255/32`), `192.0.0.0/24` (IETF Protocol), `192.0.2.0/24` / `198.51.100.0/24` / `203.0.113.0/24` (Documentation), `198.18.0.0/15` (Benchmarking) | `::1/128` (Loopback), `::/128` (Unspecified), `fe80::/10` (Link-Local), `ff00::/8` (Multicast), `100::/64` (Discard), `2001:db8::/32` (Documentation), `2001:2::/48` (Benchmarking), `fec0::/10` (Deprecated Site-Local), `::/96` (IPv4-compatible), `64:ff9b::/96` / `64:ff9b:1::/48` (NAT64), `2002::/16` (6to4), `2001::/32` (Teredo), and any other non-global IPv6 outside `fc00::/7` | **ALWAYS BLOCKED**, even for allowlisted FQDNs and during discovery. Never triggers a blocked-subdomain notice. |
| `permitted_private` | `10.0.0.0/8` (RFC 1918), `172.16.0.0/12` (RFC 1918), `192.168.0.0/16` (RFC 1918), `100.64.0.0/10` (RFC 6598 CGNAT / Tailscale) | `fc00::/7` (RFC 4193 Unique Local Address, covers `fc00::/8` and `fd00::/8`) | **ALLOWED ONLY** when `hostname` matches an active allowlist entry (or discovery scope during bounded discovery). Blocked otherwise; records a blocked-subdomain event if `find_blocked_parent` matches. |
| `public` | All remaining globally routable unicast IPv4 addresses | All remaining globally routable unicast IPv6 addresses (`2000::/3` minus prohibited sub-ranges above) | **ALLOWED** for all valid hosts (subject to domain moderation rules). |

### 3.4 Multi-Record DNS Evaluation Rule

When DNS resolution returns multiple addresses (`A` and `AAAA` records):

1. If DNS fails or returns zero addresses -> **DENY** (`dns_failure` / `UrlError(..., "dns")`).
2. If **any** resolved IP is `strictly_prohibited` -> **DENY** immediately (`prohibited_ip` / `UrlError(..., "disallowed")`).
3. Else if **all** resolved IPs are `public` -> **ALLOW**.
4. Else (at least one IP is `permitted_private` and zero IPs are `strictly_prohibited`):
   - If `hostname` matches the allowlist (or discovery scope) -> **ALLOW**.
   - Else -> **DENY** (`blocked_private_host` / `UrlError(..., "disallowed")`). If `find_blocked_parent(hostname, allowlist)` returns a parent entry, record a blocked-subdomain event.

---

## 4. Storage Contracts

### 4.1 Persistent Allowlist in `claire.db` (Zero Schema Migration)

The allowlist is stored in the existing `server_settings` table of `claire.db` using the same pattern as `federation_reading` (`src/claire/store/federation_client.py`):

- Key constant: `PRIVATE_ALLOWLIST_KEY = "federation_private_allowlist"`
- Maximum entries: `PRIVATE_ALLOWLIST_MAX_ENTRIES = 100`
- Maximum note length: `PRIVATE_ALLOWLIST_NOTE_MAX_LENGTH = 200` (stripped; control characters `Cc`, `Cf`, `Zl`, `Zp` rejected)
- JSON value stored in `server_settings.value`:

```json
{
  "version": 1,
  "entries": [
    {
      "host": "ap.internal.example",
      "include_subdomains": false,
      "note": "Internal Mastodon instance",
      "created_at": 1800000000.0,
      "created_by": 1,
      "updated_at": 1800000000.0,
      "updated_by": 1
    }
  ]
}
```

Storage invariants:
- When the key is absent, `get_private_allowlist(conn)` returns `[]`.
- If the stored JSON is corrupted or invalid, `get_private_allowlist(conn)` raises `RuntimeError` (Principle C1: fail closed, never guess).
- `entries` is always persisted sorted lexicographically by `host` ascending.
- `server_settings.updated_at` and `server_settings.updated_by` record the last modification timestamp and admin account ID.
- All writes happen inside one short transaction on `claire.db`.

### 4.2 Ephemeral Blocked-Subdomain Store (`data/run/federation_private_blocked.json`)

To comply with Principle `A4` (observability and diagnostic records must not create tables in `claire.db`), blocked-subdomain notices are stored in an ephemeral runtime file under `data/run/`, using the same atomic temp-file + `os.replace` pattern as `HEARTBEAT_FILE` (`data/run/federation_heartbeat.json`):

- Path: `PRIVATE_BLOCKED_FILE = Path("run") / "federation_private_blocked.json"`
- Limits:
  - `PRIVATE_BLOCKED_MAX = 50` entries (ring-buffer eviction by oldest `last_seen_at` when full)
  - `PRIVATE_BLOCKED_TTL_SECONDS = 86400.0` (24 hours; entries with `now - last_seen_at > 86400.0` are pruned on read and write)
- Stored JSON schema:

```json
{
  "version": 1,
  "events": [
    {
      "host": "media.ap.internal.example",
      "parent_host": "ap.internal.example",
      "source": "sidecar",
      "context": "fetch",
      "count": 3,
      "first_seen_at": 1800000050.0,
      "last_seen_at": 1800000100.0
    }
  ]
}
```

Privacy and hygiene invariants:
- Never store raw URLs, paths, query parameters, IP addresses, HTTP headers, or request bodies.
- Deduplicate by normalized `host` (lowercase ASCII FQDN).
- On read (`read_private_blocked`), return events sorted by `last_seen_at` descending, filtered to non-expired events whose `host` is not currently allowed and whose `parent_host` is still in the allowlist with `include_subdomains=false`.
- On any allowlist addition, update (`include_subdomains: false -> true`), or removal, call `prune_allowed_blocked` so stale notices disappear immediately.
- Use an in-process `threading.Lock` around read-modify-write + atomic `os.replace` so concurrent internal API and media proxy writes never corrupt the JSON file.

---

## 5. Internal Federation API Contract (`CONTRACT_VERSION = "1.39"`)

Contract version bumps from `"1.38"` to `"1.39"` in both `src/claire/api/federation_routes.py` and `sidecar/fedify/src/internal_api.ts`. All models remain sealed (`extra="forbid"`, `strict=True` in Python; `sealed(...)` in Deno).

### 5.1 `GET /internal/federation/v1/server-rules` Extension

Add `private_allowlist` to `ServerRulesResponse` and `federation_store.server_rules(conn)`:

```json
{
  "suspended": ["blocked.example"],
  "unavailable": ["dead.example"],
  "reject_media": ["media.example"],
  "purged": [
    {
      "host": "purged.example",
      "at": 1800000300.0
    }
  ],
  "private_allowlist": [
    {
      "host": "ap.internal.example",
      "include_subdomains": false
    }
  ]
}
```

- `private_allowlist` entries are sorted by `host` ascending.
- `server_rules_etag(conn)` hashes the full `server_rules(conn)` JSON, so every allowlist add, toggle, or delete automatically rotates `config.server_rules_etag`.
- **Contract fixture rule**: `tests/fixtures/federation_contract/server_rules.json` MUST set `"private_allowlist": []` so existing sidecar tests using `fakeClaire()` continue to operate with an empty allowlist (default-deny). `config.json` and `heartbeat.json` update `contract_version` to `"1.39"`, and `config.json` updates `server_rules_etag` to match the new `server_rules.json` hash.

### 5.2 New Claire Internal Route: `POST /internal/federation/v1/private-blocked`

Used by the sidecar to report deduplicated blocked-subdomain events.

Request (`PrivateBlockedRequest`, sealed):

```json
{
  "events": [
    {
      "host": "media.ap.internal.example",
      "parent_host": "ap.internal.example",
      "context": "fetch",
      "count": 3,
      "last_at": 1800000100.0
    }
  ]
}
```

Field constraints:
- `events`: list of 1..50 `PrivateBlockedItem` (`PRIVATE_BLOCKED_REPORT_MAX = 50`).
- `host`: string 1..255 chars; normalized with `normalize_private_allowlist_host`. Invalid host, own host, or already-allowed host is skipped.
- `parent_host`: string 1..255 chars; Claire verifies `find_blocked_parent(normalized_host, current_allowlist)` from `claire.db` and skips the item if no `include_subdomains=false` parent matches.
- `context`: `Literal["fetch", "delivery", "webfinger", "key_fetch"]`.
- `count`: integer `1..100000`.
- `last_at`: float `0 <= last_at <= 4102444800.0` (clamped to `min(item.last_at, now)`).

Response `200` (`PrivateBlockedResponse`, sealed):

```json
{
  "stored": 1,
  "skipped": 0
}
```

Shared fixture: add `tests/fixtures/federation_contract/private_blocked.json` and document Contract `1.39` in `tests/fixtures/federation_contract/README.md`.

### 5.3 New Sidecar Internal Route: `GET /internal/discover-hosts`

Called by Claire over HMAC-SHA256 signed `federation_internal.sidecar_get` (same authentication and verification as `GET /internal/webfinger` and `GET /internal/lookup`).

- Request: `GET /internal/discover-hosts?target=<url-encoded FQDN or handle>`
- Authentication: `verifyInternalRequest(request, this.#serviceKey, this.#now())` (401 `Unauthorized` on failure, 405 on non-GET).
- Query validation:
  - `target` required, trimmed, 1..512 chars.
  - Accepted forms:
    - FQDN: `ap.internal.example`
    - Handle: `@alice@ap.internal.example`, `alice@ap.internal.example`, `acct:alice@ap.internal.example`
  - Reject invalid syntax, IP literals, single-label hosts, `localhost` / `*.localhost`, or own `canonical_origin` / `handle_host` with `400`.
- Execution caps (hard limits enforced in `sidecar/fedify/src/discover.ts`):
  - `DISCOVERY_DEADLINE_MS = 15_000` (total wall-clock deadline)
  - `DISCOVERY_REQUEST_TIMEOUT_MS = 5_000` (per HTTP request)
  - `DISCOVERY_MAX_REDIRECTS = 3` (manual redirects; each hop re-checked against discovery SSRF guard)
  - `DISCOVERY_MAX_BODY_BYTES = 262_144` (256 KiB per response body)
  - `DISCOVERY_MAX_REQUESTS = 8` (maximum outbound HTTP requests in one pass)
  - `DISCOVERY_MAX_CANDIDATES = 32` (maximum returned candidate entries)
- Discovery sequence:
  1. **`host_meta`**: `GET {scheme}://{seed_host}/.well-known/host-meta` (Accept: `application/xrd+xml, application/xml, text/xml`). Parse `<Link ...>` elements with `rel="lrdd"` and extract `template` URL host.
  2. **`webfinger`**: Only when a handle was provided (`skipped` when input was bare FQDN). If `host_meta` provided an `lrdd` template whose host is in discovery scope (`seed_host`, `*.seed_host`, or persistent allowlist), expand `{uri}` with `encodeURIComponent("acct:user@seed_host")`; otherwise use `{scheme}://{seed_host}/.well-known/webfinger?resource=...`. Parse JRD JSON (`application/jrd+json` or `application/json`), collect hosts of `links[].href` and `links[].template`, and record the first `rel="self"` ActivityPub link (`application/activity+json` or `application/ld+json`).
  3. **`nodeinfo`**: `GET {scheme}://{seed_host}/.well-known/nodeinfo`. Find link with `rel` equal to `http://nodeinfo.diaspora.software/ns/schema/2.1` or `2.0`. Record its `href` host; if in discovery scope, fetch the NodeInfo JSON document and extract `software.name` and `software.version`.
  4. **`actor`**: Only when step 2 found a `self` actor URL AND its host is in discovery scope (`skipped` otherwise). `GET {actor_url}` with `Accept: application/activity+json, application/ld+json; profile="https://www.w3.org/ns/activitystreams"`. If the response is `401` and request budget allows, retry once signed with the server actor key (`SERVER_ACTOR_ID`). Extract hosts from `id`, `inbox`, `endpoints.sharedInbox`, `icon` (`url`/`id`), `image` (`url`/`id`), and `publicKey.id`.
- For every unique candidate hostname (always including `seed_host` with source `"seed"`):
  - Perform DNS-only IP classification (no HTTP fetch for out-of-scope third-party hosts).
  - Return `ip_class`: `"private" | "public" | "prohibited" | "unresolved"`.

Response `200` (`application/json; charset=utf-8`, `Cache-Control: no-store`):

```json
{
  "target": "alice@ap.internal.example",
  "seed_host": "ap.internal.example",
  "software": {
    "name": "mastodon",
    "version": "4.3.0"
  },
  "steps": [
    { "step": "host_meta", "status": "ok", "host": "ap.internal.example" },
    { "step": "webfinger", "status": "ok", "host": "ap.internal.example" },
    { "step": "nodeinfo", "status": "ok", "host": "ap.internal.example" },
    { "step": "actor", "status": "ok", "host": "ap.internal.example" }
  ],
  "candidates": [
    {
      "host": "ap.internal.example",
      "sources": ["seed", "host_meta", "webfinger", "nodeinfo", "actor.id", "actor.inbox", "actor.sharedInbox"],
      "ip_class": "private"
    },
    {
      "host": "media.ap.internal.example",
      "sources": ["actor.icon", "actor.image"],
      "ip_class": "private"
    }
  ]
}
```

Step status enum: `"ok" | "skipped" | "not_found" | "blocked" | "error"`.
Source enum: `"seed" | "host_meta" | "webfinger" | "nodeinfo" | "actor.id" | "actor.inbox" | "actor.sharedInbox" | "actor.icon" | "actor.image" | "actor.publicKey"`.

---

## 6. Admin REST API Contract

Module: `src/claire/api/accounts_routes/federation_private_allowlist.py`, mounted by `src/claire/api/accounts_routes/__init__.py`.

### 6.1 Route Table and `ROUTE_POLICY`

All routes use `_system("admin", "none")` in `src/claire/api/security.py::ROUTE_POLICY` (including `HEAD` for `GET`). Static subpaths (`/discover`, `/blocked`) MUST be registered before `/{host}` in Starlette.

| Method | Path | Guards | Audit Action |
|---|---|---|---|
| `GET`, `HEAD` | `/api/admin/federation/private-allowlist` | `is_admin` | None |
| `POST` | `/api/admin/federation/private-allowlist` | `is_admin`, `same_origin`, `require_recent_auth` | `federation.private_allowlist.add` |
| `POST` | `/api/admin/federation/private-allowlist/discover` | `is_admin`, `same_origin`, rate limit (10/60s per admin) | None (read-only probe) |
| `DELETE` | `/api/admin/federation/private-allowlist/blocked` | `is_admin`, `same_origin`, `require_recent_auth` | `federation.private_allowlist.blocked_dismiss` |
| `DELETE` | `/api/admin/federation/private-allowlist/blocked/{host}` | `is_admin`, `same_origin`, `require_recent_auth` | `federation.private_allowlist.blocked_dismiss` |
| `PATCH` | `/api/admin/federation/private-allowlist/{host}` | `is_admin`, `same_origin`, `require_recent_auth` | `federation.private_allowlist.update` |
| `DELETE` | `/api/admin/federation/private-allowlist/{host}` | `is_admin`, `same_origin`, `require_recent_auth` | `federation.private_allowlist.remove` |

All responses set `Cache-Control: no-store`. Non-admin callers receive `404` (`not_found`), matching all other admin routes.

### 6.2 Request and Response Schemas

1. **`GET /api/admin/federation/private-allowlist`** -> `200`:
   ```json
   {
     "entries": [
       {
         "host": "ap.internal.example",
         "include_subdomains": false,
         "note": "Internal Mastodon",
         "created_at": 1800000000.0,
         "updated_at": 1800000000.0
       }
     ],
     "blocked_events": [
       {
         "host": "media.ap.internal.example",
         "parent_host": "ap.internal.example",
         "source": "sidecar",
         "context": "fetch",
         "count": 3,
         "first_seen_at": 1800000050.0,
         "last_seen_at": 1800000100.0
       }
     ],
     "max_entries": 100,
     "dev_allow_all_private": false,
     "sidecar_available": true
   }
   ```
   - `sidecar_available`: `federation_internal.sidecar_endpoint(ctx.data_dir) is not None`.
   - `dev_allow_all_private`: `federation_routes.allow_private_addresses(ctx.settings)`.

2. **`POST /api/admin/federation/private-allowlist`**:
   - Sealed request body (used for single manual add, one-click blocked-subdomain add, and batch discovery confirm):
     ```json
     {
       "entries": [
         {
           "host": "ap.internal.example",
           "include_subdomains": false,
           "note": ""
         }
       ]
     }
     ```
   - Validation: `entries` is a non-empty list of 1..32 objects with exact keys `{"host", "include_subdomains", "note"}`. All items are validated before any write. Duplicate hosts within one request are collapsed (first occurrence wins).
   - Error responses:
     - `400` `invalid_request` (bad body shape or missing/extra fields)
     - `400` `invalid_host` (malformed FQDN, wildcard, scheme, path, port, credentials, single-label, `localhost`)
     - `400` `ip_literal_not_allowed`
     - `400` `own_host_not_allowed`
     - `400` `invalid_note` (not string, > 200 chars, or control chars)
     - `409` `allowlist_limit_reached` (adding new hosts would exceed 100 entries)
   - Success response: `201` when `len(added) > 0`, `200` when `len(added) == 0` (all hosts already existed):
     ```json
     {
       "added": ["ap.internal.example"],
       "existing": [],
       "entries": [ "...full sorted entry list..." ],
       "blocked_events": [ "...pruned blocked events..." ]
     }
     ```

3. **`PATCH /api/admin/federation/private-allowlist/{host}`**:
   - Sealed request body: non-empty subset of `{"include_subdomains", "note"}`.
   - Errors: `400` `invalid_host`, `400` `invalid_request`, `400` `invalid_note`, `400` `own_host_not_allowed` (if turning `include_subdomains` ON covers own origin or handle host), `404` `allowlist_entry_not_found`.
   - Response `200`: `{"entry": {...}, "entries": [...], "blocked_events": [...]}`.

4. **`DELETE /api/admin/federation/private-allowlist/{host}`**:
   - Errors: `400` `invalid_host`, `404` `allowlist_entry_not_found`.
   - Response `200`: `{"removed": true, "host": "ap.internal.example", "entries": [...], "blocked_events": [...]}`.

5. **`POST /api/admin/federation/private-allowlist/discover`**:
   - Sealed request body: `{"target": "ap.internal.example"}` (1..512 chars).
   - Calls `federation_internal.sidecar_get("/internal/discover-hosts?target=...", timeout=20.0, max_bytes=262144)`.
   - Enriches each candidate returned by the sidecar with:
     - `already_allowed: bool` (true when matched by current `claire.db` allowlist)
     - `selectable: bool`
     - `reason: "already_allowed" | "own_host" | "public_host" | "prohibited_ip" | "dns_unresolved" | null`
       - If `host` is own origin or handle host -> `selectable=false, reason="own_host"`
       - Else if `already_allowed` -> `selectable=false, reason="already_allowed"`
       - Else if `ip_class == "prohibited"` -> `selectable=false, reason="prohibited_ip"`
       - Else if `ip_class == "public"` -> `selectable=false, reason="public_host"`
       - Else if `ip_class == "unresolved"` -> `selectable=true, reason="dns_unresolved"` (unchecked by default in UI)
       - Else (`ip_class == "private"`) -> `selectable=true, reason=null` (checked by default in UI)
   - Errors: `400` `invalid_request` / `invalid_target` / `ip_literal_not_allowed` / `own_host_not_allowed`, `429` `rate_limited`, `503` `discovery_unavailable`.

6. **`DELETE /api/admin/federation/private-allowlist/blocked`** and **`DELETE /api/admin/federation/private-allowlist/blocked/{host}`**:
   - Errors: `400` `invalid_host` (when `{host}` path param is malformed).
   - Response `200`: `{"cleared": 1, "blocked_events": [...]}`.

---

## 7. Fedify Sidecar Architecture and FS1 Invariant

### 7.1 Fetch Wrapper Layering (`sidecar/fedify/src/main.ts` and `private_network.ts`)

Because Fedify 2.4.6 (`@fedify/fedify@~2.4.6`) exposes only a single global `allowPrivateAddress` boolean and uses `globalThis.fetch` on Deno for initial requests and every manual redirect hop (`redirect: "manual"`), the sidecar enforces per-FQDN SSRF rules via a dedicated fetch wrapper installed underneath `loopbackFetch`:

```
Fedify (documentLoader, authenticatedDocumentLoader, sendActivity, lookupWebFinger, lookupObject, portableInboxForwarding)
  -> globalThis.fetch
    -> loopbackFetch (handles own canonical_origin & handle_host in-process)
      -> ssrfGuardFetch (enforces 3-way IP classifier + FQDN allowlist on every request & redirect hop)
        -> realFetch (network)
```

- `InternalApi` (Unix socket) and `publicSelfCheck` / `knowledgeSelfCheck` continue to call `realFetch` directly.
- When `ssrfGuardFetch` blocks a request:
  - It throws Fedify's `UrlError` (`new UrlError(url.href, reason)` where `reason` is `"disallowed"` or `"dns"`), so Fedify error handling, `deliveryFailureClass`, and `KeyAddressNotice` work identically to Fedify's built-in `validatePublicUrl`.
  - When the refusal is due to a `permitted_private` IP on a strict subdomain of an `include_subdomains=false` allowlist entry, `ssrfGuardFetch` records the event in `PrivateBlockedCollector` (`context` inferred as `"webfinger"` for `/.well-known/webfinger`, `"delivery"` for `POST`, else `"fetch"`) and emits a rate-limited `logWarn` (at most once per host per 3600 seconds, matching `key_address.ts`).

### 7.2 `#federationFor` Rebuild Policy and Safety Interlock (`sidecar/fedify/src/sidecar.ts`)

- Add optional `ssrfGuardInstalled?: boolean` (default `false`) to `SidecarOptions`. `main.ts` passes `ssrfGuardInstalled: true` right after installing `ssrfGuardFetch` on `globalThis.fetch`.
- `#serverRules()` stores `privateAllowlist: PrivateAllowlistRule[]` alongside `suspended`, `unavailable`, and `purged`.
- In `#federationFor(config)`:
  - Call `const rules = await this.#serverRules();` (hits memory cache when `server_rules_etag` is unchanged; zero extra network requests).
  - Compute:
    `const allowPrivate = config.allow_private_addresses || (this.#ssrfGuardInstalled && rules.privateAllowlist.length > 0);`
  - Rebuild `Federation` ONLY when `origin`, `handleHost`, `allowPrivate`, or `software.version` changes. Adding or removing hosts while `rules.privateAllowlist.length > 0` updates `#rules` in place without rebuilding `Federation` or restarting queues.
  - Safety interlock: if `ssrfGuardInstalled` is `false` (for example in an unguarded test harness), `privateAllowlist` can never flip Fedify's `allowPrivateAddress` to `true`.

### 7.3 Knowledge Federation and Key Notice Alignment

- **`sidecar/fedify/src/pinned_fetch.ts`**:
  - Extend `pinnedFetch(transport = denoTransport, policy?: () => Promise<PrivateNetworkPolicy> | PrivateNetworkPolicy)` so `allowedAddresses` replaces `publicAddresses`.
  - Every resolved IP is checked through `evaluateHostAddresses` from `private_network.ts`: `strictly_prohibited` throws `PrivateAddressError`; `permitted_private` is allowed ONLY if `hostname` matches `policy.allowlist` (else records blocked-subdomain event with `context: "delivery"` and throws `PrivateAddressError`).
  - TCP connect + TLS SNI pinning stays active for allowlisted private FQDNs (eliminating DNS rebinding on knowledge federation deliveries).
- **`sidecar/fedify/src/knowledge.ts`**:
  - Replace `publicAddressCheck(allowPrivate)` with `privateNetworkAddressCheck(policyProvider)` using the same `private_network.ts` evaluator.
- **`sidecar/fedify/src/key_address.ts`**:
  - Pass the policy-aware checker into `KeyAddressNotice` so:
    - Allowlisted private key hosts do not trigger false split-horizon warnings.
    - Non-allowlisted strict subdomains resolving to `permitted_private` log an actionable warning AND record a blocked-subdomain event with `context: "key_fetch"`.
    - Loopback/IMDS key hosts log a prohibited-address warning and never record a blocked-subdomain suggestion.

### 7.4 Blocked-Subdomain Reporting in Sidecar

- `Sidecar` holds a `PrivateBlockedCollector` (max 50 hosts in memory, aggregating `count`, `last_at`, `context`, `parent_host`).
- `#serverReports()` adds `() => this.#reportPrivateBlocked()` alongside `#reportDeliveryResults()` and `#reportContacts()` (60-second cadence and SIGTERM/SIGINT flush).
- When a new blocked-subdomain host is recorded, schedule a debounced fast flush (5 seconds, `PRIVATE_BLOCKED_FLUSH_MS = 5_000`) calling `#reportPrivateBlocked()` so the Admin UI reflects newly blocked subdomains promptly.

### 7.5 Updated FS1 Static Invariant Test (`sidecar/fedify/tests/sidecar_test.ts`)

Update the `FS1` test so static enforcement remains airtight:
1. Assert no file in `sidecar/fedify/src/` contains `allowPrivateAddress\s*:\s*true`.
2. Assert `allowPrivateAddress` appears ONLY in `sidecar/fedify/src/sidecar.ts`.
3. Assert `sidecar/fedify/src/sidecar.ts` derives `allowPrivate` strictly from `config.allow_private_addresses || (this.#ssrfGuardInstalled && rules.privateAllowlist.length > 0)` (never a constant).
4. Assert `sidecar/fedify/src/main.ts` wraps `realFetch` with `ssrfGuardFetch` before `loopbackFetch` and passes `ssrfGuardInstalled: true`.

---

## 8. Media Proxy Integration (`src/claire/federation/media_proxy.py`)

`MediaFetcher` and `MediaProxy` are updated as follows:

1. `MediaProxy._fetcher()` reads both `reading = client_store.get_reading_settings(conn)` and `private_allowlist = private_network.get_private_allowlist(conn)` in the same read-only `claire.db` connection.
2. `MediaFetcher.__init__` accepts two new optional parameters with safe defaults:
   - `private_allowlist: Sequence[PrivateAllowlistEntry] = ()`
   - `on_blocked_subdomain: Callable[[str, str], None] | None = None`
3. On every initial request and every redirect hop (`MAX_REDIRECTS = 3`), `MediaFetcher.fetch` calls `private_network.check_media_address(current, admin_allowlist=self.private_allowlist, env_allow_private=self.allow_private, env_allowlist=self.env_allowlist, resolver=self._addresses.resolver)`:
   - Parses URL (`http`/`https` only, non-empty hostname).
   - Resolves all IPs via `resolver` (preserves testability with injected resolvers).
   - Classifies every resolved IP via the shared 3-way table (`Section 3.3`):
     - If ALL IPs are `public` -> ALLOW.
     - If ANY IP is `strictly_prohibited`:
       - Loopback (`127.0.0.0/8`, `::1`, `::ffff:127.0.0.0/104`) is permitted in Python fetchers (`http.py::check_ip_safety`, `federation/private_network.py::check_media_host_addresses`) ONLY when explicitly listed in `CLAIRE_PRIVATE_NETWORK_ALLOWLIST` (owner-confirmed rule `SD5`; neither `CLAIRE_ALLOW_PRIVATE_NETWORKS=true` nor an admin UI `private_allowlist` entry opens loopback in Python). In contrast, the development-only Fedify sidecar switch `allow_private_addresses` (active only when `CLAIRE_ENVIRONMENT=development` and `CLAIRE_ALLOW_PRIVATE_NETWORKS=true`) permits loopback for local self-checks while keeping link-local and cloud metadata blocked.
       - Cloud IMDS (`169.254.0.0/16`), link-local (`fe80::/10`), multicast, unspecified, and broadcast are ALWAYS blocked (`"blocked_address"`).
     - If ANY IP is `permitted_private` (and none is `strictly_prohibited`):
       - If `host_matches_allowlist(hostname, admin_allowlist)` -> ALLOW.
       - Else if `env_allow_private` or legacy `check_ip_safety(..., allowlist=env_allowlist)` allows all IPs -> ALLOW.
       - Else -> if `parent := find_blocked_parent(hostname, admin_allowlist)` is not `None`, invoke `on_blocked_subdomain(normalized_host, parent.host)` (which calls `record_private_blocked(..., source="media_proxy", context="media_proxy")`) and return `"blocked_address"`.
4. Redirect hops pointing from an allowlisted private host to an unallowed private host or to `127.0.0.1` / `169.254.169.254` are blocked immediately on that hop.

---

## 9. Admin Console UI Specification (`/admin/federation`)

All rules in `AGENTS.md` and `docs/PRINCIPLES.md` (`G1`, `G2`) apply strictly:
- Rendered inside `console_shell.html` via `console_federation_panels.py::admin_federation_body` and `console_admin.js` using `window.ClaireConsoleUI`.
- Zero nested `.console-subcard` elements (`test_console_ui_contract.py`).
- Native `<input type="checkbox" switch/>` for boolean setting toggles (`include_subdomains`).
- Standard `.pref-btn`, `.pref-btn-accent`, `.pref-btn-danger`, `.pref-btn-sm` buttons.
- Inline SVG line icons from `src/bible/static/js/icons.js` only (`lock`, `warning`, `search`, `trash`, `plus`); zero emojis.
- Zero `var(--error)` references, zero `claire-switch`, zero inline fake-card styles, and zero `innerHTML = ""` (use `replaceChildren()` or full template rendering via `ClaireConsoleUI`).

### 9.1 Tab Structure in `console_federation_panels.py`

Add a 5th tab to `console_tabs(...)` inside `admin_federation_body(ctx)`:

```python
{"id": "private", "label": t("console.admin.federation.tab_private"), "icon": "lock", "html": console_host("admin-federation-private-host")}
```

### 9.2 Client-Rendered Sibling Cards Inside `#admin-federation-private-host`

`initPrivateAllowlist(host, fmt)` in `src/bible/static/js/console_admin.js` renders up to three sibling top-level `.console-subcard` elements directly inside `#admin-federation-private-host` (never nested):

1. **Card 1 — Blocked-Subdomain Notices (`#admin-fed-private-blocked-card`)** (rendered only when `blocked_events.length > 0`):
   - `cui.card({ id: "admin-fed-private-blocked-card", title: tr(P + "blocked.title"), icon: "warning", actionsHtml: cui.btn(tr(P + "blocked.clear_all"), { sm: true, attrs: { "data-private-blocked-clear-all": "" } }), ... })`
   - Warning banner (`cui.notice(..., "warn")`).
   - Table (`cui.table`) with columns: Host (`<code class="pref-mono">`), Parent allowlisted host (`<code class="pref-mono">`), Context, Count, Last seen (`fmt.fedTime`), Actions:
     - One-click add button: `.pref-btn.pref-btn-accent.pref-btn-sm`, `data-private-blocked-add="<host>"`
     - Dismiss button: `.pref-btn.pref-btn-sm`, `data-private-blocked-dismiss="<host>"`

2. **Card 2 — Allowed Private FQDNs (`#admin-fed-private-list-card`)**:
   - `cui.card({ id: "admin-fed-private-list-card", title: tr(P + "title"), icon: "lock", hint: tr(P + "hint"), ... })`
   - Policy info notice (`cui.notice(..., "info")`) summarizing permitted IP ranges (`10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`, `100.64.0.0/10`, `fc00::/7`) and strict loopback/IMDS denial.
   - If `dev_allow_all_private === true`: warning notice (`cui.notice(..., "warn")`) stating development global private access is enabled.
   - Manual add form (`<form id="admin-fed-private-add-form">`):
     - `.console-form-row` containing:
       - `cui.field` with `<input id="admin-fed-private-host" name="host" type="text" class="pref-input" maxlength="253" autocomplete="off" spellcheck="false" placeholder="ap.internal.example" required/>`
       - `cui.field` with `<input id="admin-fed-private-note" name="note" type="text" class="pref-input" maxlength="200" autocomplete="off"/>`
       - Submit button: `cui.btn(tr(P + "add_btn"), { type: "submit", variant: "accent", id: "admin-fed-private-add-btn" })`
     - `cui.toggleRow({ id: "admin-fed-private-subdomains", label: tr(P + "subdomains_label"), desc: tr(P + "subdomains_hint"), checked: false, attrs: { name: "include_subdomains" } })` (default OFF).
   - Entries table (`cui.table`, `tbodyId: "admin-fed-private-tbody"`):
     - Columns: Host (`<code class="pref-mono">`), Include subdomains (native `<input type="checkbox" switch data-private-toggle-subdomains="<host>" aria-label="..."/>`), Note, Updated, Actions (`Remove` button `.pref-btn.pref-btn-danger.pref-btn-sm`, `data-private-remove="<host>"`).
   - Status element: `cui.result("admin-fed-private-result")`.

3. **Card 3 — Related Host Discovery (`#admin-fed-private-discover-card`)**:
   - `cui.card({ id: "admin-fed-private-discover-card", title: tr(P + "discover.title"), icon: "search", hint: tr(P + "discover.hint"), ... })`
   - Discovery form (`<form id="admin-fed-private-discover-form" class="console-form-row">`):
     - `cui.field` with `<input id="admin-fed-private-discover-target" name="target" type="text" class="pref-input" maxlength="512" autocomplete="off" spellcheck="false" placeholder="ap.internal.example / @alice@ap.internal.example" required/>`
     - Submit button: `cui.btn(tr(P + "discover.run_btn"), { type: "submit", variant: "accent", id: "admin-fed-private-discover-btn", disabled: !sidecar_available })`
   - Output container `<div id="admin-fed-private-discover-output">`:
     - Step pills row (`host_meta`, `webfinger`, `nodeinfo`, `actor`) using `cui.pill`.
     - Candidate table (`cui.table`):
       - Checkbox `<input type="checkbox" data-private-discover-check="<host>"/>` (disabled when `!candidate.selectable`; checked initially ONLY when `candidate.selectable && candidate.ip_class === "private"`).
       - Columns: Select, Host (`<code class="pref-mono">`), Found via (`sources`), Address class (`cui.pill` for `private`/`public`/`prohibited`/`unresolved`), Status (`reason` or ready).
     - Explicit confirmation action: `cui.actions(cui.btn(tr(P + "discover.confirm_btn"), { variant: "accent", id: "admin-fed-private-discover-confirm", attrs: { "data-private-discover-confirm": "" } }))`.
   - Status element: `cui.result("admin-fed-private-discover-result")`.

All mutating calls use `window.ClaireUi.request(...)` so `401 reauth_required` automatically triggers the shared step-up authentication modal and retries the request.

### 9.3 Required i18n Keys (`en.json` and `ko.json`)

Server-rendered key:
- `console.admin.federation.tab_private` (`"Private networks"` / `"사설망 허용 목록"`)

Client keys under `console.js.admin.federation.private.*`:
- `title`, `hint`, `policy_notice`, `dev_bypass_notice`, `empty`
- `field.host`, `field.host_placeholder`, `field.note`, `field.note_placeholder`
- `subdomains_label`, `subdomains_hint`, `add_btn`, `remove_btn`
- `col.host`, `col.subdomains`, `col.note`, `col.updated`, `col.actions`
- `saved`, `added`, `already_exists`, `updated`, `removed`, `remove_confirm_title`, `remove_confirm_text`
- `blocked.title`, `blocked.notice`, `blocked.clear_all`, `blocked.add_btn`, `blocked.dismiss_btn`, `blocked.dismissed`, `blocked.col_host`, `blocked.col_parent`, `blocked.col_context`, `blocked.col_count`, `blocked.col_last_seen`
- `blocked.context.fetch`, `blocked.context.delivery`, `blocked.context.webfinger`, `blocked.context.key_fetch`, `blocked.context.media_proxy`
- `discover.title`, `discover.hint`, `discover.target_label`, `discover.target_placeholder`, `discover.run_btn`, `discover.running`, `discover.sidecar_unavailable`, `discover.software`, `discover.confirm_btn`, `discover.no_selection`, `discover.empty`
- `discover.step.host_meta`, `discover.step.webfinger`, `discover.step.nodeinfo`, `discover.step.actor`
- `discover.step_status.ok`, `discover.step_status.skipped`, `discover.step_status.not_found`, `discover.step_status.blocked`, `discover.step_status.error`
- `discover.ip_class.private`, `discover.ip_class.public`, `discover.ip_class.prohibited`, `discover.ip_class.unresolved`
- `discover.reason.already_allowed`, `discover.reason.own_host`, `discover.reason.public_host`, `discover.reason.prohibited_ip`, `discover.reason.dns_unresolved`, `discover.reason.ready`
- `discover.col_select`, `discover.col_host`, `discover.col_sources`, `discover.col_ip_class`, `discover.col_status`
- `error.invalid_host`, `error.ip_literal_not_allowed`, `error.own_host_not_allowed`, `error.invalid_note`, `error.allowlist_limit_reached`, `error.allowlist_entry_not_found`, `error.invalid_target`, `error.rate_limited`, `error.discovery_unavailable`

---

## 10. Parallel Implementation File Ownership Matrix

To allow three workers to implement in parallel with zero merge conflicts, file ownership is strictly partitioned:

| Worker | Owned Files (Exclusive Write Scope) | Must Not Edit |
|---|---|---|
| `backend` | `src/claire/federation/private_network.py` (new), `src/claire/store/federation.py`, `src/claire/api/federation_routes.py`, `src/claire/api/accounts_routes/federation_private_allowlist.py` (new), `src/claire/api/accounts_routes/__init__.py`, `src/claire/api/security.py`, `src/claire/federation/media_proxy.py`, `tests/fixtures/federation_contract/{config,heartbeat,server_rules,private_blocked}.json`, `tests/fixtures/federation_contract/README.md`, `tests/test_federation_routes.py`, `tests/test_private_network_federation.py` (new) | `sidecar/**`, `src/bible/static/**`, `src/claire/i18n/**`, `console_federation_panels.py`, `e2e/**` |
| `sidecar` | `sidecar/fedify/src/private_network.ts` (new), `sidecar/fedify/src/discover.ts` (new), `sidecar/fedify/src/internal_api.ts`, `sidecar/fedify/src/pinned_fetch.ts`, `sidecar/fedify/src/knowledge.ts`, `sidecar/fedify/src/key_address.ts`, `sidecar/fedify/src/sidecar.ts`, `sidecar/fedify/src/main.ts`, `sidecar/fedify/tests/fixtures.ts`, `sidecar/fedify/tests/sidecar_test.ts`, `sidecar/fedify/tests/private_network_test.ts` (new) | `src/**`, `tests/**`, `e2e/**` |
| `ui` | `src/claire/api/accounts_routes/console_federation_panels.py`, `src/bible/static/js/console_admin.js`, `src/claire/i18n/locales/en.json`, `src/claire/i18n/locales/ko.json`, `tests/test_federation_console.py`, `e2e/federation_private_allowlist.spec.js` (new) | `sidecar/**`, `src/claire/api/security.py`, `src/claire/api/federation_routes.py`, `src/claire/federation/**`, `tests/fixtures/**` |

---

## 11. Verification Plan (`verifier`)

After all three implementation workers land their slices, `verifier` runs the full cross-layer verification suite:

1. **Python Unit, Security, and Contract Tests**:
   - `pytest tests/test_private_network_federation.py tests/test_federation_routes.py tests/test_federation_media.py tests/test_http_security.py`
   - `pytest tests/test_route_surface_contract.py tests/test_console_ui_contract.py tests/test_federation_console.py tests/test_ui_line_icons.py tests/test_biome_lint.py`
2. **Deno Sidecar Unit, Contract, and FS1 Invariant Tests**:
   - `deno test` inside `sidecar/fedify/` (verifying `private_network_test.ts`, updated `FS1` invariant in `sidecar_test.ts`, and contract fixture compatibility against `tests/fixtures/federation_contract/*.json` at `CONTRACT_VERSION = "1.39"`).
3. **End-to-End Playwright Verification**:
   - `npx playwright test e2e/federation_private_allowlist.spec.js e2e/console_ui_consistency.spec.js`
   - Confirm: manual FQDN add, `include_subdomains` switch toggle, Related Host Discovery checkbox selection and explicit confirmation (no auto-add), blocked-subdomain notice one-click add and dismiss, removal, step-up reauth handling, zero console errors, zero raw i18n keys, and zero nested cards.
4. **Security Audit Checklist**:
   - Confirm loopback (`127.0.0.1`, `::1`, `::ffff:127.0.0.1`) and IMDS (`169.254.169.254`, `fe80::1`) are blocked even when the target FQDN is in `private_allowlist` (both Deno sidecar and Python `media_proxy.py`).
   - Confirm mixed DNS results (`[93.184.216.34, 169.254.169.254]` and `[93.184.216.34, 10.0.0.5]`) fail closed unless allowed by policy.
   - Confirm HTTP redirect from an allowlisted private FQDN to a non-allowlisted private FQDN or to IMDS is blocked on the redirect hop.
   - Confirm discovery never fetches private third-party hosts outside `seed_host` / `*.seed_host` / persistent allowlist and never mutates `claire.db`.
