# Rauthy Authentication Cutover Design (Pure OAuth 2.1 Resource Server + OIDC Client)

- **Status**: Superseded (`RD1`–`RD8`, `RC1`–`RC4`) by [`BUILTIN_MCP_OAUTH21_AND_RAUTHY_RETIREMENT_DESIGN.md`](BUILTIN_MCP_OAUTH21_AND_RAUTHY_RETIREMENT_DESIGN.md) (`BO1`–`BO9`, 2026-12-01). Owner decisions `RD1` to `RD8` locked (2026-11-30); `RC0`, `RC1`, `RC2`, `RC3`, `RC4`, and `RC5` implemented (2026-11-30).
- **Superseded By (2026-12-01)**: [`BUILTIN_MCP_OAUTH21_AND_RAUTHY_RETIREMENT_DESIGN.md`](BUILTIN_MCP_OAUTH21_AND_RAUTHY_RETIREMENT_DESIGN.md) (`BO1`–`BO9`) retires Rauthy completely and restores Claire Bible's built-in MCP OAuth 2.1 Authorization Server, while retaining `RC5` (`bot.sock` / `X-Session` removal) and the permanently retired non-standard OAuth UX (`BO7`).
- **Superseded / Extended By (Historical)**: [`INITIAL_DEPLOYMENT_AND_RAUTHY_CONVERGENCE_DESIGN.md`](INITIAL_DEPLOYMENT_AND_RAUTHY_CONVERGENCE_DESIGN.md) (`IC1`–`IC8`, 2026-11-30) — transitions Rauthy to always-on Compose startup (retiring `CB_RAUTHY` / `profiles: ["auth"]`), adopts `auth.<domain>` (`CB_RAUTHY_SUBDOMAIN`) with single-port `edge` routing and mirrored Cloudflare IP filtering, completes fresh admin setup via CLI `install`, adds isolated `account_emails` (`auth.db` v9), and defines zero-downtime `update` → `auth-cutover` convergence.
- **Related**: [`PRINCIPLES.md`](../PRINCIPLES.md), [`GOALS.md`](../GOALS.md), [`INITIAL_DEPLOYMENT_AND_RAUTHY_CONVERGENCE_DESIGN.md`](INITIAL_DEPLOYMENT_AND_RAUTHY_CONVERGENCE_DESIGN.md), [`AUTH_SERVICE_DELEGATION_IDEAS.md`](../ideas/AUTH_SERVICE_DELEGATION_IDEAS.md), [`EXTERNAL_IDP_LOGIN_COMPLETION_DESIGN.md`](EXTERNAL_IDP_LOGIN_COMPLETION_DESIGN.md), [`ACCOUNT_IDP_AND_FEDIFY_SIDECAR_INTEGRATION_DESIGN.md`](ACCOUNT_IDP_AND_FEDIFY_SIDECAR_INTEGRATION_DESIGN.md), [`LEGACY_ENV_AND_MANUAL_TOKEN_RETIREMENT_DESIGN.md`](LEGACY_ENV_AND_MANUAL_TOKEN_RETIREMENT_DESIGN.md), [`ACCOUNTS.md`](../implementation/ACCOUNTS.md), [`FEDERATION.md`](../implementation/FEDERATION.md)

---

## 1. Goal, Scope, and Locked Owner Decisions (2026-11-30)

This design specifies how Claire Bible transitions authentication (`D2`), MCP/API token issuance (`D1`), and machine/delegation identities (`D3`) to **Rauthy (`v0.37.2`, embedded Hiqlite)** while keeping Claire core vendor-neutral.

The owner locked five prerequisite decisions on 2026-11-30:

