# ARTEX Defensive Cybersecurity Maintenance Design

Status: Implemented core controls (2026-12-28) · Follow-up owner decisions listed in §4

## 1. Threat Model

Agentic Offensive Frameworks (such as ARTEX) combine LLM planners with concurrent worker tools to execute reconnaissance, API and OAuth probing, credential testing, and SSRF pivoting at machine speed. Because these frameworks wrap ordinary HTTP clients and standard utilities, static signature checks alone are insufficient.

Claire Bible addresses five threat vectors in this maintenance cycle:

1. **Unauthenticated OAuth 2.1, CIMD, and OIDC abuse**: DB write amplification on `oauth_pending_requests`, `oauth_device_codes`, and `oidc_states`; cross-API saturation of the global 24-hour DCR cap; slow-DNS exhaustion of the shared default `asyncio.to_thread` executor during CIMD resolution; concurrent token/state replay races.
2. **Public crawling cache poisoning & outbound preview abuse**: Spoofed `X-Forwarded-Proto` poisoning `/sitemap.xml` and `/robots.txt`, unescaped XML output, and unthrottled `POST /api/syndication/link-preview` outbound fetches.
3. **Machine-speed HTTP probing & sidecar blast radius**: Missing server-level request-rate limits (`limit_req`) on `edge`, and missing read-only rootfs / capability drop / resource caps on `fedify` and `edge`.
4. **Stealth reconnaissance & missing behavioral detection**: Access logs without privacy-preserving client grouping or auth scope, and no read-only security posture and burst-detection maintenance command.
5. **Policy-sensitive risks requiring owner decisions**: Uncommitted plugin auto-enable and step-up removal, in-process plugin execution, public OpenAPI/reference exposure, and rootful `x-claire-service` container startup. (`yt-dlp` DNS/redirect SSRF isolation is implemented; see §2.5.)

## 2. Implemented Defensive Maintenance Controls

### 2.1 OAuth 2.1, CIMD, and OIDC Hardening

- **CIMD isolation & deadlines** (`src/claire/api/oauth_cimd.py::_default_ssrf_safe_fetch`, `fetch_cimd_metadata`): Blocking DNS resolution runs through `src/claire/ingest/fetchers/http.py::run_outbound` inside the shared `outbound_deadline` and `asyncio.timeout` block (5 seconds). Active uncached CIMD fetches are bounded globally by `CIMD_MAX_CONCURRENT_FETCHES` (4).
- **OAuth 2.1 rate limits, bounds & cross-API isolation** (`src/claire/api/oauth.py`, `src/claire/store/db.py`):
  - `POST /oauth/register` prunes and counts only `api="mcp"` rows so Mastodon app registrations do not exhaust the MCP daily cap.
  - `GET`/`HEAD /oauth/authorize` (without `tx`) enforces a per-IP limit (60/min), caps `state` at 512 characters, checks printable ASCII PKCE challenge bounds (1–128 characters), and caps active `oauth_pending_requests` (`OAUTH_MAX_ACTIVE_PENDING_REQUESTS`).
  - `POST /oauth/token` enforces a per-IP limit (120/min).
  - `POST /oauth/device_authorization` enforces `OAUTH_MAX_ACTIVE_DEVICE_CODES`.
  - `GET`/`POST /device` lookups and actions enforce a per-IP limit (30/min).
  - `db.py::prune_expired_oauth_transient_rows` deletes expired/consumed `oauth_pending_requests`, expired `oauth_device_codes`, and expired `oauth_codes`. It runs opportunistically every 5 minutes (or immediately when a cap is reached) and daily inside `server.py::_daily_data_sweeps`.
- **Atomic replay revocation & transactions**:
  - `src/claire/store/db.py::refresh_oauth_token` runs under `BEGIN IMMEDIATE` so concurrent refresh-token replay atomically revokes the token family.
  - `src/claire/store/auth_db.py::consume_oidc_state` runs under `BEGIN IMMEDIATE` and requires `DELETE` `rowcount == 1`.
  - `src/claire/store/auth_db.py::record_invite_failure` runs under `BEGIN IMMEDIATE`.
- **OIDC endpoints & client transport** (`src/claire/api/accounts_routes/idp.py`, `idp_status.py`, `src/claire/api/oidc.py`):
  - `oidc_start` enforces a per-IP limit (60/min) and checks `check_invite_throttle` before `validate_invite_code_syntax` so already-throttled IPs do not keep writing to `login_throttle`.
  - `backchannel_logout` enforces a per-IP limit (60/min).
  - `idp_status.py::run_cycle` and `server.py::_daily_data_sweeps` prune stale `oidc_states` and expired `login_throttle` entries during runtime.
  - `OidcClient._get` and `_post` use `trust_env=False` and `follow_redirects=False`; `OidcClient.verify_id_token` rejects boolean and non-finite `exp`/`iat` values.

