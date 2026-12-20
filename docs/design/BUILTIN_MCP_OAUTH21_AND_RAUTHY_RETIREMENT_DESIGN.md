# Built-in MCP OAuth 2.1 Authorization Server and Rauthy Retirement Design

- **Status**: Implemented (`BO1`–`BO9`, verified against `HEAD e4aa3d10`, `claire.db` `SCHEMA_VERSION = 95`, `auth.db` `AUTH_DB_SCHEMA_VERSION = 12`): Rauthy is retired (`auth.db` v10 `retire_rauthy_auth_state`), built-in OAuth 2.1 runs via `src/claire/api/oauth.py` and `src/claire/api/oauth_cimd.py` (`/oauth/*`, `/device`, `/.well-known/*`, `/api/me/oauth/grants`, `/api/v1/me/oauth/grants`, `/account/mcp`), with `claire.db` v64/v84/v89 token and client-family schemas.
- **Supersedes**: [`RAUTHY_AUTH_CUTOVER_DESIGN.md`](RAUTHY_AUTH_CUTOVER_DESIGN.md) (`RD1`–`RD8`, `RC1`–`RC4`) and [`INITIAL_DEPLOYMENT_AND_RAUTHY_CONVERGENCE_DESIGN.md`](INITIAL_DEPLOYMENT_AND_RAUTHY_CONVERGENCE_DESIGN.md) (`IC1`–`IC4`, `IC6`–`IC8`).
- **Updates**: [`EXTERNAL_IDP_LOGIN_COMPLETION_DESIGN.md`](EXTERNAL_IDP_LOGIN_COMPLETION_DESIGN.md) (`BO5` removes `GitHubAdapter` and `hosted_domain` / `hd`, retaining pure standard OIDC and `tenant_id`).
- **Related**: [`PRINCIPLES.md`](../PRINCIPLES.md), [`GOALS.md`](../GOALS.md), [`EXTERNAL_IDP_LOGIN_COMPLETION_DESIGN.md`](EXTERNAL_IDP_LOGIN_COMPLETION_DESIGN.md), [`RAUTHY_AUTH_CUTOVER_DESIGN.md`](RAUTHY_AUTH_CUTOVER_DESIGN.md), [`INITIAL_DEPLOYMENT_AND_RAUTHY_CONVERGENCE_DESIGN.md`](INITIAL_DEPLOYMENT_AND_RAUTHY_CONVERGENCE_DESIGN.md), [`AGENT_CLIENT_COMMON_SPEC.md`](AGENT_CLIENT_COMMON_SPEC.md), [`ACCOUNTS.md`](../implementation/ACCOUNTS.md), [`API_AND_MCP_GUIDE.md`](../implementation/API_AND_MCP_GUIDE.md) (§2.5, §3, §4), [`API_HTTP_CONTRACT.md`](../implementation/API_HTTP_CONTRACT.md), [`COMMANDS.md`](../implementation/COMMANDS.md), [`OPERATIONS.md`](../implementation/OPERATIONS.md), [`ENVIRONMENT_VARIABLES.md`](../implementation/ENVIRONMENT_VARIABLES.md), [`SCHEMA_VERSIONING.md`](../implementation/SCHEMA_VERSIONING.md) (`v64`, `v84`, `v89`, `auth.db` `v10`)

---

## 1. Problem Statement and Goal

The Rauthy cutover design (`RD1`–`RD8`, `IC1`–`IC8`) replaced Claire Bible's built-in OAuth 2.1 authorization server with a vendor-neutral resource server anchored to a single external issuer (`CLAIRE_OAUTH_ISSUER`) hosted by the Rauthy sidecar. In practice, that single-issuer design creates three structural defects:

1. **Multi-IdP MCP split-brain**: Users who authenticate into Claire Bible through another standard OIDC Identity Provider (such as Keycloak or Authentik configured in `/admin/idp`) cannot use MCP through Claire Bible. `GET /.well-known/oauth-protected-resource` advertises only the single configured `CLAIRE_OAUTH_ISSUER` (Rauthy), and [`src/claire/api/security.py`](../../src/claire/api/security.py) rejects MCP bearer tokens unless their `(iss, sub)` exists for that single issuer in `auth.db::account_identities`. External organizational IdPs (Keycloak, Authentik) cannot be forced to implement MCP-specific Client ID Metadata Documents (CIMD), RFC 8707 `resource` audience binding, or Claire's `readonly`/`write` scopes.
2. **Rauthy operational and UX friction**: Running Rauthy requires a second public subdomain (`auth.claire.example`), external TLS vhost routing, dual DNS/internal-vs-public backchannel resolution, duplicated account/password management, and Rauthy-specific workarounds (single-use admin gate proxy logic in `edge`, password sync bridges, and Issue `#1738` mitigations for silent SSO `write` issuance and missing per-app user revocation UI).
3. **Unapproved provider drift**: Earlier preparation added Google-specific `hosted_domain` (`hd`) logic and non-OIDC `GitHubAdapter` (`type="github"`) code that the owner never requested and does not support.

This design solves all three problems and specifies safe recovery for already-deployed Rauthy production servers:

- **Built-in MCP OAuth 2.1 Authorization Server**: Retire Rauthy completely and move MCP OAuth 2.1 token issuance back into Claire `api` as a standard OAuth 2.1 Authorization Server supporting CIMD, RFC 7591 Dynamic Client Registration (DCR), RFC 8707 `resource` (`aud`) binding, RFC 9207 `iss`, PKCE `S256`, RFC 7009 revocation, and RFC 8628 Device Flow. Any user who can sign in to Claire (local `scrypt` password or any standard OIDC IdP in `/admin/idp`) can authorize and manage MCP clients cleanly.
- **Pure standard OIDC IdP surface**: Remove `GitHubAdapter`, `GITHUB_ISSUER`, `type="github"`, and Google `hosted_domain` (`hd`), while preserving pure standard OIDC (`type="oidc"`) and `tenant_id` (`tid`).
- **Zero-lockout production recovery**: Converge already-deployed Rauthy production servers back to local/OIDC + built-in OAuth 2.1 via one `./cb-manuscript update` command without data loss, without mutating user `.env` secrets (`PRINCIPLES.md` E2), and without locking out any administrator or user account.

---

## 2. Locked Owner Decisions (`BO1`–`BO9`)