1. **Pure OAuth 2.1 Resource Server + OIDC Client**: Claire core stops acting as an OAuth 2.1 authorization server (`src/claire/api/oauth.py`). Claire becomes a vendor-neutral **OAuth 2.1 Resource Server** (`RFC 9728` Protected Resource Metadata + JWT/Introspection `iss`/`aud`/`sub`/`scope` verification) and **OIDC Client** (building on `XI1`–`XI14` in `src/claire/api/accounts_routes/idp.py` and `src/claire/api/accounts_routes/idp_status.py`).
2. **Lightweight SQLite sidecar model**: Preserve single-host deployment weight matching `sidecar/fedify/Dockerfile` and `ops/cb_manuscript.py`. **PostgreSQL is out of scope.** Rauthy runs with embedded Hiqlite (SQLite + Raft storage).
3. **`R6` excluded**: Migration of existing `scrypt` password hashes in `src/claire/store/auth_db.py` is excluded. Accounts establish credentials in Rauthy.
4. **Immediate retirement and sealed non-standard UX**:
   - **Retire immediately**: Telegram OAuth approval push and polling (`/oauth/authorize/telegram-push`, `/oauth/authorize/poll` in `src/claire/api/oauth.py` and `src/claire/api/server.py`), consent screen `readonly`/`write` choice toggle and inline password step-up (`write_choice`, `grant_write`, `step_up_password` in `src/claire/api/oauth.py`, and `e2e/oauth_consent_write_choice.spec.js`), and CLI/Telegram one-time login magic links (`cmd_auth` in `src/claire/cli.py`, `/?t=` login URLs in `src/claire/telegram/bot.py`, and `_magic_link_destination` in `src/claire/api/security.py`).
   - **Must stay untouched**: Item-bound `usercontent` `iframe` rendering `?t=` tokens in `src/claire/api/accounts_routes/feeds.py` and `src/claire/api/accounts_routes/federation.py` are not login magic links and remain unchanged.
   - **Seal for D1/D2 cutover**: Claire OAuth AS endpoints (`/.well-known/oauth-authorization-server`, `/oauth/*`, `/device`, legacy `/api/me/oauth/grants`, `/api/v1/me/oauth/grants`), legacy `claire_session` cookie fallback (`TODO(P3 G9)` in `src/claire/api/security.py`), and local password/passkey/TOTP/reauth surfaces.
5. **C-1 Telegram Bot preservation constraint**: Telegram bot interaction without opening the web app is a core Claire capability and must **not** be restricted to ingestion only. Telegram is an interactive channel extension for existing Claire accounts.

---

## 2. Measured Evidence Baseline (2026-11-30, Including Issue `#1738`)

All measurements below come from running `tests/test_auth_bench.py` (`CB_AUTH_BENCH_TEST=1`) against local containers (`ghcr.io/sebadob/rauthy:0.37.2` and `better-auth@1.7.28` on `denoland/deno:2.9.8` `node:sqlite`), recorded in `.dev/auth-bench/evidence.json` and summarized in [`AUTH_SERVICE_DELEGATION_IDEAS.md`](../ideas/AUTH_SERVICE_DELEGATION_IDEAS.md) §12.

| Measured Metric / Check | Rauthy (`v0.37.2`, Hiqlite) | Better Auth (`1.7.28`, Deno `node:sqlite`) | Cutover Implication |
| :--- | :--- | :--- | :--- |
| **Memory & latency** | Idle `40.15`–`40.19 MB` RSS; load `40.25`–`40.30 MB` RSS; p95 `1.826`–`2.104 ms` | Idle `60.52 MB` RSS; load `62.76 MB` RSS; p95 `2.493 ms` | Rauthy fits single-host sidecar budgets with ~40 MB RSS. |
| **SQLite / Hiqlite backup & restore** | `backup_ok=true`, `restore_ok=true` (`1,069,056` bytes, `PRAGMA integrity_check`, `HQL_BACKUP_RESTORE`) | `backup_ok=true`, `restore_ok=true` (`315,392` bytes, `PRAGMA integrity_check=ok`) | Hiqlite backup/restore integrates cleanly into `cb-manuscript`. |
| **MCP `2026-07-28`, CIMD, `RFC 8707`** | Discovery advertises CIMD, `iss`, `token-exchange`; OIDC `resource` and all 3 local CIMD fixtures issued `at+jwt` (`200` at `ResourceServerStub`) with local overrides (`danger_allow_private_addresses`, `danger_unencrypted`) | OIDC `resource` passed (`200`); all 3 local HTTP CIMD fixtures failed (`302 invalid_client`, strict HTTPS/public-host guard) | Rauthy handles Claude/ChatGPT CIMD and `RFC 8707` `at+jwt` `aud` binding; production uses public HTTPS (`GuardedFetcher`). |
| **`XD3` user disable cutoff** | Immediate cutoff: refresh `401 Disabled`, relogin `authorize_http_401` | Relogin blocked, **but existing `offline_access` refresh succeeded (`200`)** | Rauthy satisfies `XD3` disable-only immediate cutoff; Better Auth did not. |
| **`D3` delegation (`RFC 8693`) & logout** | `token-exchange` `200` (`act={"sub": "claire-agent"}`); `client_credentials` `200`; back-channel logout received (`bcl_tokens=1`) | `token-exchange` `400 unsupported_grant_type`; back-channel logout `false` | Rauthy supports `RFC 8693` `act` chains and OIDC back-channel logout natively. |
| **Korean locale (`ui_locales=ko`)** | `ui_locales=ko` rendered `<html lang='en-US'>`; `Accept-Language=ko` rendered `<html lang='ko-KR'>` | Thin sidecar `loginPage` rendered Korean labels for `ui_locales=ko` | Rauthy Korean UI follows browser `Accept-Language`; acceptable for browser users, documented in setup. |
| **Issue `#1738` Check 1 (SSO CIMD `write` silent issuance)** | **Measured (`point_3b_issue_1738_probe`)**: `GET /auth/v1/oidc/authorize` with active Alice SSO session returned `200` (`tpl_login_action="Refresh"`, `consent_ui_detected=false`, `tpl_client_name` present); `POST /auth/v1/oidc/authorize/refresh` returned `202` (`silent_code_issued=true`) and token exchange returned `200` with `granted_scopes=["openid", "profile", "write"]` (`ResourceServerStub` `200`) **without any user click, password, or consent prompt** | `consentPage` displayed client + scopes (`consent_shown=true`) | **Critical security finding**: Claire **must not** rely on Rauthy for third-party `write` scope consent. Claire must enforce a Resource Server write-scope guard (`§4.3`). |
| **Issue `#1738` Check 2 (User Account UI per-app revoke)** | **Measured (`point_3b_issue_1738_probe`)**: `/auth/v1/account` (`200`) exposes only self profile/OTP/passkey/devices templates (`user_self=200`, `user_devices=200`, `sessioninfo=200`); `clients_list=403`, `sessions_list=401`, `oidc_grants=404`. `per_app_list_available=false`, `per_app_revoke_available=false` | `delete-consent` did not revoke existing refresh tokens without explicit `/oauth2/revoke` | **Critical UX finding**: Rauthy has no non-admin per-app grant list or single-app revoke UI. Claire `/account/mcp` must provide per-app tracking and instant local denial (`§4.3`). |

