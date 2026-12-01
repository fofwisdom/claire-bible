# Initial Deployment and Rauthy Convergence Design

- **Status**: Superseded (`IC1`–`IC4`, `IC6`–`IC8`) by [`BUILTIN_MCP_OAUTH21_AND_RAUTHY_RETIREMENT_DESIGN.md`](BUILTIN_MCP_OAUTH21_AND_RAUTHY_RETIREMENT_DESIGN.md) (`BO1`–`BO9`, 2026-12-01). Historical locked owner decisions and implementation target (2026-11-30) that superseded optional `profiles: ["auth"]` / `CB_RAUTHY=0|1` sidecar gating and dedicated `id.<site>` external port forwarding in [`RAUTHY_AUTH_CUTOVER_DESIGN.md`](RAUTHY_AUTH_CUTOVER_DESIGN.md).
- **Superseded By**: [`BUILTIN_MCP_OAUTH21_AND_RAUTHY_RETIREMENT_DESIGN.md`](BUILTIN_MCP_OAUTH21_AND_RAUTHY_RETIREMENT_DESIGN.md) (`BO1`–`BO9`, 2026-12-01) retires Rauthy and `auth.<domain>`, retains `IC5` `account_emails` (`auth.db` v9) and web email management without Rauthy synchronization, and defines zero-lockout recovery back to built-in OAuth 2.1 + local/OIDC auth.
- **Related**: [`PRINCIPLES.md`](../PRINCIPLES.md), [`RAUTHY_AUTH_CUTOVER_DESIGN.md`](RAUTHY_AUTH_CUTOVER_DESIGN.md), [`EXTERNAL_IDP_LOGIN_COMPLETION_DESIGN.md`](EXTERNAL_IDP_LOGIN_COMPLETION_DESIGN.md), [`ACCOUNTS.md`](../implementation/ACCOUNTS.md), [`COMMANDS.md`](../implementation/COMMANDS.md), [`OPERATIONS.md`](../implementation/OPERATIONS.md), [`EXTERNAL_ACCESS.md`](../implementation/EXTERNAL_ACCESS.md), [`ENVIRONMENT_VARIABLES.md`](../implementation/ENVIRONMENT_VARIABLES.md), [`SCHEMA_VERSIONING.md`](../implementation/SCHEMA_VERSIONING.md)

---

## 1. Problem Statement and Goal

Prior Rauthy cutover (`RC0`–`RC5`) established Rauthy (`ghcr.io/sebadob/rauthy:0.37.2`, embedded Hiqlite) as Claire Bible's OAuth 2.1 Authorization Server and OIDC Identity Provider, but left initial server deployment and existing-server upgrades with operational friction:

1. **Optional Compose profile (`CB_RAUTHY=0|1`)**: Running Rauthy behind `profiles: ["auth"]` meant fresh installations started with local passwords and required a separate manual `auth-bootstrap` pass after deployment.
2. **External multi-port proxy burden**: Routing Rauthy on a separate host port (`id.<site>` -> Rauthy directly) forced external proxies to manage a second backend upstream and duplicate IP allowlist rules.
3. **Bootstrap chicken-and-egg and credential leakage**: Fresh `install` still left the first admin to visit web `/setup`, while `ops/rauthy/config.toml` and `admin_bootstrap.json` retained plaintext bootstrap passwords (`password_plain`, `admin_password`) until manually cleaned.
4. **No email persistence or synthetic email risk**: Claire had no isolated storage table for user emails, risking synthetic `<username>@<fqdn>` placeholders (`PRINCIPLES.md` C1 violation) or unlinked Rauthy users during cutover.
5. **Existing-server disruption risk**: Upgrading a live local-auth server could break logins if `CLAIRE_AUTH_OIDC_ONLY=1` were enabled before every active account had a valid email and linked Rauthy identity, or if proxy routing for Rauthy were not yet ready.