| ID | Decision Area | Locked Choice |
| :--- | :--- | :--- |
| **`BO1`** | **Complete Rauthy Retirement** | Remove the `rauthy` Compose service (`docker-compose.yml`, `docker-compose.dev.yml`), `auth.<domain>` `edge` routing and admin gate (`ops/edge/templates/edge.conf.template`, `ops/edge/claire/rauthy_location.conf`, `ops/edge/claire/cloudflare_ips.conf`, `ops/edge/rauthy_vhost.conf.example`), `ops/rauthy/`, `src/claire/accounts/rauthy_ops.py`, `src/claire/api/accounts_routes/rauthy_gate.py`, `src/claire/api/resource_server.py`, `src/claire/api/resource_server_routes.py`, `src/claire/store/authorized_mcp_clients.py` runtime wiring, `cb-manuscript` Rauthy subcommands (`auth-bootstrap`, `auth-cutover`, `auth-sync`), `claire internal-auth-*` CLI subcommands, and the `"rauthy"` entry in `src/claire/core/log_paths.py::LOG_SUBDIRS`. Restore local `scrypt` password authentication, web `/setup`, `/account/security` password management, and local/OIDC invite signup. |
| **`BO2`** | **Built-in MCP OAuth 2.1 Authorization Server** | Restore and modernize `src/claire/api/oauth.py` (with new `src/claire/api/oauth_cimd.py`) inside Claire `api`. All authenticated Claire accounts—whether signed in via local password or via any standard OIDC IdP in `/admin/idp`—share one session layer (`__Host-claire_session`) and authorize MCP clients through Claire's consent screen. |
| **`BO3`** | **Opaque Tokens with SHA-256 DB Verification** | Issue cryptographically random high-entropy opaque access tokens (`1 h` TTL) and refresh tokens (`30 d` TTL) bound to `account_id`, `client_id`, `granted_scope`, `resource`, and `token_family_id` in `claire.db::oauth_tokens`. Store only `sha256:<64-hex>` digests for `token`, `refresh_token`, `oauth_codes.code`, `oauth_device_codes.device_code`, and confidential DCR `oauth_clients.client_secret` (zero plaintext OAuth secrets in SQLite). Enforce single-use refresh rotation with token-family replay revocation and instant cutoff on grant revoke or account suspend (`XD3`). |
| **`BO4`** | **Protocol Standards Scope** | Implement RFC 9728 Protected Resource Metadata (`/.well-known/oauth-protected-resource` and `/.well-known/oauth-protected-resource/mcp`), RFC 8414 Authorization Server Metadata (`/.well-known/oauth-authorization-server` advertising `client_id_metadata_document_supported: true` and `authorization_response_iss_parameter_supported: true`), CIMD (`draft-ietf-oauth-client-id-metadata-document`), RFC 7591 DCR (`/oauth/register`), RFC 8707 `resource` (`aud`) binding, RFC 9207 `iss` on authorization redirects, mandatory PKCE `S256`, RFC 7009 `/oauth/revoke`, and RFC 8628 Device Flow (`/oauth/device_authorization`, `/device`). |
| **`BO5`** | **Pure Standard OIDC External IdPs (Remove Google and GitHub)** | Remove `GitHubAdapter`, `GITHUB_ISSUER`, `type="github"`, and Google `hosted_domain` (`hd`) from `src/claire/store/auth_db.py`, `src/claire/api/oidc.py`, `src/claire/api/accounts_routes/idp.py`, `src/claire/api/accounts_routes/idp_status.py`, `src/bible/static/js/console_admin.js`, and `src/claire/i18n/locales/{en,ko}.json`. Retain `type="oidc"` and `tenant_id` (`tid`). On startup/load, ignore legacy `"hosted_domain"` fields and skip any legacy `type="github"` entries with a warning log so old `idp_providers.json` files do not crash the server. |
| **`BO6`** | **Retained Independent Upgrades** | Retain `RC5` `src/claire/api/bot_internal.py` (`data/run/bot.sock` + HMAC `bot_service.key`) and permanent removal of `X-Session`, `__Host-claire_session` production cookie hardening, `auth.db` v9 `account_emails` table with `/account/profile` and `/admin/accounts` email editing (without Rauthy sync calls/badges), and recent commits (`TL1`–`TL8` log/time unification and `AC1`–`AC7` alias self-repair). |
| **`BO7`** | **Permanently Retired Non-Standard OAuth UX** | Do not restore Telegram OAuth approval push/polling (`/oauth/authorize/telegram-push`, `/oauth/authorize/poll`), inline consent password step-up or `write_choice` toggle, or CLI/Telegram `/?t=` login magic links. Leave item-bound `usercontent` `iframe` `?t=` tokens untouched. |
| **`BO8`** | **Zero-Lockout Production Recovery** | Converge deployed Rauthy servers via one `./cb-manuscript update` without mutating user `.env` files (`PRINCIPLES.md` E2). Ignore legacy `CLAIRE_AUTH_OIDC_ONLY`, `CLAIRE_OAUTH_*`, `CLAIRE_ADMIN_BOOTSTRAP_*`, and `CB_RAUTHY*` keys cleanly with an informational notice. Quiesce the orphaned `rauthy` container before `claire migrate` (with automatic resume on migration failure), remove it during `docker compose up -d --remove-orphans --wait`, and keep `data/rauthy/` and `data/auth/rauthy/` untouched on disk as cold archive. Run idempotent Rauthy retirement inside `claire migrate` (`idp_providers.json`, `auth.db`), audit all active accounts, and auto-generate a 24-character policy-compliant local recovery password for any active account lacking both a local password and a remaining non-Rauthy OIDC identity. Provide `./cb-manuscript app reset-password` (`claire reset-password`) for operator recovery, and keep `cb-manuscript restore` compatible with pre-retirement backups. |
| **`BO9`** | **Explicit Consent and Console UI Grant Management** | Replace `/api/me/mcp/clients` with `/api/me/oauth/grants` and `/api/v1/me/oauth/grants`. Display active MCP OAuth grants on `/account/mcp` inside `src/claire/api/templates/console_shell.html` using `src/claire/api/accounts_routes/console_ui.py`, `ClaireConsoleUI`, `.console-subcard`, and `.pref-btn-danger` per the Console UI rules in [`AGENTS.md`](../../AGENTS.md). |

---

## 3. Data Architecture and Schema Evolution (`Data Graph 1`)

### 3.1 Cross-Store Entity Relationship Diagram (`claire.db` vs `auth.db`)

Credential secrets and external OIDC mappings remain physically isolated in `data/auth/auth.db` (`PRINCIPLES.md` A4, B4). Built-in OAuth 2.1 client, authorization code, pending consent transaction, device code, and hashed bearer/refresh token state reside in `claire.db` alongside `accounts` and `auth_sessions`, linked logically by `account_id` and `session_nonce`.