---

## 3. Target Architecture and Responsibility Boundary

```mermaid
flowchart LR
    C["Browser / MCP Client / Bot"] --> P["External Reverse Proxy (TLS)"]
    P -->|"app origin: https://claire.example"| E["Claire edge (ops/edge/claire/routes.conf)"]
    P -->|"auth origin: https://id.claire.example"| R["Rauthy sidecar (v0.37.2, Hiqlite)"]
    E -->|"/.well-known/webfinger, /nodeinfo/*, /ap/*"| F["Fedify sidecar (Deno + SQLite)"]
    E -->|"All other paths (strip internal headers)"| A["Claire api (Resource Server + OIDC Client)"]
    A <-->|"JWKS / OIDC / Back-channel logout"| R
    A <-->|"Internal Unix socket (federation.sock)"| F
    T["Claire Telegram Bot"] -.->|"Internal channel (Option T1/T3)"| A
```

- **Dedicated auth origin (`id.<site>`)**: Run Rauthy on its own origin (`id.<site>`) behind the external TLS proxy, separate from Claire's app origin. This prevents cookie collisions with `__Host-claire_session`, isolates `Origin`/CSRF boundaries, and keeps `ops/edge/claire/routes.conf` simple.
- **No direct host ports in production**: Match `docker-compose.yml` rules (`edge` exposes the Claire public port; `rauthy` exposes no unproxied host port in production, while Claire `api` reaches Rauthy over the internal network or public HTTPS issuer depending on `EXTERNAL_IDP_LOGIN_COMPLETION_DESIGN.md` network rules).

| Responsibility | Owner After Cutover | Source of Truth |
| :--- | :--- | :--- |
| Human authentication, passwords, passkeys, TOTP, password reset, SSO sessions | **Rauthy** (`D2`) | Rauthy Hiqlite (`users`, `sessions`) |
| MCP/API client registration (CIMD / pre-registered), `RFC 8414`/`OIDC` discovery, `RFC 8707` `aud`, `RFC 9068` `at+jwt` issuance, `RFC 8693` token exchange (`act`), `client_credentials` | **Rauthy** (`D1`, `D3`) | Rauthy Hiqlite (`clients`, `ephemeral_clients`, tokens) |
| Protected Resource Metadata (`/.well-known/oauth-protected-resource`), JWT/JWKS verification, `iss`/`aud`/`sub`/`scope`/`act` validation | **Claire `api`** (vendor-neutral Resource Server) | Claire config + Rauthy JWKS |
| Accounts, immutable `USERNAME`, `server_role`, `status`, KB `is_public`, `kb_access.decide()`, ActivityPub actors (`fedify`), `#1738` client approval & revocation registry | **Claire `api`** | `claire.db` (`accounts`, `account_identities`, `authorized_mcp_clients`) |

---

## 4. D1: Pure OAuth 2.1 Resource Server Design and Issue `#1738` Mitigation