This design converges both **fresh server initial deployments** and **existing production upgrades** onto a single, fail-closed Rauthy OIDC-only baseline (`CLAIRE_AUTH_OIDC_ONLY=1`) with zero manual web `/setup`, zero synthetic emails, and single-port `edge` ingress.

---

## 2. Locked Owner Decisions (2026-11-30)

| ID | Decision Area | Locked Choice |
| :--- | :--- | :--- |
| **`IC1`** | **Always-on Rauthy** | Remove `profiles: ["auth"]` from `docker-compose.yml` and retire the `CB_RAUTHY` on/off switch (legacy `.env` lines are tolerated without failing). Rauthy starts unconditionally alongside `api`, `fedify`, `edge`, `bot`, and background workers in both production and development. |
| **`IC2`** | **Single-port `edge` routing & `auth` subdomain default** | Rauthy defaults to the `auth` subdomain (`CB_RAUTHY_SUBDOMAIN=auth`) resolved against `CLAIRE_SITE_DOMAIN` if set, else `CLAIRE_FQDN` host (or explicit `CB_RAUTHY_PUB_URL`; full FQDN if `CB_RAUTHY_SUBDOMAIN` contains `.`). In production, `edge` (`CB_API_BIND:CB_API_PORT`) routes `Host == CLAIRE_EDGE_AUTH_HOST` to `http://rauthy:8080`, stripping spoofable identity headers. External TLS proxies forward `<rauthy_host>:443` to the same single `edge` port (`ops/edge/rauthy_vhost.conf.example`). |
| **`IC3`** | **Mirrored Cloudflare IP filter in `edge`** | When `CLAIRE_CLOUDFLARE_IPS_ONLY=1`, `cb-manuscript` passes `CLAIRE_EDGE_CF_ONLY=1` to `edge`. `ops/edge/claire/cloudflare_ips.conf` mirrors the exact Cloudflare IPv4/IPv6 CIDRs from `src/claire/api/security.py` plus RFC 1918/loopback/Docker private ranges and returns `403` for non-Cloudflare public peers on the Rauthy server block as well. |
| **`IC4`** | **CLI-complete fresh admin setup (`install`)** | Fresh `./cb-manuscript install` completes initial admin setup without web `/setup`: prompts (or accepts `--admin-username`, `--admin-email`, `--admin-display-name`), generates a 24-char policy-compliant password, invokes container-internal `claire internal-auth-bootstrap --rauthy-url http://rauthy:8080 --scrub-secrets --json`, completes `ADMIN_ACCOUNT_ID = 1`, prints the 24-char password **once**, scrubs `password_plain` and `admin_password`, writes `CLAIRE_OAUTH_ISSUER` and `CLAIRE_AUTH_OIDC_ONLY=1` to `.env`, and recreates `api`. |
| **`IC5`** | **Isolated email storage (`auth.db` v9)** | Store user emails in `data/auth/auth.db` schema v9 table `account_emails` (`account_id PK`, `email`, `source`, `rauthy_synced`, `updated_at`), physically isolated from `claire.db` (`PRINCIPLES.md` A4, B4). Validate with `normalize_and_validate_email` (ASCII-only, `<= 254` chars, single `@`, domain dot, rejects RFC 2606 reserved domains unless `allow_reserved_invalid=True`). |
| **`IC6`** | **Explicit email on fresh setup; handle batch-fill on legacy cutover** | Fresh CLI setup (`bootstrap_fresh_admin`) requires a real admin email address (`--admin-email` / interactive prompt). During non-breaking existing-server `update`, `BOOTSTRAP_PENDING_EMAIL = "bootstrap-pending@claire.invalid"` is used solely as a temporary Rauthy initial bootstrap placeholder and is forbidden in `account_emails` and production cutover. For legacy existing-server `auth-cutover`, because email verification is off and manual JSON authoring or user self-entry may not be practical, accounts without stored emails default to their ActivityPub handle format `<username>@<public_host>` (falling back to `<username>@claire.local` on IP-only dev hosts) unless overridden or opted out via `--no-auto-handle-emails`. |
| **`IC7`** | **Zero-downtime existing-server upgrade (`update` -> `auth-cutover`)** | `./cb-manuscript update` preserves `CLAIRE_AUTH_OIDC_ONLY` (`PRINCIPLES.md` E2), reconciles non-secret Rauthy `config.toml` settings idempotently without touching `secrets.toml` or re-adding scrubbed passwords, and inspects `claire internal-auth-status --json`. Existing local auth stays live until the operator exposes `<rauthy_host>:443` and runs `./cb-manuscript auth-cutover`, which batch-populates missing active-account emails from `<username>@<public_host>` (with optional `--admin-email` / `--emails-json` overrides), provisions Rauthy users/identities, and fails closed if any active account still lacks an email or identity (for example under `--no-auto-handle-emails`) before flipping `CLAIRE_AUTH_OIDC_ONLY=1`. Admins and users can edit emails afterward via `/admin/accounts` or `/account/profile`. |
| **`IC8`** | **Web UI email management with pre-write Rauthy sync** | Expose `POST /api/me/email` (`/account/profile`), `POST /api/admin/accounts/email` (`/admin/accounts`), and `/auth/oidc/signup` email capture. If the account is linked to Rauthy, update Rauthy (`GET` then `PUT /auth/v1/users/{sub}` with `email_verified=true`) **before** writing `auth.db::account_emails`, failing closed on HTTP 400/409 (`email_already_in_use`) or Rauthy unavailability without mutating `auth.db`. |