```mermaid
erDiagram
    ACCOUNTS {
        int id PK
        int public_id UK
        string username UK
        string role
        string status
        string display_name
        float updated_at
    }
    AUTH_SESSIONS {
        string session_token PK
        string nonce UK
        int account_id FK
        string scope
        float authenticated_at
        float expires_at
    }
    OAUTH_CLIENTS {
        string client_id PK
        string client_secret "sha256 digest or NULL for public"
        string client_name
        string redirect_uris "JSON array"
        float created_at
    }
    OAUTH_PENDING_REQUESTS {
        string tx_id PK
        string client_id
        string client_name
        string redirect_uri
        string code_challenge
        string code_challenge_method
        string scope
        string resource "RFC 8707 canonical target"
        string state
        int account_id FK
        float created_at
        float expires_at
        float consumed_at
    }
    OAUTH_CODES {
        string code PK "sha256:<hex>"
        string client_id
        string client_name
        string redirect_uri
        string code_challenge
        string code_challenge_method
        string scope
        string granted_scope
        string resource "RFC 8707 canonical target"
        int account_id FK
        float expires_at
    }
    OAUTH_TOKENS {
        string token PK "sha256:<hex>"
        string refresh_token UK "sha256:<hex>"
        string client_id
        string client_name
        string scope
        string granted_scope
        string resource "RFC 8707 canonical target"
        string token_family_id
        int account_id FK
        float created_at
        float expires_at
        float refresh_expires_at
        float rotated_at
        float revoked_at
        float last_used_at
    }
    OAUTH_DEVICE_CODES {
        string device_code PK "sha256:<hex>"
        string user_code UK
        string client_id
        string client_name
        string scope
        string resource "RFC 8707 canonical target"
        string status
        int account_id FK
        int interval
        float last_poll_at
        float created_at
        float expires_at
    }
    ACCOUNT_PASSWORDS {
        int account_id PK "auth.db"
        string password_hash "scrypt"
        float updated_at
    }
    ACCOUNT_EMAILS {
        int account_id PK "auth.db"
        string email
        string source
        int rauthy_synced "legacy inert 0"
        float updated_at
    }
    ACCOUNT_IDENTITIES {
        string iss PK "auth.db (external OIDC only)"
        string sub PK "auth.db"
        int account_id "links to ACCOUNTS.id"
        string provider_id "never rauthy or github"
        int created_account
        float last_login_at
    }
    IDP_SESSIONS {
        string session_nonce PK "links to AUTH_SESSIONS.nonce"
        string provider_id
        string iss
        string sub
        string refresh_token_enc
        float next_check_at
    }

    ACCOUNTS ||--o{ AUTH_SESSIONS : "holds"
    ACCOUNTS ||--o{ OAUTH_PENDING_REQUESTS : "consents"
    ACCOUNTS ||--o{ OAUTH_CODES : "authorizes"
    ACCOUNTS ||--o{ OAUTH_TOKENS : "grants"
    ACCOUNTS ||--o{ OAUTH_DEVICE_CODES : "verifies"
    ACCOUNTS ||--o| ACCOUNT_PASSWORDS : "local_auth"
    ACCOUNTS ||--o| ACCOUNT_EMAILS : "profile_email"
    ACCOUNTS ||--o{ ACCOUNT_IDENTITIES : "oidc_links"
    AUTH_SESSIONS ||--o| IDP_SESSIONS : "xd3_monitor"
```

### 3.2 `claire.db` Schema Version `64` (`_migrate_v64_oauth_resource_and_hash`)

The schema version in [`src/claire/store/db.py`](../../src/claire/store/db.py) advances idempotently from `63` to `64`:

1. **Additive columns**:
   - `_ensure_column` adds `resource TEXT` to `oauth_codes`, `oauth_pending_requests`, `oauth_tokens`, and `oauth_device_codes`.
   - `_ensure_column` adds `client_name TEXT` to `oauth_codes` and `oauth_tokens` so `/account/mcp` displays client labels accurately for both CIMD and DCR clients without live network fetches.
2. **Digest-only OAuth secrets**:
   - Delete any leftover rows in `oauth_codes`, `oauth_pending_requests`, and `oauth_device_codes` where identifiers are unhashed (`NOT LIKE 'sha256:%'`).
   - Revoke or digest-convert any pre-cutover `oauth_tokens` rows lacking `sha256:` prefixes (`revoked_at = COALESCE(revoked_at, now)`) so no raw token remains valid or exposed in `claire.db`.
   - Confidential DCR `oauth_clients.client_secret` values are hashed with `sha256:<64-hex>` at registration and verified with constant-time `hmac.compare_digest` at `/oauth/token` and `/oauth/revoke`.
3. **Inert tables & bundle exclusions**:
   - Keep `authorized_mcp_clients` (`claire.db`) and `rauthy_admin_gates` (`auth.db`) untouched as inert tables with no `DROP TABLE`, preserving non-destructive forward/backward schema safety (`PRINCIPLES.md` A3).
   - Keep `oauth_clients`, `oauth_codes`, `oauth_tokens`, `oauth_pending_requests`, `oauth_device_codes`, and `auth_sessions` excluded from graph-bundle exports (`src/claire/ops/graph_bundle.py`).
4. **`auth.db` compatibility**:
   - `auth.db` remains at `AUTH_DB_SCHEMA_VERSION = 10` (or increments cleanly only if new metadata is required). `account_emails.rauthy_synced` stays in the schema as an inert integer column written as `0` by web email updates.

---

## 4. Runtime and Recovery Workflows (`Workflow Graphs 1–3`)

### 4.1 Workflow 1: Multi-IdP Authentication to MCP OAuth 2.1 (`CIMD` / `DCR` + `PKCE` + `RFC 8707`)

```mermaid
sequenceDiagram
    autonumber
    participant Client as "MCP Client (Claude, ChatGPT, Antigravity)"
    participant User as "User Browser"
    participant API as "Claire api (OAuth 2.1 AS + RS)"
    participant IdP as "External Standard OIDC IdP (Keycloak / Authentik)"
    participant Origin as "CIMD Metadata URL (https://client.example/...)"

    Client->>API: "GET or POST /mcp (no bearer token)"
    API-->>Client: "401 + WWW-Authenticate: Bearer resource_metadata=https://claire.example/.well-known/oauth-protected-resource"
    Client->>API: "GET /.well-known/oauth-protected-resource"
    API-->>Client: "200 {resource: https://claire.example/mcp, authorization_servers: [https://claire.example]}"
    Client->>API: "GET /.well-known/oauth-authorization-server"
    API-->>Client: "200 {client_id_metadata_document_supported: true, scopes_supported: [readonly, write], ...}"

    User->>API: "GET /oauth/authorize?client_id=...&redirect_uri=...&code_challenge=...&code_challenge_method=S256&resource=https://claire.example/mcp&scope=..."
    alt "client_id is HTTPS URL (CIMD)"
        API->>Origin: "SSRF-safe HTTPS GET client_id (follow_redirects=false, allow_private=false)"
        Origin-->>API: "200 JSON client metadata (client_id, client_name, redirect_uris)"
    else "client_id is DCR ID"
        API->>API: "Look up oauth_clients in claire.db"
    end
    API->>API: "Validate redirect_uri, PKCE S256, RFC 8707 resource; store oauth_pending_requests (tx_id)"

    alt "No active Claire browser session"
        API-->>User: "302 /login?oauth_tx=<tx_id>"
        alt "User logs in via local password"
            User->>API: "POST /api/auth/login (scrypt verify)"
        else "User logs in via Keycloak / Authentik OIDC"
            API-->>IdP: "302 /auth/oidc/{id}/start -> OIDC authorize (PKCE + nonce)"
            IdP-->>API: "GET /auth/oidc/{id}/callback -> verify ID token + link/find (iss, sub)"
        end
        API-->>User: "Set __Host-claire_session cookie + 303 /oauth/authorize?tx=<tx_id>"
    end

    API-->>User: "200 Consent HTML (client_name, client_id, account, scope, resource)"
    User->>API: "POST /oauth/authorize (decision=approve, tx_id, same-origin)"
    API->>API: "Store sha256(code) in oauth_codes bound to account_id, scope, resource"
    API-->>User: "302 redirect_uri?code=...&state=...&iss=https://claire.example"

    Client->>API: "POST /oauth/token (grant_type=authorization_code, code, code_verifier, client_id, redirect_uri, resource)"
    API->>API: "Verify code digest, PKCE S256, client_id, redirect_uri, resource; consume single-use code"
    API->>API: "Insert sha256(access_token) and sha256(refresh_token) in oauth_tokens"
    API-->>Client: "200 {access_token, token_type: Bearer, expires_in: 3600, refresh_token, scope}"

    Client->>API: "POST /mcp (Authorization: Bearer <access_token>)"
    API->>API: "validate_oauth_binding(sha256(token), expected_resource=https://claire.example/mcp)"
    API-->>Client: "200 MCP Response"

    Note over API,IdP: "XD3 Coupling: If IdP disables user (15-min scheduler) or admin suspends account, oauth_tokens are immediately revoked."
```