### 4.1 Vendor-Neutral Protected Resource Metadata and Bearer Verification

Claire keeps `GET` / `HEAD /.well-known/oauth-protected-resource` (`RFC 9728`) and removes all OAuth authorization server endpoints. Metadata is driven by vendor-neutral settings (`resource`, `authorization_servers`, `scopes_supported: ["readonly", "write"]`, `bearer_methods_supported: ["header"]`).

Incoming `Authorization: Bearer <token>` requests in `src/claire/api/security.py` follow one strict pipeline:

1. **Header parsing and JWKS verification**: Require `Bearer` scheme; verify signature against cached JWKS from the configured authorization server (refreshing JWKS once on unknown `kid` with rate limiting).
2. **Claim checks (`RFC 9068` + `RFC 8707`)**:
   - Reject if `typ` is not `at+jwt` or `application/at+jwt` (when strict mode is enabled).
   - Require `iss` equal to the configured authorization server issuer.
   - Require `aud` to contain Claire's canonical MCP/API resource URI (`RFC 8707`).
   - Require valid `exp` (and `nbf` if present) and non-empty `sub`.
3. **Account resolution (`sub` -> `account_id`)**:
   - Resolve `(iss, sub)` through `account_identities` to a local Claire `account_id`. (For `client_credentials` machine clients without a user `sub`, require an explicit configured service-account mapping; "No account, no action" stays enforced.)
   - Require `accounts.status == "active"`. Suspended, deleting, or purged accounts fail immediately.
4. **Scope and delegation mapping**:
   - Map `scope` claims to Claire `PrincipalScope`: `"write"` maps to `"write"`, `"readonly"` maps to `"readonly"`. **A bearer token never elevates to `"owner"`.**
   - Extract client identifier (`azp` or `client_id`) and optional `act.sub` delegation claim onto `Principal` (`credential_id` / `actor_id`) for `#1738` enforcement and audit telemetry.
5. **Challenges**:
   - Missing, expired, invalid-signature, wrong-`aud`, or revoked tokens return HTTP `401` with `WWW-Authenticate: Bearer resource_metadata="<origin>/.well-known/oauth-protected-resource", error="invalid_token"`.
   - Valid `readonly` token calling a `write` route returns HTTP `403` with `WWW-Authenticate: Bearer ..., error="insufficient_scope", scope="write"`.

### 4.2 Claire AS Surfaces Sealed / Removed at D1 Cutover

- Remove `src/claire/api/oauth.py` authorization server handlers and routes in `src/claire/api/server.py` and `src/claire/api/security.py`: `/.well-known/oauth-authorization-server`, `/oauth/register`, `/oauth/authorize`, `/oauth/authorize/telegram-push`, `/oauth/authorize/poll`, `/oauth/token`, `/oauth/revoke`, `/oauth/device_authorization`, `/device`.
- Replace legacy `/api/me/oauth/grants` and `/api/v1/me/oauth/grants` handlers with the `#1738` client registry API below.

### 4.3 Mandatory Issue `#1738` Mitigation (Write-Scope Guard + Per-App Revocation)

Because Phase A (`tests/test_auth_bench.py::test_03b_rauthy_issue_1738_sso_write_and_user_ui`) proved that Rauthy `v0.37.2` **(a) silently issues `write` CIMD tokens during SSO without a consent prompt** and **(b) provides no non-admin per-app grant list or single-app revocation UI**, Claire implements two vendor-neutral Resource Server controls backed by `claire.db`:

1. **Per-account client registry (`authorized_mcp_clients`)**:
   - Keyed by `(account_id, client_id)` where `client_id` comes from the verified JWT `azp` (or `client_id`) claim (which holds the CIMD URL for ephemeral clients, e.g., `https://claude.ai/...`).
   - Columns: `client_id`, `display_name` (from CIMD metadata or client identifier), `approved_max_scope` (`"readonly"` or `"write"`), `status` (`"active"`, `"pending_write"`, `"revoked"`), `first_seen_at`, `last_seen_at`, `revoked_at`.
2. **Write-scope guard against silent SSO CIMD issuance (`RD2`)**:
   - **Recommended default (Two-layer defense)**:
     - **Rauthy layer**: Configure `[ephemeral_clients].allowed_scopes = ['openid', 'profile', 'email', 'readonly']` by default (or permit `'write'` in Rauthy while Claire gates it).
     - **Claire Resource Server layer**: Even if Rauthy issues a token containing `write` for a third-party `client_id`, if `(account_id, client_id)` is not explicitly approved with `approved_max_scope = "write"`, Claire **blocks `write` calls** (`403` with `error="client_write_approval_required"` and registers the client as `pending_write` visible in `/account/mcp`), while allowing `readonly` unless the client is revoked. The user approves `write` once in Claire `/account/mcp` (requiring a recent `cookie` session / OIDC step-up) — after which `write` calls succeed.
   - Pre-registered first-party/admin-trusted clients can be seeded as `approved_max_scope = "write"` per policy (`RD2`).