---

## 3. Data and Runtime Architecture

### 3.1 Cross-Store Entity Relationship Diagram (Data Graph 1)

`claire.db`, `data/auth/auth.db`, and `data/rauthy/hiqlite.db` remain physically separated (`PRINCIPLES.md` A4, B4) with logical keys (`account_id`, `(iss, sub)`, `provider_id`, `client_id`) linking them across boundaries.

```mermaid
erDiagram
    ACCOUNTS {
        int id PK
        int public_id UK
        string username UK
        string role
        string status
        string display_name
        int profile_public
        string preferred_languages
        string entity_language
        int personal_source_public
        string summary
        float created_at
        float activated_at
        float delete_after
        float updated_at
    }
    AUTHORIZED_MCP_CLIENTS {
        int account_id PK
        string client_id PK
        string display_name
        string approved_max_scope
        string status
        float first_seen_at
        float last_seen_at
        float revoked_at
    }
    ACCOUNT_EMAILS {
        int account_id PK
        string email
        string source
        int rauthy_synced
        float updated_at
    }
    ACCOUNT_IDENTITIES {
        string iss PK
        string sub PK
        int account_id
        string provider_id
        float linked_at
        float last_login_at
        int created_account
    }
    IDP_CLIENT_SECRETS {
        string provider_id PK
        blob ciphertext
        blob nonce
        int key_version
        float updated_at
    }
    IDP_SESSIONS {
        string session_nonce PK
        int account_id
        string provider_id
        string iss
        string sub
        string sid
        string id_token
        float created_at
        float expires_at
    }
    IDP_ACCOUNT_GRANTS {
        int account_id PK
        string provider_id
        string iss
        string sub
        blob ciphertext
        blob nonce
        int key_version
        float updated_at
        float last_check_at
        string last_check_result
        float suspended_by_idp_at
    }
    ADMIN_AUDIT {
        int id PK
        float at
        int actor_account_id
        string action
        int target_account_id
        string detail_json
    }
    RAUTHY_USERS {
        string id PK
        string email UK
        string given_name
        string family_name
        string roles
        string groups
        int enabled
        int email_verified
    }
    RAUTHY_CLIENTS {
        string id PK
        string name
        int confidential
        string redirect_uris
        string post_logout_redirect_uris
        string backchannel_logout_uri
        string scopes
    }

    ACCOUNTS ||--o{ AUTHORIZED_MCP_CLIENTS : "approves or revokes"
    ACCOUNTS ||--o| ACCOUNT_EMAILS : "account_id in auth.db"
    ACCOUNTS ||--o{ ACCOUNT_IDENTITIES : "account_id in auth.db"
    ACCOUNTS ||--o{ IDP_SESSIONS : "account_id in auth.db"
    ACCOUNTS ||--o| IDP_ACCOUNT_GRANTS : "account_id in auth.db"
    ACCOUNTS ||--o{ ADMIN_AUDIT : "actor or target"
    ACCOUNT_IDENTITIES }o--|| RAUTHY_USERS : "links iss + sub to id"
    IDP_SESSIONS }o--|| RAUTHY_USERS : "binds sid + sub"
    IDP_ACCOUNT_GRANTS }o--|| RAUTHY_USERS : "refreshes token for sub"
    IDP_CLIENT_SECRETS ||--|| RAUTHY_CLIENTS : "encrypts secret for client"
```