### 4.2 Workflow 2: Headless RFC 8628 Device Flow

```mermaid
sequenceDiagram
    autonumber
    participant CLI as "Headless Client / CLI"
    participant API as "Claire api (/oauth/device_authorization, /device, /oauth/token)"
    participant Browser as "Authenticated Browser"

    CLI->>API: "POST /oauth/device_authorization (client_id, scope, resource)"
    API->>API: "Resolve CIMD or DCR client_id, validate scope and resource, store sha256(device_code) + user_code"
    API-->>CLI: "200 {device_code, user_code, verification_uri: https://claire.example/device, verification_uri_complete, expires_in: 600, interval: 5}"
    Browser->>API: "GET /device?user_code=XXXX-YYYY (redirects to /login?next=... if signed out)"
    API-->>Browser: "200 Device Approval Page (client_name, client_id, scope, resource)"
    Browser->>API: "POST /device (user_code, action=approve, same-origin)"
    API->>API: "Mark oauth_device_codes status=approved, bind account_id"
    CLI->>API: "POST /oauth/token (grant_type=urn:ietf:params:oauth:grant-type:device_code, device_code, client_id, resource)"
    API->>API: "Consume approved device code, issue sha256-stored opaque access + refresh tokens"
    API-->>CLI: "200 {access_token, token_type: Bearer, expires_in: 3600, refresh_token, scope}"
```

### 4.3 Workflow 3: Deployed Production Server Zero-Lockout Recovery (`./cb-manuscript update`)

```mermaid
flowchart TD
    Start["Operator runs ./cb-manuscript update on live Rauthy host"] --> SyncEnv["Sync new template env keys cleanly; ignore retired CB_RAUTHY/CLAIRE_OAUTH_* keys (do not overwrite .env)"]
    SyncEnv --> Pull["git pull + re-exec updated cb-manuscript if code changed"]
    Pull --> Build["Build updated api, fedify, and Rauthy-free edge images while current stack still serves"]
    Build --> StopAll["Stop all Compose project containers by project label (stops orphan rauthy cleanly too)"]
    StopAll --> MigrateRun["Run one-off claire migrate container"]
    MigrateRun --> MigrateFail{"Migration succeeded?"}
    MigrateFail -- "No" --> RollbackStart["Resume previously stopped project containers (including rauthy)"]
    RollbackStart --> Abort["Exit non-zero cleanly (zero partial state)"]
    MigrateFail -- "Yes" --> MigrateSteps["1. claire.db -> v64 (resource, sha256 tokens)<br/>2. retire_rauthy_auth_state (remove rauthy from idp_providers.json and auth.db links)<br/>3. Check every active account for password OR external OIDC link<br/>4. Auto-issue 24-char recovery password if an active account has neither"]
    MigrateSteps --> Archive["Leave data/rauthy/ and data/auth/rauthy/ untouched on disk as cold archive"]
    Archive --> UpOrphans["docker compose up -d --remove-orphans --wait (removes rauthy container, starts 7-service stack)"]
    UpOrphans --> Ready["Live server accepts local password + external OIDC + built-in MCP OAuth 2.1<br/>Old MCP tokens get 401 + PRM header and clients auto re-discover Claire AS"]
```

---

## 5. OAuth 2.1 Authorization Server and Security Specification

### 5.1 Endpoints and Discovery Contract

| Method & Path | Standard | Auth & CSRF | Cache-Control | Behavior |
| :--- | :--- | :--- | :--- | :--- |
| `GET`, `HEAD /.well-known/oauth-protected-resource` | RFC 9728 | Public | `public, max-age=3600` | Returns `{resource: "{public_origin}/mcp", authorization_servers: ["{public_origin}"], scopes_supported: ["readonly", "write"], bearer_methods_supported: ["header"]}`. |
| `GET`, `HEAD /.well-known/oauth-protected-resource/mcp` | RFC 9728 | Public | `public, max-age=3600` | Path-scoped alias returning the exact same PRM JSON. |
| `GET`, `HEAD /.well-known/oauth-authorization-server` | RFC 8414 | Public | `public, max-age=3600` | Advertises `issuer: "{public_origin}"`, `authorization_endpoint`, `token_endpoint`, `registration_endpoint`, `revocation_endpoint`, `device_authorization_endpoint`, `scopes_supported: ["readonly", "write"]`, `response_types_supported: ["code"]`, `grant_types_supported: ["authorization_code", "refresh_token", "urn:ietf:params:oauth:grant-type:device_code"]`, `code_challenge_methods_supported: ["S256"]`, `token_endpoint_auth_methods_supported: ["none", "client_secret_basic", "client_secret_post"]`, `client_id_metadata_document_supported: true`, and `authorization_response_iss_parameter_supported: true`. |
| `POST /oauth/register` | RFC 7591 | Public (rate-limited) | `no-store` | Registers dynamic clients in `claire.db::oauth_clients`. Validates `redirect_uris`, enforces `https://` or loopback `http://`, hashes `client_secret` (`sha256:<64-hex>`) when confidential (`client_secret_basic`/`client_secret_post`), returns plaintext secret once in `201 Created`. |
| `GET`, `POST /oauth/authorize` | OAuth 2.1 + PKCE + RFC 9207 | Cookie session (`__Host-claire_session`) + `same_origin` on POST | `no-store` | Validates `client_id` (CIMD URL or DCR ID), `redirect_uri`, `response_type=code`, `code_challenge` (`S256` required), `scope` (`readonly`/`write`), and optional RFC 8707 `resource`. Stores single-use `tx_id` if sign-in is needed (`/login?oauth_tx=...`), renders explicit consent HTML, and redirects with `code`, optional `state`, and `iss={public_origin}`. |
| `POST /oauth/token` | OAuth 2.1 + RFC 8707 + RFC 8628 | Client auth (`none`, `client_secret_basic`, `client_secret_post`) | `no-store` | Supports `authorization_code` (mandatory PKCE `S256` + matching `redirect_uri` + matching `resource`), `refresh_token` (single-use rotation, token-family replay revocation, non-escalation scope check, `resource` check), and `urn:ietf:params:oauth:grant-type:device_code`. Verifies account is `active`. Issues opaque access + refresh tokens (`sha256`-stored). |
| `POST /oauth/revoke` | RFC 7009 | Client auth matching token `client_id` | `no-store` | Revokes by access token digest, refresh token digest, and token family. Always returns `200 {}` for syntactically valid requests without leaking existence. |
| `POST /oauth/device_authorization` | RFC 8628 | Public (rate-limited) | `no-store` | Resolves DCR or CIMD `client_id`, validates `scope` and optional `resource`, creates `oauth_device_codes` row (`sha256(device_code)`), returns `user_code`, `verification_uri`, and `verification_uri_complete`. |
| `GET`, `POST /device` | RFC 8628 | Cookie session + `same_origin` on POST | `no-store` | Renders approval/denial UI showing `client_name`, `client_id`, `scope`, and `resource`; binds authenticated `account_id` on approval. |
| `GET`, `POST`, `DELETE /api/me/oauth/grants` and `/api/v1/me/oauth/grants` | Console API | Cookie or Bearer + `same_origin` on Cookie writes | `no-store` | Lists active grants (`grant_id`, `client_id`, `client_name`, `scope`, `resource`, `created_at`, `expires_at`, `last_used_at`) for the caller account and revokes by `grant_id`, `client_id`, or `revoke_all=true`. |