3. **Instant per-app revocation in Claire `/account/mcp`**:
   - `/account/mcp` (rendered inside `src/claire/api/templates/console_shell.html` via `src/claire/api/accounts_routes/console_ui.py` and `ClaireConsoleUI`) lists every client that has authenticated for the account, its `approved_max_scope`, `last_seen_at`, and a `.pref-btn-danger` **Revoke** button.
   - Clicking **Revoke** sets `status = "revoked"` (`revoked_at = now`) in `claire.db`. **Every subsequent bearer request carrying that `(account_id, client_id)` fails immediately with `401`** — without waiting for access token expiry and without needing Rauthy's missing `#1738` UI.
   - Claire may additionally invoke Rauthy's admin revocation endpoint (`DELETE` / revoke refresh tokens for user+client if exposed by Rauthy admin API) on a best-effort basis, while keeping Claire's local `revoked` row as the authoritative instant gate.

---

## 5. D2: OIDC Client Cutover, `/setup` Bootstrap, and `/invite/{code}` Signup

Claire keeps its existing OIDC Client engine (`XI1`–`XI14` in `src/claire/api/accounts_routes/idp.py` and `src/claire/api/accounts_routes/idp_status.py`) as the authoritative login mechanism.

### 5.1 Rauthy OIDC Entry Profile (From Measured Facts)

- **Issuer & algorithms**: Rauthy issuer (`https://id.<site>/auth/v1/`), RS256/ES256 ID tokens, PKCE `S256`, `client_secret_post`.
- **Measured step-up and logout settings**:
  - `reauth_max_age = 0` (Rauthy `v0.37.2` responded to `prompt=login` with `auth_time` incremented by 1 second).
  - `reauth_session = "same"` (Rauthy kept the same `sid` on step-up re-authentication).
  - Back-channel logout: enabled (`bcl_tokens=1` measured; `session_ended=true` on RP-initiated logout).
  - `XD3` status check: 15-minute `offline_access` refresh check remains the authoritative guarantee (Rauthy returned `401 Disabled` on disable and `404 NotFound` on delete immediately). Note: Rauthy `[ephemeral_clients]` is separate from the confidential Claire OIDC client; the confidential `claire` client must allow `offline_access` scope.

### 5.2 `/setup` First-Admin Bootstrap Without Local Passwords

Currently `src/claire/api/accounts_routes/setup.py` validates password policy and writes a local password hash to `auth.db` via `perform_setup` after `complete_setup`. Under D2 (no local passwords):

1. Initial container start provisions `ADMIN_ACCOUNT_ID = 1` in `claire.db` with `status = "setup_required"`, and provisions the initial Rauthy admin user (or operator-configured bootstrap group/role in Rauthy).
2. Unauthenticated `GET /` or `GET /setup` triggers an OIDC sign-in against the authoritative Rauthy OIDC entry (or redirects `/setup` to `/auth/oidc/{id}/start?purpose=setup` when no session exists).
3. On OIDC callback, if `ADMIN_ACCOUNT_ID` still has `status == "setup_required"` and the verified Rauthy ID token satisfies the configured admin bootstrap claim (for example `groups` contains `claire-admins` or `ADMIN_ACCOUNT_ID` bootstrap claim/role), Claire establishes an owner browser session (`__Host-claire_session`) for `ADMIN_ACCOUNT_ID = 1` and redirects to `/setup`.
4. `GET`/`POST /setup` collects only `USERNAME`, `display_name`, and acknowledgement (no password fields). `complete_setup` transitions `ADMIN_ACCOUNT_ID = 1` to `active` and links `(iss, sub)` in `account_identities` atomically inside one boundary without calling `auth_db` password storage (`RD4`).

### 5.3 `/invite/{code}` Signup Without Local Passwords

Currently `src/claire/api/accounts_routes/invites.py` renders both a local `POST /invite/{code}` password form and `_signup_idp_links_html`. Under D2:

1. `GET /invite/{code}` validates the invitation without side effects and renders **only** the `USERNAME` (if not reserved by the invite) / `display_name` + "Continue with Rauthy" OIDC action (no password inputs).
2. Clicking the OIDC signup trigger binds `invite_code` (and chosen/reserved `USERNAME`) to the signed OIDC transaction cookie and redirects to Rauthy (`/auth/v1/oidc/authorize`).
3. On callback, Claire verifies the ID token, atomically consumes the invitation (`uses_count`), creates the `active` account with `(iss, sub)` linked in `account_identities` and an `offline_access` grant stored for `XD3` checks, and issues `__Host-claire_session`. `POST /invite/{code}` password signup is removed.