### 3.2 Runtime Config, Secret, and Data Boundaries (Data Graph 2)

```mermaid
flowchart LR
    EnvFile[".env / .env.dev (mode 0600)"] --> CB["ops/cb_manuscript.py (stdlib host CLI)"]
    CB -->|"Env vars only: APP_HOST, AUTH_HOST, CF_ONLY"| Edge["edge (nginx on CB_API_BIND:CB_API_PORT)"]
    CB -->|"env_file + mounts"| API["Claire api (serve-api / internal-auth-*)"]
    CB -->|"Generates & reconciles config.toml, secrets.toml"| RauthyCfg["data/auth/rauthy/ (mode 0700/0600)"]
    RauthyCfg -->|"Read-only mount /app/config:ro"| Rauthy["rauthy (v0.37.2, port 8080 internal)"]
    Rauthy <-->|"Read/Write Hiqlite"| RauthyData["data/rauthy/hiqlite.db"]
    CB -->|"Prepares service key & socket dir"| Fedify["fedify (Deno sidecar, port 8790 internal)"]
    Fedify <-->|"Read/Write sidecar state"| FedifyData["data/fedify/fedify.db"]
    Fedify -->|"Unix socket federation.sock + fedify_service.key:ro"| API
    Edge -->|"Host == CLAIRE_FQDN AP paths -> fedify:8790"| Fedify
    Edge -->|"Host == CLAIRE_EDGE_AUTH_HOST -> http://rauthy:8080"| Rauthy
    Edge -->|"All other paths -> data/run/edge.sock"| API
    API <-->|"Primary KB & accounts"| ClaireDB["data/claire.db"]
    API <-->|"Emails, IdP identities, secrets, grants, audit"| AuthDB["data/auth/auth.db + master.key"]
    API -->|"Admin API (API-Key from admin_bootstrap.json)"| Rauthy
```

Key boundary invariants:
- **`edge` receives no `.env` secrets**: Only `CLAIRE_EDGE_PORT`, `CLAIRE_EDGE_APP_HOST`, `CLAIRE_EDGE_AUTH_HOST`, `CLAIRE_EDGE_CF_ONLY`, `CLAIRE_EDGE_API_SOCKET`, `CLAIRE_EDGE_FEDIFY`, `CLAIRE_EDGE_RESOLVER`, and `data/run/` are exposed to `edge`.
- **`rauthy` receives no Claire `.env` secrets**: It mounts only `data/rauthy/` (`/app/data`) and `data/auth/rauthy/` (`/app/config:ro`), and opens no production host port.
- **`fedify` receives no Claire `.env` secrets, no `claire.db`, and no `auth.db`**: It mounts only `data/run/`, `data/fedify/`, and `data/auth/fedify_service.key:ro`.
- **No synthetic fallback on Rauthy URL resolution**: `_resolve_rauthy_pub_url` computes `<CB_RAUTHY_SUBDOMAIN>.<CLAIRE_SITE_DOMAIN>` (or `.<CLAIRE_FQDN_host>` when `CLAIRE_SITE_DOMAIN` is unset, or `<CB_RAUTHY_SUBDOMAIN>` verbatim when it contains `.`, or explicit `CB_RAUTHY_PUB_URL`). `preflight` rejects `CLAIRE_FQDN=claire.example.com` in production and rejects any collision between the Rauthy host and `CLAIRE_FQDN` or role hosts (`usercontent`, `media`, `prototype`).