### 5.2 CIMD (`src/claire/api/oauth_cimd.py`)

CIMD (`draft-ietf-oauth-client-id-metadata-document`) allows modern MCP clients (such as Claude and ChatGPT) to use an HTTPS metadata document URL as their `client_id` without pre-registration. Because Claire fetches that URL from the server, strict validation and SSRF hardening are mandatory (`PRINCIPLES.md` B2):

1. **URL `client_id` syntax rules**:
   - Recognized as a CIMD identifier when `client_id` starts with `https://` (or `http://` only when injected/explicitly enabled under controlled unit tests; raw HTTP is forbidden in production). Any `http://` client ID outside test overrides is rejected as `invalid_client`.
   - Total length `<= 2048` characters; valid ASCII URL only.
   - Must contain a DNS hostname (reject raw IPv4/IPv6 literals, `localhost`, `.local`, `.internal`, empty host, userinfo `user:pass@`, fragment `#...`, or dot-segments `/../` / `/./`).
   - Must contain a non-empty, non-root path (e.g. `https://client.example/oauth/metadata.json`; reject bare origins like `https://client.example` or `https://client.example/`).
2. **SSRF-safe HTTP fetch**:
   - Resolve DNS and validate **every resolved IP address** using [`src/claire/ingest/fetchers/http.py::check_ip_safety`](../../src/claire/ingest/fetchers/http.py) with `allow_private=False` and empty allowlist: unconditionally blocks loopback (`127.0.0.0/8`, `::1`), RFC 1918 private networks (`10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`), cloud metadata / link-local (`169.254.0.0/16`, `fe80::/10`), CGNAT/Tailscale (`100.64.0.0/10`), ULA (`fc00::/7`), and multicast.
   - Connect using pinned resolved IP with SNI/Host preservation (eliminating DNS rebinding), `follow_redirects=False` (HTTP 3xx redirects are rejected), `5.0 s` total timeout, and a hard `65536` byte (`64 KiB`) response body limit.
   - Require HTTP `200` and JSON `Content-Type` (`application/json` or `+json`).
   - Test isolation: accept a clean async fetcher dependency seam for deterministic unit tests without weakening default SSRF checks.
3. **Document schema & security rules**:
   - Parse JSON object; verify `metadata["client_id"] == client_id` (exact byte-for-byte match).
   - Require `redirect_uris` to be a non-empty list of strings (max 16 entries), each passing `_is_safe_redirect_uri` (`https://` or loopback `http://127.0.0.1` / `http://[::1]` / `http://localhost`; fragments `#` and dangerous schemes such as `javascript:`, `data:`, `file:` forbidden).
   - Reject confidential symmetric authentication (`token_endpoint_auth_method` in `client_secret_basic`, `client_secret_post`, `client_secret_jwt`) on CIMD clients because CIMD documents are public; default to `"none"`.
   - Verify the requested `redirect_uri` matches one of `metadata["redirect_uris"]` exactly (with RFC 8252 §7.3 dynamic loopback port flexibility allowed only when scheme, loopback host, and path match identically). The loopback hosts are `127.0.0.1`, `::1`, and `localhost`: Claude Code and Claude Desktop register `http://localhost/callback` and `http://127.0.0.1/callback` and listen on a free port of the same host. The registered host and the requested host must be the same.
   - Consent page: a browser applies the CSP `form-action` directive to each redirect after a form submission. The base policy permits `'self'` and `https:`. For an `http` loopback `redirect_uri`, the answer with the consent form adds the source of that target (`http://localhost:<port>`, `http://127.0.0.1:<port>`, or `http:` for `::1`, because CSP has no host source for an IPv6 literal).
   - Sanitize `client_name` (strip control characters, cap at `120` chars; fall back to `urlsplit(client_id).netloc`).
4. **Bounded cache & amplification defense**:
   - In-memory LRU cache (`max_entries = 256`) honoring HTTP `Cache-Control: max-age` clamped to `[300 s, 86400 s]` (default `300 s`).
   - Cache fetch/validation failures briefly (`30 s` negative cache) per `client_id` and rate-limit uncached CIMD fetches per client IP to prevent outbound DoS amplification.

### 5.3 RFC 8707 `resource` (`aud`) Binding

- **Canonical resource**: `canonical_mcp_resource(public_origin)` resolves to `"{public_origin}/mcp"`.
- **Normalization & validation**:
  - When a client omits `resource` on `/oauth/authorize`, `/oauth/token`, or `/oauth/device_authorization` (legacy compatibility), bind the record to `canonical_mcp_resource(public_origin)`.
  - When `resource` is provided, reject URLs containing fragments (`#`), query strings (`?`), relative paths, or origins differing from `public_origin` (`error="invalid_target"`). Accept exact `"{public_origin}/mcp"` and origin-root `"{public_origin}"` (normalized to `"{public_origin}/mcp"`). Repeated `resource` parameters with conflicting values are rejected with `invalid_target`.
- **Enforcement across grant lifecycle**:
  - Persist `resource` in `oauth_pending_requests`, `oauth_codes`, `oauth_device_codes`, and `oauth_tokens`.
  - Require `/oauth/token` (`authorization_code` and `device_code` grants) to validate any submitted `resource` against the stored authorization `resource`.
  - Require `refresh_token` grants to forbid switching `resource` outside the original grant's `resource`.
  - Verify `row["resource"] == canonical_mcp_resource(public_origin)` inside [`src/claire/store/accounts.py::validate_oauth_binding`](../../src/claire/store/accounts.py) and [`src/claire/api/security.py::_validate_oauth_token`](../../src/claire/api/security.py) (treating empty `resource` strictly only if pre-v64; v64 revokes pre-v64 unhashed tokens).