### 5.4 Sealed Local Credential Surfaces

- Remove `LEGACY_SESSION_COOKIE_NAME` (`claire_session`) fallback (`TODO(P3 G9)` in `src/claire/api/security.py`), leaving `__Host-claire_session` only.
- Seal and retire local password login forms, `/api/me/password`, local passkey/TOTP/recovery-code registration in `src/claire/store/auth_db.py`, and password-based `/api/auth/reauth` (re-authentication goes solely through `/api/auth/reauth/oidc/{id}/start`).

---

## 6. D3: Machine Identities and C-1 Telegram Bot Evolution

**Preservation requirement (`C-1`)**: Telegram bot interaction without opening the web app is a core Claire capability and must **not** be restricted to ingestion only. Telegram is an interactive channel extension for existing Claire accounts.

### 6.1 Implemented State (`RC5`)

`src/claire/telegram/bot.py` runs **per-user-account bots only** (`TELEGRAM_BOT_TOKEN` bound to `ADMIN_ACCOUNT_ID = 1`, plus per-account bots registered at `/account/telegram`), per locked owner decision on 2026-11-30. Shared multi-user bots and dynamic chat linking (`RFC 8628` `/link`) are omitted. Bundle delegation (`_create_support_bundle_for_delivery` and `_create_graph_bundle_for_delivery`) calls the internal HMAC-SHA256 signed Unix socket listener `data/run/bot.sock` (`BOT_INTERNAL_PREFIX = "/internal/bot/v1"`, key `data/auth/bot_service.key`, endpoints `POST /internal/bot/v1/support/bundle` and `POST /internal/bot/v1/support/graph-bundle`) with explicit active `account_id` and `kb_access.decide(..., "settings")` enforcement. Public `X-Session` handling and `/?t=` login magic links are removed completely.

### 6.2 Architecture Choice Under Pure Resource Server (`RD3`)

| Option | How Telegram Bot Authenticates to Claire | Account Scope Model | Status |
| :--- | :--- | :--- | :--- |
| **T1 (Implemented in `RC5`)** | Dedicated internal Unix socket (`data/run/bot.sock`, mode `0660`, never exposed through `ops/edge/claire/routes.conf`) with HMAC service key (`data/auth/bot_service.key`, mode `0600`) + explicit `account_id` envelope ("No account, no action"). Public `X-Session` rejected everywhere. | Strictly per-user-account bots (`TELEGRAM_BOT_TOKEN` for admin, `/account/telegram` for members). Each bot initializes `AccountThemeScope(..., bot_account_id)`; no multi-user shared bot or `RFC 8628` `/link` flow. | **Implemented (`RC5`)** |
| **T2 (`RFC 8693` Token Exchange via Rauthy)** | Bot obtains a user-delegated `at+jwt` via Rauthy `RFC 8693` token exchange (`aud=claire`, `sub=<user>`, `act={"sub":"claire-telegram"}`) when connecting remotely over HTTPS/MCP. | Future remote bot deployment option only. | Deferred (same-host Compose uses `T1`) |

---

## 7. Gateway Context Propagation and Row-Level Permission Isolation

Authentication delegation (`D1`/`D2`) never delegates authorization or row-level data isolation across gateway boundaries.

### 7.1 Gateway Boundary Contract (`ops/edge/claire/routes.conf` and External Proxies)

1. **No trusted plaintext identity headers**: Gateways must **never** forward or mint trusted plaintext identity headers (`X-User-Id`, `X-Account-Id`, `X-Remote-User`, `X-Forwarded-User`).
2. **Strip internal headers at the public edge**: `ops/edge/claire/routes.conf` explicitly clears `X-Session` (and any internal proxy header) on all public ingress locations so external clients cannot spoof internal channels.
3. **Pass-through signed `at+jwt` tokens**: Forward `Authorization: Bearer <token>` unmodified so Claire `api` validates `iss`, `aud`, `sub`, signature, `scope`, and `#1738` client status directly. For multi-hop agent/gateway delegation, use Rauthy `RFC 8693` Token Exchange (`act` claim) rather than plaintext headers.
4. **Anti-cache-poisoning**: Emit `Cache-Control: no-store` and `Vary: Authorization, Cookie` on all authenticated, MCP, and private KB responses so no proxy/gateway ever serves one principal's row to another caller.