---

## 4. Workflows

### 4.1 Fresh Server Initial Deployment (Workflow Graph 1)

`./cb-manuscript install` executes setup completely via CLI and container-internal networking (`http://rauthy:8080`), eliminating browser `/setup` exposure and external hairpin DNS dependencies during first boot.

```mermaid
flowchart TD
    Start["Operator runs ./cb-manuscript init"] --> InitEnv["Interactive prompts or --fqdn / --site-domain / --rauthy-subdomain / --api-bind / --cloudflare-ips-only"]
    InitEnv --> WriteEnv["Write .env (mode 0600), create data/ certs/ ~/.local/bin"]
    WriteEnv --> Preflight["./cb-manuscript preflight (reject placeholder FQDN, validate CIDRs & non-colliding hosts)"]
    Preflight --> InstallStart["./cb-manuscript install (--admin-username, --admin-email, --admin-display-name or TTY prompt)"]
    InstallStart --> PrepMounts["_prepare_rauthy_mounts (config.toml with real admin_email, secrets.toml, admin_bootstrap.json)"]
    PrepMounts --> BuildMigrate["docker compose build + claire migrate (claire.db & auth.db v9) + start services"]
    BuildMigrate --> StatusCheck["claire internal-auth-status --json"]
    StatusCheck -->|"setup_required == true"| Bootstrap["docker compose run --rm --no-deps api claire internal-auth-bootstrap --rauthy-url http://rauthy:8080 --scrub-secrets --json"]
    Bootstrap --> ProvRauthy["Provision scopes, claire-admins group, confidential claire client, admin user (24-char auto password)"]
    ProvRauthy --> CompleteSetup["complete_setup on ADMIN_ACCOUNT_ID=1 + store account_emails (cli_setup) + link (iss, sub) + save idp_providers.json"]
    CompleteSetup --> Scrub["scrub_rauthy_plaintext_passwords (remove password_plain from config.toml & admin_password from admin_bootstrap.json)"]
    Scrub --> UpdateEnv["Write CLAIRE_OAUTH_ISSUER & CLAIRE_AUTH_OIDC_ONLY=1 to .env + recreate api"]
    UpdateEnv --> PrintOnce["Print Web URL, Auth URL, Username, Email, 24-char password once + Proxy checklist"]
    PrintOnce --> Ready["Ready for Web OIDC login & MCP OAuth 2.1"]
```

### 4.2 Existing Server Zero-Downtime Convergence (Workflow Graph 2)

Existing servers may have active local-password accounts (`ADMIN_ACCOUNT_ID = 1` and optional invited members) without email addresses, and their external reverse proxy may not yet forward `<rauthy_host>:443` to `edge`.