### 5.4 Opaque Token Security and `XD3` Lifecycle Coupling

- Store `oauth_tokens.token = "sha256:" + sha256(raw).hexdigest()` and similarly for `refresh_token`, `oauth_codes.code`, and `oauth_device_codes.device_code`. Lookup accepts the raw bearer token on the wire and queries indexed digest columns.
- Rotate `refresh_token` atomically on every use; replay of an already-rotated `refresh_token` revokes every active row sharing `token_family_id`.
- **Scope rules**: Enforce valid scope tokens (`readonly` or `write`; default `readonly`). Never escalate scopes on refresh.
- **Immediate revocation coupling (`XD3`)**:
  - When [`src/claire/api/accounts_routes/idp_status.py`](../../src/claire/api/accounts_routes/idp_status.py) detects an IdP-disabled user on its 15-minute `offline_access` check, or an OIDC Back-Channel Logout ends access, or [`src/claire/store/accounts.py`](../../src/claire/store/accounts.py) suspends/deletes/purges an account, all active `oauth_tokens` for that `account_id` are immediately marked revoked (`revoked_at = now`).
  - `_validate_oauth_token` binds via [`src/claire/store/accounts.py`](../../src/claire/store/accounts.py) and rejects any non-`active` account (`suspended`, `pending`, `deleted`), guaranteeing zero post-disable MCP access.

### 5.5 Consent Screen and `/account/mcp` Console UI

- **Explicit consent (`BO7`, `BO9`)**: Both `/oauth/authorize` and `/device` display the requesting `client_name`, `client_id` (annotated with origin for CIMD or `"Registered client"` for DCR), the authenticated Claire account (`username`), requested scope (`readonly` or `write`), and target `resource`. Approving `write` triggers a user notification (`events.py`) just as before.
- **`401` / `403` challenges**: Unauthenticated or invalid-token requests to `/mcp` receive `401 Unauthorized` with `WWW-Authenticate: Bearer resource_metadata="{public_origin}/.well-known/oauth-protected-resource"`. `readonly` tokens calling write tools receive `403 Forbidden` with `WWW-Authenticate: Bearer error="insufficient_scope", scope="write"`.
- **`/account/mcp` grant panel**: Replaces `/api/me/mcp/clients` cleanly with `/api/me/oauth/grants` (`GET` / `POST` / `DELETE`, mirrored on `/api/v1/me/oauth/grants`), rendered inside `console_shell.html` using [`src/claire/api/accounts_routes/console_ui.py`](../../src/claire/api/accounts_routes/console_ui.py) and `ClaireConsoleUI` (`src/bible/static/js/console_syndication.js` or `console_account.js`) with top-level `.console-subcard` blocks and `.pref-btn-danger` revocation actions (single grant revoke, client revoke, and "Revoke all").

---

## 6. Pure Standard OIDC Cleanup (`BO5`)

Remove all unapproved Google (`hosted_domain`/`hd`) and GitHub (`GitHubAdapter`, `type="github"`) code while preserving pure standard OIDC (`type="oidc"`) and `tenant_id` (`tid`):

| Component | Exact Removal Scope (`BO5`) | Compatibility Behavior |
| :--- | :--- | :--- |
| [`src/claire/store/auth_db.py`](../../src/claire/store/auth_db.py) | Remove `GITHUB_ISSUER`; change `IdpProviderMeta.type` from `Literal["oidc", "github"]` to `Literal["oidc"]`; remove `hosted_domain` from `IdpProviderMeta` and serialization. | When reading legacy `data/auth/idp_providers.json`, ignore unknown `"hosted_domain"` keys and skip any entry with `type="github"` with a warning log. |
| [`src/claire/api/oidc.py`](../../src/claire/api/oidc.py) | Remove `GitHubAdapter` class and export; remove `hd` query parameter and `hd` ID-token claim check. | Keep `OidcClient`, PKCE `S256`, `nonce`, `RS256`/`ES256`, JWKS refresh, Back-Channel Logout, `offline_access` refresh, and `tenant_id` (`tid`) verification. |
| [`src/claire/api/accounts_routes/idp.py`](../../src/claire/api/accounts_routes/idp.py) | Remove `GitHubAdapter` import/branches, `type == "github"` checks, `hosted_domain` fields/validation, and `trusted_github` warnings. | Accept `type="oidc"` only on `/api/admin/idp` create/update. |
| [`src/claire/api/accounts_routes/idp_status.py`](../../src/claire/api/accounts_routes/idp_status.py) | Remove `type == "github"` skip branches (only standard OIDC entries exist). | — |
| [`src/bible/static/js/console_admin.js`](../../src/bible/static/js/console_admin.js) | Remove `<option value="github">` provider type selector and `hosted_domain` (`hd`) form input and payload fields. | Retain `oidc` form with `tenant_id` (`tid`), `signup_claim`, `reauth_max_age`, and `reauth_session`. |
| [`src/claire/i18n/locales/en.json`](../../src/claire/i18n/locales/en.json), [`ko.json`](../../src/claire/i18n/locales/ko.json) | Remove `github` provider labels, `trusted_github`, and `hosted_domain` keys; remove Rauthy UI strings while adding built-in OAuth consent/device/grant strings if needed. | Run `tests/test_i18n.py` to keep `en` and `ko` keys symmetric. |

---

## 7. Rauthy Retirement and Retention Inventory

### 7.1 Files to Delete