### 7.2 Row-Level Permission Isolation Inside Claire (Fail-Closed)

1. **Fail-closed `Principal` (`src/claire/api/principal.py`)**: `request_principal` raises `PrincipalMissing` if middleware did not attach a validated `Principal`; it never falls back to `ANONYMOUS` or admin. Extend `Principal` with an optional `actor_id: str | None = None` (`act.sub`) and `client_id: str | None = None` (`azp`) for `#1738` enforcement and audit logs.
2. **Async MCP `ContextVar` isolation (`src/claire/api/mcp_tools.py`)**: `build_mcp_app` binds `current_principal` from `scope["state"]` per call and always calls `current_principal.reset(token)` in `finally`, preventing cross-task leakage under concurrent MCP requests.
3. **Central capability matrix (`src/claire/accounts/kb_access.py::decide`)**: Every personal and shared KB read/write/curate/admin action evaluates `decide(...)` using `Actor(account_id, scope, is_admin, membership)`, returning consistent `404` (`"not_found"`) for private personal KBs and unknown KB numbers (`PRINCIPLES.md` C1). SQLite queries always bind `theme_id` / `account_id` parameters strictly.

---

## 8. Sidecar Deployment, Hiqlite Backup/Restore, and Cutover Phases

### 8.1 Compose and `cb-manuscript` Integration

- Add `rauthy` service (`ghcr.io/sebadob/rauthy:0.37.2`, ~40 MB RAM, embedded Hiqlite, no PostgreSQL) to `docker-compose.yml` under `CB_UID`/`CB_GID` with read-only config mount and `data/rauthy/` persistence.
- Store generated Rauthy secrets (`encryption` keys, `secret_raft`, `secret_api`, admin/client credentials) under `data/auth/rauthy/` (mode `0700`/`0600`), never in git (`PRINCIPLES.md` B4).
- Extend `ops/cb_manuscript.py` update/backup/restore gates (`PRINCIPLES.md` E1–E3):
  - Trigger Rauthy local Hiqlite backup, run `sqlite3` `PRAGMA integrity_check`, and include the verified backup inside `cb-manuscript` snapshot archives.
  - On restore, boot Rauthy with `HQL_BACKUP_RESTORE` against the verified snapshot and wait for healthy discovery before starting Claire `api` traffic.

### 8.2 Phased Cutover Sequence

| Phase | Scope | Exit Gate |
| :--- | :--- | :--- |
| **`RC0`** | Retire non-standard UX (`telegram-push`, `/oauth/authorize/poll`, `write_choice`/`step_up_password`, CLI & bot `/?t=` login magic links; preserve `feeds.py`/`federation.py` `?t=` iframe tokens). | Unit + E2E tests confirm retired endpoints return `404` and iframe `?t=` rendering still passes. |
| **`RC1`** | Implement pure OAuth 2.1 Resource Server (`/.well-known/oauth-protected-resource`, JWKS `at+jwt` verifier, `iss`/`aud`/`sub`/`scope`/`act`) + `#1738` `authorized_mcp_clients` registry, write-scope guard, and `/account/mcp` revocation UI. | Unit + Docker integration tests verify `401` challenge, `403` unapproved `write`, and instant post-revoke `401`. |
| **`RC2`** | Add `rauthy` sidecar to `docker-compose.yml`, `ops/cb_manuscript.py` (Hiqlite backup/restore), and `ops/edge/claire/routes.conf` internal header stripping + cache headers. | `cb-manuscript` backup/restore round-trip and edge header-strip tests pass. |
| **`RC3`** | Switch D2 to Rauthy OIDC-only (`/setup` OIDC bootstrap, `/invite/{code}` OIDC-only signup, seal local password/passkey/TOTP/reauth, remove `TODO(P3 G9)` `claire_session` fallback). | Real Docker E2E tests cover `/setup`, `/invite/{code}`, step-up, back-channel logout, and `XD3` disable cutoff. |
| **`RC4`** | Remove Claire OAuth AS (`src/claire/api/oauth.py`, `/oauth/*`, `/.well-known/oauth-authorization-server`, `/device`). | All MCP clients authenticate through Rauthy + Claire Resource Server; old AS routes return `404`. |
| **`RC5`** | **Implemented**: Migrate Telegram bot bundle delegation to HMAC Unix socket `bot.sock` (`/internal/bot/v1/support/*`), preserve per-user-account bots only (no shared multi-user bot / `/link`), remove public `X-Session` channel, and add `./cb-manuscript auth-bootstrap`. | Unit + live `serve-api` Unix socket E2E + public `X-Session` rejection (`401`/`403`/`404`) + per-account bot isolation tests pass. |