```mermaid
flowchart TD
    UpdateCmd["Operator runs ./cb-manuscript update"] --> PreserveEnv["sync_environment_files (preserve CLAIRE_AUTH_OIDC_ONLY per E2)"]
    PreserveEnv --> PrepUpdate["_prepare_rauthy_mounts (use bootstrap-pending@claire.invalid if no admin email; reconcile non-secret config.toml; never re-add scrubbed password_plain)"]
    PrepUpdate --> BuildRollout["Build + guard active ingests + claire migrate (auth.db v9) + rolling restart"]
    BuildRollout --> CheckStatus["claire internal-auth-status --json"]
    CheckStatus -->|"cutover_pending == false"| ConvergedDone["Server already converged on OIDC-only"]
    CheckStatus -->|"cutover_pending == true"| LegacyLive["Existing local auth stays active; print auth-cutover guidance"]
    LegacyLive --> ProxyStep["Operator adds external TLS proxy for Rauthy host (port 443) -> CB_API_BIND:CB_API_PORT"]
    ProxyStep --> RunCutover["Operator runs ./cb-manuscript auth-cutover [--admin-email ... --emails-json map.json] [--dry-run]"]
    RunCutover --> InternalCutover["claire internal-auth-cutover --rauthy-url http://rauthy:8080 --scrub-secrets --json"]
    InternalCutover --> ApplyEmails["Resolve explicit overrides, stored emails, or default ActivityPub <username>@<public_host> batch-fill; replace bootstrap-pending@claire.invalid; link Rauthy users with 24-char passwords"]
    ApplyEmails --> PendingGate{"Any active account missing account_emails OR account_identities?"}
    PendingGate -->|"Yes (>0 pending)"| FailClosed["Output cutover_ready: false + pending_accounts; exit non-zero; keep CLAIRE_AUTH_OIDC_ONLY=0"]
    FailClosed --> ProxyStep
    PendingGate -->|"No (0 pending)"| CutoverScrub["Scrub plaintext passwords + record admin_audit('auth.cutover')"]
    CutoverScrub --> FlipOidc["Write CLAIRE_OAUTH_ISSUER & CLAIRE_AUTH_OIDC_ONLY=1 to .env + recreate api"]
    FlipOidc --> PrintCreds["Print issued credentials once -> Zero-downtime convergence complete"]
```

### 4.3 Web UI Email Update with Atomic Pre-Write Rauthy Sync (Workflow Graph 3)

Both `/account/profile` (`POST /api/me/email`) and `/admin/accounts` (`POST /api/admin/accounts/email`) require recent authentication (`require_recent_auth`) and `same_origin`. When the target account has a linked `rauthy` identity in `account_identities`, Rauthy is updated **before** committing `account_emails` so `auth.db` never diverges on uniqueness conflicts (`409 email_already_in_use`) or Rauthy outage (`502 rauthy_unavailable`).

```mermaid
sequenceDiagram
    participant Browser as "Browser (/account/profile or /admin/accounts)"
    participant API as "Claire api (me.py / admin.py)"
    participant AuthDB as "data/auth/auth.db (v9)"
    participant Rauthy as "Rauthy sidecar (http://rauthy:8080)"

    Browser->>API: "POST /api/me/email or /api/admin/accounts/email (email)"
    API->>API: "Check same_origin + require_recent_auth (15m step-up)"
    API->>API: "normalize_and_validate_email(email)"
    API->>AuthDB: "Query account_identities for provider_id='rauthy'"
    alt "Rauthy identity linked (sub exists)"
        API->>Rauthy: "GET /auth/v1/users/{sub} (API-Key from admin_bootstrap.json)"
        Rauthy-->>API: "200 current user fields (roles, groups, names, language, enabled)"
        API->>Rauthy: "PUT /auth/v1/users/{sub} (email=new_email, email_verified=true, preserved fields)"
        alt "Rauthy returns 400/409 or unreachable"
            Rauthy-->>API: "400/409 conflict or connection error"
            API-->>Browser: "409 email_already_in_use or 502 rauthy_unavailable (no auth.db write)"
        else "Rauthy returns 200 OK"
            Rauthy-->>API: "200 OK"
            API->>AuthDB: "set_account_email(..., rauthy_synced=True) + admin_audit"
            API-->>Browser: "200 ok=true, email, rauthy_synced=true"
        end
    else "No Rauthy identity linked"
        API->>AuthDB: "set_account_email(..., rauthy_synced=False) + admin_audit"
        API-->>Browser: "200 ok=true, email, rauthy_synced=false"
    end
```