### 2.2 Public Crawling & Link-Preview Protection

- `src/claire/api/routes/public_site.py::_canonical_public_base_url` derives `robots.txt` and `sitemap.xml` origins strictly from runtime configuration or `settings.environment` and never trusts `X-Forwarded-Proto`.
- `sitemap_xml_route` XML-escapes `<loc>` and `<lastmod>` values and keys the sitemap cache by the canonical base URL.
- `src/claire/api/server.py::syndication_link_preview_route` enforces a per-account rate limit (30/min, falling back to client IP when no account is bound).

### 2.3 Edge Request-Rate Limits & Sidecar Hardening

- `ops/edge/templates/edge.conf.template` adds server-level `limit_req_zone` and `limit_req` rules (`20r/s`, `burst=60` per client key; `120r/s`, `burst=240` per peer address; HTTP `429`) alongside existing `limit_conn` limits.
- `docker-compose.yml` hardens `fedify` (`read_only: true`, `tmpfs: [/tmp]`, `cap_drop: [ALL]`, `no-new-privileges:true`, `mem_limit: "512m"`, `pids_limit: 128`) and `edge` (`read_only: true`, `cap_drop: [ALL]`, `no-new-privileges:true`, `mem_limit: "256m"`, `pids_limit: 128`).

### 2.4 Access-Log Attribution & Continuous Security Audit

- `src/claire/api/security.py::SafeAccessLogMiddleware` emits `client_group=<ipv4-or-ipv6-/64>` and `scope=<auth-scope>` using `client_ip` (trusted-proxy validated) and `auth_db.rate_limit_address_group`, keeping `_activitypub_log_suffix` last and preserving `request_latency.py` parsing and secret path token redaction.
- `src/claire/ops/security_audit.py` provides strictly read-only posture checks (`collect_security_posture`) and sliding-window behavioral anomaly detection (`analyze_access_log_anomalies`) over dated `claire/api.log` files without adding tables to `claire.db` (`PRINCIPLES.md` A4).
- Detected bursts (60 s sliding window):
  - `route_enumeration_404_burst` (`>= 30` HTTP `404` responses per `client_group`)
  - `auth_failure_or_throttle_burst` (`>= 15` HTTP `401`/`403`/`429` responses per `client_group`)
  - `high_velocity_client_burst` (`>= 120` requests per `client_group`)
  - `token_route_probe_burst` (`>= 10` HTTP `404`/`410`/`429` responses on secret-token templates per `client_group`)
  - `oauth_refusal_burst` (`>= 20` OAuth refusal log lines globally)
- `src/claire/cli.py::cmd_security_audit` exposes `claire security-audit` (and `./cb-manuscript app security-audit` on deployed hosts) with `--hours`, `--fail-on-alert`, `--notify`, and `--json`.
- `ops/cb_manuscript.py::_warn_security_posture` emits a non-blocking preflight warning when `CLAIRE_ALLOW_PRIVATE_NETWORKS` is enabled in production.

### 2.5 `yt-dlp` SSRF Isolation (S1 — Implemented)