| Category | Paths to Delete |
| :--- | :--- |
| **Runtime & Auth Store** | `src/claire/accounts/rauthy_ops.py`, `src/claire/api/accounts_routes/rauthy_gate.py`, `src/claire/api/resource_server.py`, `src/claire/api/resource_server_routes.py`, `src/claire/store/authorized_mcp_clients.py` |
| **Ops, Edge, Templates** | `ops/rauthy/config.toml.template`, `ops/rauthy/secrets.toml.template`, `ops/edge/claire/rauthy_location.conf`, `ops/edge/rauthy_vhost.conf.example` |
| **Rauthy-Specific Tests & Bench** | `tests/test_rauthy_ops_cli.py`, `tests/test_rauthy_cutover_ops.py`, `tests/test_rauthy_docker_e2e.py`, `tests/test_rauthy_admin_gate.py`, `tests/test_edge_rauthy_gate_nginx.py`, `tests/test_rc3_oidc_only.py`, `tests/test_resource_server.py`, `tests/auth_bench/` (or archive outside test discovery if historical evidence only — confirm clean deletion with owner's B-1 decision), `e2e/rauthy_security_and_login.spec.js` |

### 7.2 Files to Modify

| Layer | Files | Key Changes |
| :--- | :--- | :--- |
| **Config & Logging** | `src/claire/core/config.py`, `src/claire/core/log_paths.py`, `src/claire/cli.py` | Remove `oauth_issuer`, `oauth_jwks_uri`, `oauth_require_at_jwt_typ`, `oauth_trusted_write_clients`, `oauth_service_accounts`, `auth_oidc_only`, `admin_bootstrap_*` from `Settings` (while `extra="ignore"` ignores old keys in `.env`); drop `"rauthy"` from `LOG_SUBDIRS`; remove `internal-auth-bootstrap`, `internal-auth-cutover`, `internal-auth-status`, `internal-auth-sync`; add `claire reset-password` and `retire_rauthy_auth_state` call in `cmd_migrate`. |
| **DB & Accounts Store** | `src/claire/store/db.py`, `src/claire/store/accounts.py`, `src/claire/store/auth_db.py` | Bump `SCHEMA_VERSION` to `64`; restore OAuth DB helpers with `sha256:` digests + `resource` + `client_name`; keep `validate_oauth_binding` with `sha256:` lookup and canonical `resource` check; add `retire_rauthy_auth_state` helper in `auth_db.py`; remove Google/GitHub types. |
| **API & Routes** | `src/claire/api/oauth.py` (re-introduced), `src/claire/api/oauth_cimd.py` (new), `src/claire/api/server.py`, `src/claire/api/security.py`, `src/claire/api/oidc.py`, `src/claire/api/accounts_routes/{__init__,admin,console,console_syndication_panels,features,idp,idp_status,invites,login,me,setup}.py` | Mount built-in OAuth 2.1 + PRM + `/api/me/oauth/grants` + `/api/v1/me/oauth/grants`; remove `rauthy_gate` and `resource_server`; restore `/setup` and local password + invite signup flows; remove `auth_oidc_only` sealing, `managing_idp_entry` Rauthy locks, Rauthy email/timezone/password sync calls, and Rauthy security portal cards. Retain `bot_internal.py` and `__Host-claire_session`. |
| **Ops & Containers** | `docker-compose.yml`, `docker-compose.dev.yml`, `ops/edge/templates/edge.conf.template`, `ops/edge/claire/routes.conf`, `ops/edge/claire/cloudflare_ips.conf`, `ops/cb_manuscript.py`, `.env.example`, `.env.dev.example` | Remove `rauthy` service, `CLAIRE_RAUTHY_INTERNAL_URL`, `CLAIRE_EDGE_AUTH_HOST`, `CLAIRE_EDGE_CF_ONLY`, `@rauthy*`, `/_claire_gate/*`; retain `CLAIRE_CLOUDFLARE_IPS_ONLY` in Claire `api` middleware; remove Rauthy subcommands (`auth-bootstrap`, `auth-cutover`, `auth-sync`) and `_prepare_rauthy_mounts`; update `_stop_current_project`, `command_install`, `command_update`, `command_preflight`, `command_backup`, `command_restore` for clean Rauthy-free operation + safe convergence. |
| **Support Bundle** | `src/claire/ops/support_bundle.py`, `src/claire/ops/support_bundle_services.py` | Remove `rauthy` container, `rauthy_admin_gates`, and `rauthy` config/DNS probes; add safe built-in OAuth 2.1 health summary (`oauth_clients` count, active `oauth_tokens` count — zero secrets or tokens). |
| **Frontend & i18n** | `src/bible/static/js/{api_endpoints,console_account,console_admin,console_syndication}.js`, `src/claire/i18n/locales/{en,ko}.json` | Remove Rauthy gate/passkey/password-policy UI, GitHub option, and `hosted_domain`; add `/account/mcp` OAuth grant management UI under `ClaireConsoleUI`. |
| **Current-State Docs** | `docs/implementation/*.md`, `docs/implementation/openapi.yaml`, `README.md` | Synchronize in `BO-P6` once code changes are complete (`PRINCIPLES.md` F2). |

### 7.3 Legacy Artifacts Tolerated Without Breakage (`PRINCIPLES.md` A3, E2)

- **SQLite tables kept inert**: `claire.db::authorized_mcp_clients` and `auth.db::rauthy_admin_gates` remain untouched in existing databases (no `DROP TABLE`, avoiding upgrade/downgrade schema fragility).
- **`.env` variables tolerated silently**: `Settings` uses `extra="ignore"`, and `ops/cb_manuscript.py` accepts existing `CLAIRE_AUTH_OIDC_ONLY`, `CLAIRE_OAUTH_*`, `CLAIRE_ADMIN_BOOTSTRAP_*`, `CB_RAUTHY*` lines in `.env` without raising preflight errors and without rewriting user configuration (`PRINCIPLES.md` E2), emitting only a short notice that those keys are retired.

---

## 8. Existing Production Server Safe Recovery (`BO8`)

An already-deployed Rauthy production host (such as a server running `CLAIRE_AUTH_OIDC_ONLY=1` with `auth.claire.example`, active accounts mapped to `provider_id="rauthy"`, stored `account_emails`, and pre-cutover `account_passwords`) MUST return cleanly on a single `./cb-manuscript update` command.

### 8.1 Container Transition & Orphan Quiescence

1. While git pull, Python script re-exec, and `docker compose build` run, existing containers (`api`, `fedify`, `edge`, `bot`, workers, `rauthy`) stay up.
2. `_stop_current_project` in [`ops/cb_manuscript.py`](../../ops/cb_manuscript.py) queries running containers by Compose project label (`docker ps -q --filter label=com.docker.compose.project=<project>`) in addition to Compose services, so the orphaned `rauthy` container is cleanly stopped **before** `claire migrate` even though the new `docker-compose.yml` no longer declares `rauthy`.
3. If `claire migrate` fails for any reason, `_resume_after_failed_transition` restarts the exact previously stopped containers (including `rauthy`) so the live server is never left half-down.
4. Once `claire migrate` succeeds, `docker compose up -d --remove-orphans --wait` removes the stopped `rauthy` container cleanly while leaving `data/rauthy/` and `data/auth/rauthy/` untouched on disk as a cold archive (never deleting Hiqlite or Rauthy key files automatically).

### 8.2 Idempotent State Convergence Inside `claire migrate` (`retire_rauthy_auth_state`)

Before new containers accept traffic (`PRINCIPLES.md` E3), `claire migrate` executes these idempotent steps inside an atomic transaction against `data/auth/auth.db` and `data/auth/idp_providers.json`:

1. **Remove `"rauthy"` IdP configuration**:
   - Load `data/auth/idp_providers.json` atomically; if an entry with `id == "rauthy"` (or `issuer` matching legacy Rauthy config) is present, remove it and rewrite `idp_providers.json` atomically.
   - Delete `provider_id = 'rauthy'` rows from `account_identities`, `idp_client_secrets`, `idp_sessions`, and `idp_account_grants` in `auth.db`.
   - Mark any open rows in `rauthy_admin_gates` revoked (`revoked_at = COALESCE(revoked_at, now)`, `role_revoked_at = COALESCE(role_revoked_at, now)`).
2. **Preserve emails and external OIDC links**:
   - Keep `auth.db::account_emails` intact; set `rauthy_synced = 0` on migrated records if desired, or keep email values untouched so `/account/profile` and `/admin/accounts` retain all stored addresses.
   - Keep all non-Rauthy external OIDC links (Keycloak, Authentik, etc.) in `idp_providers.json` and `account_identities`.
3. **Active-Account Credential Audit & Anti-Lockout Guarantee**:
   Examine every `status = 'active'` account in `claire.db` across the four possible states:
   - **Case A (Pre-cutover account with local password)**: Already has a row in `auth.db::account_passwords`. Because `auth_oidc_only` and `managing_idp_entry` Rauthy locks are retired, local password login succeeds immediately.
   - **Case B (External standard OIDC user)**: Has a remaining non-Rauthy `account_identities` row (Keycloak/Authentik). External OIDC login continues uninterrupted.
   - **Case C (Account created during Rauthy era with neither local password nor another OIDC link)**: Has zero `account_passwords` rows and zero remaining `account_identities` rows. `retire_rauthy_auth_state` automatically generates a 24-character policy-compliant random password, writes its `scrypt` hash to `account_passwords`, records an `admin_audit` entry (`migration.rauthy_retire.recovery_password`), and prints the username and one-time recovery password prominently during `./cb-manuscript update`.
   - **Case D (Admin changed password inside Rauthy and forgot pre-cutover password)**: Provide host CLI recovery `./cb-manuscript app reset-password --username <username> [--generate | --password-stdin]` (invoking `claire reset-password`, which enforces `validate_new_password`, updates `account_passwords`, revokes active `auth_sessions` and `oauth_tokens` for that account unless `--keep-sessions`, and logs `admin_audit`).

### 8.3 Fresh Installation & Backup/Restore Compatibility

- **Fresh `./cb-manuscript install`**: Drops the forced Rauthy bootstrap flow. Starts the 7-service stack (`api`, `fedify`, `edge`, `bot`, `refresh`, `recover`, `expand`) cleanly and lets the owner finish initial administrator setup through web `/setup` (local password and optional external OIDC IdP).
  - **Owner decision 2026-12-07 (one-time setup link)**: `/setup` opens only for a session of the administrator account, and a new server has no credential that gives that session (the check of the first production deployment on 2026-12-07 found `/setup` at 404 with no way in). `install` thus prints a one-time setup link, and `./cb-manuscript app setup-link` makes a new one. Principle: a person cannot guess the link (256 random bits, only the digest is stored, one use, one hour). The retirement of the magic links in `RC0` was for their function in daily operation; this link has a function only before the first setup. Implemented state: [ACCOUNTS.md](../implementation/ACCOUNTS.md) §5.1.
- **Backup & Restore**:
  - New backups exclude Rauthy snapshots.
  - Restoring an older backup archive that still contains a `rauthy` component ignores that component with a clear notice and runs `claire migrate`, which executes `retire_rauthy_auth_state` cleanly so restored pre-retirement backups converge automatically to the Rauthy-free architecture.

### 8.4 MCP Client Re-Discovery & Operator Post-Update Checklist

- Existing MCP clients still presenting Rauthy-signed JWTs receive `401 Unauthorized` with `WWW-Authenticate: Bearer resource_metadata="https://claire.example/.well-known/oauth-protected-resource"`. Compliant MCP clients automatically fetch `/.well-known/oauth-protected-resource` → `/.well-known/oauth-authorization-server` (`issuer: "https://claire.example"`) and prompt re-authorization cleanly.
- After `./cb-manuscript update` succeeds, the operator can remove the obsolete `auth.<domain>` proxy vhost and DNS record at leisure, optionally clean retired `CB_RAUTHY*` / `CLAIRE_OAUTH_*` / `CLAIRE_AUTH_OIDC_ONLY` lines from `.env`, and archive or delete `data/rauthy/` and `data/auth/rauthy/` once login and MCP verification pass.

---

## 9. Phased Implementation Plan (`BO-P1` to `BO-P6`)

| Phase | Scope | Primary Deliverables | Verification Gate |
| :--- | :--- | :--- | :--- |
| **`BO-P1`** | **Schema v64 & Recovery Migration** | Bump `claire.db` `SCHEMA_VERSION` to `64` (`resource`, `client_name`, `sha256:` token/code digests); restore OAuth DB helpers in `src/claire/store/db.py` & `accounts.py`; add `retire_rauthy_auth_state` in `auth_db.py` + `cmd_migrate`; add `claire reset-password` CLI. | `pytest` unit tests for v63→v64 migration, idempotency, `retire_rauthy_auth_state` (Cases A–D), and `reset-password`. |
| **`BO-P2`** | **Built-in OAuth 2.1 AS & CIMD** | Implement `src/claire/api/oauth_cimd.py` (SSRF-safe CIMD fetcher + bounded cache) and `src/claire/api/oauth.py` (RFC 9728, RFC 8414, DCR, authorize + consent, `/oauth/token` with RFC 8707 + PKCE + rotation, `/oauth/revoke`, RFC 8628 `/oauth/device_authorization` + `/device`, `/api/me/oauth/grants`); wire into `server.py` and `security.py`. | Unit & integration tests for CIMD SSRF blocks, metadata mismatch, RFC 8707 `invalid_target`, refresh replay family revocation, Device Flow, and `XD3` IdP-disable token cutoff. |
| **`BO-P3`** | **Pure OIDC Cleanup (`BO5`)** | Remove Google (`hosted_domain`/`hd`) and GitHub (`GitHubAdapter`, `type="github"`) from `auth_db.py`, `oidc.py`, `idp.py`, `idp_status.py`, `console_admin.js`, and locales `en.json`/`ko.json`. | Existing `test_oidc*.py`, `test_idp*.py`, `test_i18n.py` passing + legacy `idp_providers.json` tolerance tests. |
| **`BO-P4`** | **Remove Rauthy Runtime** | Delete `rauthy_ops.py`, `rauthy_gate.py`, `resource_server.py`, `resource_server_routes.py`, `authorized_mcp_clients.py` & obsolete tests; remove `auth_oidc_only` sealing, Rauthy locks/syncs in `accounts_routes/`, Rauthy CLI subcommands, and `config.py` RS fields; update `/account/mcp` grant UI & `console_ui.py` panels. | `pytest tests/test_console_ui_contract.py tests/test_frontend_api_contract.py tests/test_biome_lint.py` + local auth / `/setup` / invite tests. |
| **`BO-P5`** | **Remove Rauthy Infra & Convergence** | Remove `rauthy` from `docker-compose*.yml`, `ops/edge/*`, `ops/rauthy/`, `.env*.example`, `log_paths.py`, `support_bundle*.py`, `ops/cb_manuscript.py`; implement orphan `rauthy` stop/resume & non-mutating `.env` convergence in `update` and `restore`. | `pytest tests/test_cb_manuscript.py tests/test_edge*.py tests/test_support_bundle*.py` + stdlib-only check on `ops/cb_manuscript.py`. |
| **`BO-P6`** | **E2E Verification & Docs Sync** | Run full `pytest` suite, Playwright E2E tests (including multi-OIDC → CIMD/DCR MCP E2E and Rauthy rollback migration test), Biome lint, and update `docs/implementation/*.md`, `docs/implementation/openapi.yaml`, and `README.md`. | Full `pytest` + Playwright E2E + `pytest tests/test_docs_consistency.py` green. |