---

## 5. Component Specifications

### 5.1 `data/auth/auth.db` Schema v9 (`account_emails`)
- Table `account_emails`: `account_id INTEGER PRIMARY KEY`, `email TEXT NOT NULL`, `source TEXT NOT NULL DEFAULT 'self_update'`, `rauthy_synced INTEGER NOT NULL DEFAULT 0`, `updated_at REAL NOT NULL`.
- Idempotent migration `_migrate_v9_account_emails` runs in `init_auth_db`; account purge helpers (`delete_account_sign_in_rows`, `clean_purged_account_sign_in_rows`) remove `account_emails` rows alongside sign-in credentials.
- `normalize_and_validate_email(raw, *, allow_reserved_invalid=False)` strips whitespace, lowercases, enforces ASCII-only, length `<= 254`, single `@`, valid local/domain syntax with at least one dot in the domain, and rejects RFC 2606 reserved domains (`.invalid`, `.example`, `example.com`, `example.org`, `example.net`, `localhost`, `.localhost`) unless `allow_reserved_invalid=True`.

### 5.2 Rauthy Provisioning & Plaintext Password Scrubbing (`src/claire/accounts/rauthy_ops.py`)
- `scrub_rauthy_plaintext_passwords(data_dir)` removes `password_plain = ...` from `data/auth/rauthy/config.toml` and `admin_password` from `data/auth/rauthy/admin_bootstrap.json` while retaining `api_key_name`, `api_key_secret`, `pub_url`, and `admin_email` at mode `0600`.
- `_prepare_rauthy_mounts` in `ops/cb_manuscript.py` creates initial config/secrets/bootstrap metadata once, reconciles non-secret fields (`pub_url`, `scheme`, `rp_id`, `rp_origin`, `allowed_resources`, `allowed_scopes`, `proxy_mode`) on subsequent runs, preserves `secrets.toml`, and never re-adds `password_plain` once scrubbed.
- `ops/cb_manuscript.py` stays 100% Python stdlib-only and delegates DB/HTTP Rauthy operations to container-internal `claire internal-auth-bootstrap`, `claire internal-auth-cutover`, and `claire internal-auth-status`.

### 5.3 Web UI & OIDC Signup Surfaces
- `/account/profile` (`console_account.js`, `me.py`): displays current email and sync status badge (`rauthy_synced`), plus a step-up-protected email update form calling `POST /api/me/email`.
- `/admin/accounts` (`console_admin.js`, `admin.py`): displays per-account `email` and `has_idp_identity`, renders a cutover-pending banner when `cutover_status.cutover_pending` is true, and provides step-up-protected per-account email editing calling `POST /api/admin/accounts/email`.
- `/auth/oidc/signup` (`idp.py`, `idp_signup.html`): stores validated `email` from the IdP token (`source="oidc_signup"`, `rauthy_synced=(entry_id == "rauthy")`), or renders a required `email` input field if the IdP omitted a valid email.

### 5.4 Edge Single-Port Routing & Cloudflare IP Mirroring
- `ops/edge/templates/edge.conf.template` adds a server/host route matching `${CLAIRE_EDGE_AUTH_HOST}` to `ops/edge/claire/rauthy_location.conf` (`proxy_pass http://rauthy:8080`, stripping `X-Session`, `X-User-Id`, `X-Account-Id`, `X-Remote-User`, `X-Forwarded-User`, preserving `Host $http_host`, setting `X-Forwarded-For` and `X-Forwarded-Proto`).
- `ops/edge/claire/cloudflare_ips.conf` uses `geo $remote_addr $claire_cf_ip` with the exact Cloudflare CIDR set from `src/claire/api/security.py` plus private/loopback/Docker ranges; when `CLAIRE_EDGE_CF_ONLY=1`, non-matching peers receive `403` on the Rauthy server block as well.