- `src/claire/ingest/fetchers/ytdlp_proxy.py::ytdlp_guarded_proxy` starts a temporary loopback HTTP and HTTPS `CONNECT` proxy bound only to `127.0.0.1:0` with a random per-invocation secret verified via `hmac.compare_digest` (missing, duplicate, or invalid `Proxy-Authorization` headers return `407 Proxy Authentication Required`).
- **HTTP forwarding**: Validates absolute-form `http`/`https` targets, parses strict headers and body framing (rejecting ambiguous `Transfer-Encoding`/`Content-Length` smuggling), resolves DNS once, checks every resolved IP with `http.check_ip_safety` under `_private_network_policy(settings)` (strictly blocking `STRICTLY_PROHIBITED_NETWORKS` cloud IMDS even when `allow_private=True`), connects directly to the validated pinned IP without a second DNS lookup, strips hop-by-hop headers including `Proxy-Authorization` and `Proxy-Connection`, forces `Connection: close`, and streams responses with bounded timeouts. Returns `403 Forbidden` when the SSRF policy refuses.
- **HTTPS `CONNECT` tunneling**: Parses `host:port` (including bracketed IPv6 literals `[::1]:443` and ports `1..65535`, rejecting scoped IPv6 `%` IDs), resolves DNS once, validates every resolved IP with `http.check_ip_safety`, connects TCP directly to the validated pinned IP, responds `HTTP/1.1 200 Connection Established`, and relays bytes bidirectionally with `selectors` and clean half-close shutdown (no MITM certificate is used; `yt-dlp` performs end-to-end TLS verification).
- **Lifecycle and concurrency**: Enforces a bounded connection semaphore (`MAX_CONCURRENT_CONNECTIONS`), closes listening and active client/upstream sockets on context exit, and joins the accept and worker threads cleanly.
- **Call sites**: Wired via `with ytdlp_guarded_proxy(settings) as proxy_url:` (`opts["proxy"] = proxy_url` plus `harden_ytdlp_proxy(ydl, proxy_url)` so `CurlCFFI`, `Requests`, and `Urllib` never bypass via `NO_PROXY`/`no_proxy`, and `hls_prefer_native=True` on audio downloads) across `src/claire/ingest/fetchers/video.py::fetch_video` (metadata and audio/fallback downloads), `src/claire/laboratory/stt_hints.py::download_audio` (`info_opts` and `audio_opts`), and `plugins/ingest_adapter/claire.youtube/adapter.py` (`extract_youtube_ytdlp` and `transcribe_youtube_audio`, exported through `src/claire/plugin_sdk/__init__.py`). Existing `check_media_url` and `_MediaDownloadLimits` checks remain active.

## 3. Operational Maintenance Cadence

1. **Before updates or config changes**: Run `./cb-manuscript preflight` and fix any warnings about empty `CLAIRE_TRUSTED_PROXIES` or enabled `CLAIRE_ALLOW_PRIVATE_NETWORKS`.
2. **Daily or scheduled check**: Run `./cb-manuscript app security-audit --hours 24 --json` (add `--notify` for Telegram alerts or `--fail-on-alert` for automated gates).
3. **Incident triage**: When anomalies appear, block abusive client groups at the external reverse proxy/WAF and generate a diagnostic archive with `./cb-manuscript app support-bundle --days 1`.
4. **Software maintenance**: Update deployed hosts using `./cb-manuscript update` to keep container images, dependencies, and schema migrations current.

## 4. Owner Decision & Follow-Up Backlog

The items below were intentionally NOT auto-changed in this cycle because they involve breaking policy, deployment, or uncommitted working-tree decisions:

1. **Uncommitted plugin auto-enable and step-up removal (P2)**: The working tree contains uncommitted changes removing step-up authentication (`require_recent_auth`) from `PUT /api/admin/plugins/{id}` and adding `PUT /api/admin/plugins` (`auto_enable_new`). `claire security-audit` flags `plugin_auto_enable_new` as a read-only `warn` finding. Owner should decide whether to restore step-up auth for plugin activation and keep explicit digest approval.
2. **In-process plugin sandboxing (P1)**: Enabled plugins run in-process with access to process memory and database handles; static AST checks in `src/claire/plugin_host/importcheck.py` cannot stop obfuscated dynamic imports. Evaluate out-of-process or restricted-capability plugin execution if third-party plugins are introduced.
3. **Public API schema exposure (R1)**: `GET /openapi/v1.json`, `GET /openapi.yaml`, and `GET /reference` remain publicly accessible under Option A (`tests/test_api_security.py::test_docs_and_openapi_are_publicly_accessible_without_credentials`). Owner should decide if production deployments should gate these endpoints behind authentication or reverse-proxy rules.
4. **`yt-dlp` unpinned DNS/redirect SSRF isolation (S1 — Implemented)**: Implemented via `src/claire/ingest/fetchers/ytdlp_proxy.py::ytdlp_guarded_proxy` (see §2.5). All `yt_dlp.YoutubeDL` call sites route traffic and redirect hops through the authenticated IP-pinning loopback proxy.
5. **Core container hardening & build pinning (C1/C2)**: `x-claire-service` still starts as root in `scripts/docker-entrypoint.sh` for UID/GID alignment and `chown`, and `Dockerfile` dynamically upgrades `yt-dlp[curl-cffi]` outside `uv.lock`. Evaluate migrating to pre-aligned non-root images with `cap_drop: [ALL]`/`no-new-privileges` and pinning `yt-dlp` in `uv.lock` with automated update workflows.
6. **Persistent multi-worker rate limiting (D2)**: In-memory limiters in `extraction_rate_limit.py`, `oauth.py`, and `oauth_cimd.py` reset on process restart. If multi-worker deployments are adopted, back them with shared persistent storage or enforce strict upstream proxy rate limits.