---

## 9. Locked Owner Decisions (`RD1`–`RD8`) and Verification Plan

### 9.1 Locked Owner Decisions (2026-11-30)

The owner accepted and locked every recommended option on 2026-11-30:

| ID | Decision | Locked Choice (2026-11-30) |
| :--- | :--- | :--- |
| **`RD1`** | Confirm **Rauthy (`v0.37.2`, embedded Hiqlite)** as the target authentication sidecar for cutover (`RC1`–`RC5`). | **Locked — adopt Rauthy `v0.37.2`** (40 MB RSS, Hiqlite backup/restore verified, `XD3` disable cutoff verified, `RFC 8693` `act` verified). |
| **`RD2`** | How should `#1738` silent SSO CIMD `write` issuance be gated (`§4.3`)? | **Locked — two-layer default**: Keep Claire Resource Server write-scope guard (`pending_write` -> `/account/mcp` one-time approval for third-party CIMD clients), and optionally restrict Rauthy `[ephemeral_clients].allowed_scopes` to `readonly` when third-party CIMD clients should never request `write` at all. |
| **`RD3`** | Which C-1 Telegram bot architecture (`§6.2`) should replace ephemeral `X-Session`? | **Locked & Updated (2026-11-30) — Option T1 + per-user-account bots only**: Internal HMAC Unix socket (`data/run/bot.sock` + `data/auth/bot_service.key`) for same-host `bot` -> `api` interactive calls; Telegram bots are bound per user account (`TELEGRAM_BOT_TOKEN` + `/account/telegram`), omitting multi-user shared bots and `RFC 8628` `/link`. |
| **`RD4`** | How should `/setup` admin bootstrap identify the first administrator in Rauthy (`§5.2`)? | **Locked — bootstrap OIDC claim/group** (`claire-admins` group or initial Rauthy admin user created at `cb-manuscript install`) claiming `ADMIN_ACCOUNT_ID = 1` while `status == "setup_required"`. |
| **`RD5`** | Should `/invite/{code}` signup require a pre-existing Rauthy account or allow Rauthy registration during the invite callback (`§5.3`)? | **Locked — invite-gated registration or pre-provisioned Rauthy account**: Claire consumes `/invite/{code}` strictly on callback; Rauthy `open_registration` stays disabled unless paired with invite/domain rules. |
| **`RD6`** | Confirm immediate removal of `RC0` items (`telegram-push`, `write_choice`, CLI/bot `/?t=` magic login links) ahead of full `RC3`/`RC4` cutover. | **Locked — run `RC0` as an independent first cleanup PR** so dead non-standard flows stop accruing maintenance cost immediately. |
| **`RD7`** | Confirm dedicated Rauthy origin (`id.<site>`) vs subpath proxy under the main Claire origin. | **Locked — dedicated origin (`id.<site>`)** to isolate `__Host-claire_session` cookies, CSRF/Origin checks, and `ops/edge/claire/routes.conf`. |
| **`RD8`** | For `client_credentials` machine clients (`D3`), how are Claire KB permissions bound? | **Locked — explicit admin mapping** from Rauthy M2M `client_id` / `sub` to a designated service `account_id` in Claire (preserving "No account, no action"), capped at `readonly` or `write` per mapping. |

### 9.2 Verification Plan (Implemented Alongside `RC0`–`RC5`)

- **Unit tests (module interfaces, I/O, external libraries — `PRINCIPLES.md` A2)**:
  - JWT/JWKS validation (`iss`, `aud`, `typ == "at+jwt"`, `exp`, `sub`, `scope`, `act`), `401`/`403` `WWW-Authenticate` formatting, `#1738` `authorized_mcp_clients` write-scope guard and instant revocation store I/O, `ops/edge/` header-strip nginx rules, and `cb_manuscript.py` Hiqlite backup/restore argument construction.
- **Docker integration tests**:
  - Extend `tests/auth_bench/` and `tests/test_idp_docker.py` to boot Claire `api` + `edge` + `rauthy` together, verifying real Rauthy `at+jwt` tokens through `edge` into Claire `/mcp` and `/api/v1/*`, `#1738` silent CIMD `write` blocking + `/account/mcp` approval/revocation, `/setup` bootstrap, `/invite/{code}` signup, and `XD3` disable/delete cutoff.
- **E2E tests**:
  - Browser Playwright E2E covering Rauthy login redirect -> Claire `/setup`, `/invite/{code}`, `/account/mcp` per-app revoke UI (under `console_ui_consistency.spec.js`), and removal of `e2e/oauth_consent_write_choice.spec.js` alongside `RC0`.
