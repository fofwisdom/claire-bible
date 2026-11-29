# Delegation of Sign-In, Token Issuance, and Service Accounts to an External Authentication Service

- **Status**: Idea with locked owner decisions (2026-11-30). Do not implement the D1/D2 cutover from this document (`AGENTS.md`, documentation folders); see the proposed cutover design in [`RAUTHY_AUTH_CUTOVER_DESIGN.md`](../design/RAUTHY_AUTH_CUTOVER_DESIGN.md) (`RD1`–`RD8`), except for immediate retirement work approved by the owner.
- **Purpose given by the owner (2026-11-29)**: An external service performs three functions for Claire:
  - **D1**: It issues tokens for MCP and API clients (Claire stops acting as an OAuth authorization server).
  - **D2**: It performs all human sign-in (passwords, passkeys, MFA, password reset, and user sessions; local password sign-in in Claire ends).
  - **D3**: It provides agent and service accounts (machine-to-machine identities and delegation).
  - Scope note: The external service is not one IdP entry among others (that review stays in [`ZITADEL_IDP_IDEAS.md`](ZITADEL_IDP_IDEAS.md)).
- **Reason given by the owner**: Other communities maintain these security standards over a long period. Claire must not risk security problems in its own code for standard authentication protocols. The goal is security and standards conformance, not a smaller diff.
- **Evidence**: Official documentation, release notes, and repository issues reviewed on 2026-11-29 and 2026-11-30 (Section 11), plus verified local Docker benchmark measurements in `.dev/auth-bench/evidence.json` (Section 12). Claims outside Section 12 remain unmeasured until explicitly tested.

---

## 1. Locked Owner Decisions (2026-11-30)

1. **Target architecture**: Claire core becomes a vendor-neutral pure **OAuth 2.1 Resource Server** and **OIDC Client**.
   - As a Resource Server, Claire exposes RFC 9728 Protected Resource Metadata (`/.well-known/oauth-protected-resource`) and validates incoming bearer tokens via JWKS signature checks or token introspection (`iss`, `aud`, `sub`, and `scope` checks).
   - As an OIDC Client, Claire delegates human sign-in and step-up authentication to the external service and keeps ownership of local accounts, `USERNAME`, roles, status, knowledge bases, and access decisions.
2. **Deployment weight**: Keep the lightweight **SQLite sidecar** model, matching `sidecar/fedify` and `cb-manuscript`. **PostgreSQL is out of scope for now.**
3. **Immediate retirement and sealed non-standard UX**: Retire non-standard auth flows immediately where safe, and seal the remaining Claire AS and local credential surfaces for removal alongside the D1/D2 transition (Section 3).
4. **C-1 Telegram Bot Preservation Constraint (context only; revisit after measurement)**: Telegram bot interaction without opening the web app is a core Claire capability and must not be restricted to ingestion only (Section 4).
5. **R6 excluded**: Migration of existing `scrypt` password hashes (`src/claire/store/auth_db.py`) is **excluded** from candidate requirements. Users re-establish credentials on the external service.
6. **Evaluation baseline and criteria**: Remove the agent-invented criterion `K4`. Evaluate candidates against the real Claire baseline (`src/claire/api/oauth.py`, `src/claire/api/accounts_routes/idp.py`, `src/claire/store/auth_db.py`) on security and maintenance track record (`K1` + `K3`), MCP 2026-07-28 and OIDC compatibility (`K2`), lightweight SQLite self-hosting weight (`K5`), and license (`K6`) (Section 5).
7. **Gateway context and row-level isolation**: Do not pass trusted plaintext identity headers across gateway boundaries. Pass through signed `at+jwt` tokens and enforce row-level permission isolation inside Claire (Section 6).
8. **Active benchmark candidates**: Benchmark **Rauthy (v0.37.2)** and **Better Auth (v1.7.28 / v1.8 beta)** locally with the 7-point harness in `tests/auth_bench/` and `tests/test_auth_bench.py` (Sections 7 and 8).

---

## 2. Summary

1. **Pure Resource Server + OIDC Client keeps Claire vendor-neutral.** Claire validates standard JWT claims (`iss`, `aud`, `sub`, `scope`) and serves RFC 9728 metadata itself, rather than embedding vendor-specific authorization middleware into Claire core.
2. **SQLite sidecar constraint narrows the candidate list.** Earlier candidates that require PostgreSQL in production (`Logto`, `Zitadel`, `authentik`, `Ory`) or carry a heavy JVM footprint (`Keycloak`) are out of scope for this benchmark round. **Rauthy** (embedded Hiqlite/SQLite) and **Better Auth** (TypeScript sidecar with SQLite) fit the lightweight sidecar model on paper.
3. **Both active candidates show clear trade-offs in local measurement (Section 12; unmeasured claims remain marked in Section 7.2).**
   - **Rauthy (v0.37.2)** is a standalone Rust OAuth/OIDC authorization server with embedded Hiqlite. Local measurement recorded `40.15 MB` idle / `40.25 MB` load RSS, `2.104 ms` p95 token latency, working Hiqlite backup/restore, RFC 8707 `at+jwt`, immediate `XD3` refresh cutoff on both user disable (`401 Disabled`) and delete (`404 NotFound`), RFC 8693 `act` token exchange (`200`), `client_credentials` custom claims (`200`), and back-channel logout. Gaps observed: no separate OAuth scope consent screen (`consent_shown=false`, open issue `#1738`), `ui_locales=ko` stays `en-US` (uses `Accept-Language=ko` for `ko-KR`), and local CIMD requires explicit dev overrides (`danger_allow_private_addresses=true`, `danger_unencrypted=true`).
   - **Better Auth (v1.7.28 / v1.8 beta)** is a TypeScript authentication library running in a `denoland/deno:2.9.8` sidecar with `node:sqlite`. Local measurement recorded `60.52 MB` idle / `62.76 MB` load RSS, `2.493 ms` p95 token latency, working SQLite online backup/restore, RFC 8707 `at+jwt`, custom Korean `loginPage` and `consentPage` (`consent_shown=true`), and `client_credentials` (`200`). Gaps observed: **user disable (`admin.banUser` + `revokeUserSessions`) did not revoke existing `offline_access` refresh tokens (`200`)** (only `admin.removeUser` cut off refresh), `/oauth2/delete-consent` did not revoke existing refresh tokens without `/oauth2/revoke`, RFC 8693 token exchange returned `400 unsupported_grant_type`, back-channel logout was not received, local HTTP/loopback CIMD failed (`302 invalid_client`), and `@better-auth/agent-auth@0.6.2` remains `1.0-draft`.
4. **Local measurement evidence governs the next design step.** The harness in `tests/auth_bench/` and `tests/test_auth_bench.py` produced sanitized evidence in `.dev/auth-bench/evidence.json` (Section 12). Unmeasured items (production public-HTTPS CIMD, multi-user concurrency, DPoP multi-instance replay, and security advisory history) stay marked in Section 7.2 and Section 12.3.

---

## 3. Immediate Retirement and Sealed Non-Standard UX Inventory

The owner locked two cleanup groups to stop maintenance of non-standard Claire auth UX before and during the D1/D2 cutover.

### 3.1 Retire Immediately

| Surface | Code / File Location | Action |
| :--- | :--- | :--- |
| Telegram OAuth approval push and polling | `POST /oauth/authorize/telegram-push` and `GET /oauth/authorize/poll` in `src/claire/api/oauth.py`, `src/claire/api/server.py`, and `src/claire/api/security.py` | Remove endpoints, polling logic, and bot approval push flow. |
| Consent screen `readonly`/`write` choice toggle and inline step-up | `write_choice`, `grant_write`, and `step_up_password` in `src/claire/api/oauth.py`, and `e2e/oauth_consent_write_choice.spec.js` | Remove the non-standard consent toggle and inline password step-up; standard OAuth scopes govern access. |
| CLI and Telegram one-time login magic links | `cmd_auth` in `src/claire/cli.py`, `/?t=` login URLs in `src/claire/telegram/bot.py`, and `_magic_link_destination` in `src/claire/api/security.py` | Retire one-time `/?t=` browser login links issued by CLI and Telegram. |

> **Important distinction (must remain untouched)**: The `?t=` tokens used for `usercontent` `iframe` rendering in `src/claire/api/accounts_routes/feeds.py` and `src/claire/api/accounts_routes/federation.py` are item-bound remote content render tokens, **not** login magic links. They stay in place.

### 3.2 Seal Alongside D1/D2 Transition

Freeze these surfaces against new features now, and remove or replace them when the external authentication service cutover happens:

| Surface | Code / Route Location | Disposition at D1/D2 Cutover |
| :--- | :--- | :--- |
| Claire OAuth AS endpoints | `/.well-known/oauth-authorization-server`, `/oauth/*`, `/device`, `/api/me/oauth/grants`, `/api/v1/me/oauth/grants` (`src/claire/api/oauth.py`, `src/claire/api/server.py`, `src/claire/api/security.py`) | Replace token issuance and grant management with external AS; Claire keeps only `/.well-known/oauth-protected-resource` (RFC 9728). |
| Legacy `claire_session` cookie fallback | `TODO(P3 G9)` in `src/claire/api/security.py` | Remove legacy cookie fallback along with local session migration. |
| Local credential and re-authentication surfaces | Password, passkey, TOTP, and re-auth in `src/claire/store/auth_db.py`, `src/claire/api/oauth.py`, `src/claire/api/security.py` | Seal now; replace human authentication with OIDC Client flows (`prompt=login`, `max_age`, `auth_time`). |
| First-run bootstrap and invite redemption | `/setup` bootstrap and `/invite/{code}` flow (`src/claire/api/server.py`, `src/claire/api/security.py`, `src/claire/api/accounts_routes/idp.py`) | **Post-measurement design item**: design how `/setup` admin bootstrap and `/invite/{code}` signup work once D2 removes local passwords. |

---

## 4. C-1 Telegram Bot Preservation Constraint (Context Only)

**Owner constraint (revisit after measurement)**: Telegram bot interaction without opening the web app is a core Claire capability and must **not** be restricted to ingestion only. Telegram acts as a channel extension for existing Claire accounts.

- **Current mechanism**: `src/claire/telegram/bot.py` binds a Telegram chat to an existing `account_id` and uses short-lived `X-Session` ephemeral bundle delegation for internal bundle API calls (`POST /support/bundle` and `POST /support/graph-bundle`, TTL 60 seconds in `auth_sessions`, revoked in `finally`, per `ER8` in [`LEGACY_ENV_AND_MANUAL_TOKEN_RETIREMENT_DESIGN.md`](../design/LEGACY_ENV_AND_MANUAL_TOKEN_RETIREMENT_DESIGN.md)).
- **Post-measurement design item**: How Telegram bot interaction (account linking, channel actions, and internal/delegated calls without web login) evolves under a pure OAuth 2.1 Resource Server + external AS is deferred to a post-measurement design proposal.

---

## 5. Requirements and Evaluation Criteria

### 5.1 Requirements Against the Real Baseline

Claire currently runs on three auth modules as the real baseline: `src/claire/api/oauth.py` (OAuth 2.1 AS + RFC 8693/8628), `src/claire/api/accounts_routes/idp.py` (OIDC Client + IdP linking + invite signup), and `src/claire/store/auth_db.py` (credential and session store).

| ID | Requirement | Baseline / Source | Status |
| :--- | :--- | :--- | :--- |
| R1 | MCP authorization (spec 2026-07-28): RFC 8414 or OIDC discovery (MUST); CIMD (SHOULD), pre-registration, or DCR (MAY, deprecated); RFC 8707 `resource` parameter and `aud` validation (MUST); RFC 9207 `iss` (SHOULD). | MCP specification, `src/claire/api/oauth.py` | Required |
| R2 | Scope granularity (`readonly` and `write`) and clear third-party client consent display on the external AS. (Non-standard Claire toggle `write_choice` is retired per Section 3.1.) | `src/claire/api/oauth.py` | Required |
| R3 | Standard flows needed after cleanup: OAuth 2.1 Authorization Code + PKCE S256, Device Grant (RFC 8628) where needed, and machine/delegation flows. (Telegram OAuth push and `/?t=` login links are retired.) | `src/claire/api/oauth.py`, `src/claire/api/security.py` | Required |
| R4 | OIDC Client sign-in and Korean UI: passwords, passkeys, TOTP/recovery codes, password reset, Korean user interface, step-up (`prompt=login`, `max_age`, `auth_time`, `sid`), back-channel and RP-initiated logout. | [`ACCOUNTS.md`](../implementation/ACCOUNTS.md), `src/claire/api/accounts_routes/idp.py` | Required |
| R5 | Immediate access termination (`XD3`): disabling or deleting a user at the external AS immediately invalidates refresh (`invalid_grant`) and cuts off Claire access; webhook/back-channel events support fast revocation. | [`ACCOUNTS.md`](../implementation/ACCOUNTS.md) | Required |
| R6 | Migration of existing `scrypt` password hashes (`auth_db.py`). | `src/claire/store/auth_db.py` | **Excluded** |
| R7 | Machine and agent delegation (`D3`): M2M `client_credentials` and/or RFC 8693 token exchange with `act` delegation tied to a Claire account. | Sidecar design, `src/claire/api/oauth.py` | Required |
| R8 | Self-hosted local testability (`docs/PRINCIPLES.md` A2, B4): zero calls to public servers during tests; license compatible with Claire MIT (`LICENSE.md`). | [`PRINCIPLES.md`](../PRINCIPLES.md), [`LICENSE.md`](../../LICENSE.md) | Required |

### 5.2 Evaluation Criteria (K4 Removed)

Agent-invented criterion `K4` is **removed**. Candidates are evaluated against the real Claire baseline (`src/claire/api/oauth.py`, `src/claire/api/accounts_routes/idp.py`, `src/claire/store/auth_db.py`) using four criteria:

| ID | Criterion | What It Measures |
| :--- | :--- | :--- |
| K1 + K3 | Security and maintenance track record | Project maturity, governance, release cadence, published security advisories, fix speed, and independent security audits. |
| K2 | MCP 2026-07-28 and OIDC compatibility | Stable (non-experimental) support for RFC 8414 / OIDC discovery, CIMD, RFC 8707 `resource`/`aud`, RFC 9207 `iss`, PKCE S256, `prompt=login`/`max_age`/`auth_time`/`sid`, logout, `XD3` refresh cutoff, and Korean UI. |
| K5 | Lightweight SQLite self-hosting weight | Single-host sidecar footprint matching `sidecar/fedify` + `cb-manuscript`: process count, SQLite/Hiqlite storage (no PostgreSQL), idle/load RSS memory, CPU usage, and clean backup/restore. |
| K6 | License compatibility | Permissive or weak-copyleft license suitable for running as a companion sidecar container next to MIT Claire (`LICENSE.md`). |

---

## 6. Link to Gateway Context Propagation and Row-Level Permission Isolation

Delegating authentication (`D1`/`D2`) changes who issues tokens and authenticates users, but **never** delegates Claire's authorization boundary or row-level data isolation.

### 6.1 Gateway Boundary Rules (No Plaintext Identity Headers)

- **No trusted plaintext identity headers**: Gateways and reverse proxies (`ops/edge/` or external TLS proxies) must **never** inject or pass trusted plaintext user headers (such as `X-User-Id`, `X-Account`, or `X-Remote-User`) that downstream services blindly accept.
- **Pass-through signed tokens and `act` delegation**: Forward the signed RFC 9068 `at+jwt` `Authorization: Bearer` token across boundaries so Claire verifies `iss`, `aud`, `sub`, signature (via cached JWKS), and `scope` itself. For multi-hop or agent-to-service delegation, use **RFC 8693** Token Exchange (`act` claim) where supported by the AS.
- **Strip internal headers and protect caches**:
  - Strip internal-only headers (`X-Session` and any internal proxy headers) at the public gateway boundary so external callers cannot spoof internal channels.
  - Emit `Cache-Control: no-store` and `Vary: Authorization, Cookie` on authenticated and private responses so reverse proxies and shared caches never serve one principal's response to another caller.

### 6.2 Row-Level Permission Isolation Inside Claire

Claire continues to enforce all knowledge-base and row-level permissions locally, fail-closed:

1. **Fail-closed `Principal` (`src/claire/api/principal.py`)**: Authentication middleware attaches one immutable `Principal` (`account_id`, `server_role`, `scope`, `channel`, `credential_id`, `authenticated_at`) to `request.state`. `request_principal(request)` raises `PrincipalMissing` if middleware did not run; it never falls back to `ANONYMOUS` or an admin user.
2. **Async MCP `ContextVar` isolation (`src/claire/api/mcp_tools.py`)**: The MCP ASGI wrapper (`_MCPAppWrapper`) binds `current_principal` from `scope["state"]` before calling the MCP handler and always runs `current_principal.reset(token)` in `finally`. Concurrent MCP tool calls cannot leak principal state across async tasks.
3. **Central KB capability policy (`src/claire/accounts/kb_access.py::decide`)**: Every personal and shared knowledge base check resolves through `src/claire/accounts/kb_access.py::decide`, enforcing `owner_account_id`, `is_public`, `archived`, and `Actor` scope (`owner`, `write`, `readonly`) uniformly across HTTP and MCP paths.

---

## 7. Candidates Under Active Benchmark (Rauthy vs Better Auth)

### 7.1 Prior Screening Summary (2026-11-29)

Candidates reviewed on 2026-11-29 that are **excluded from this SQLite sidecar benchmark round**:

| Product | Reason Excluded From Current Benchmark |
| :--- | :--- |
| **Keycloak** (26.8.2) | Heavy JVM server (~1250+ MB base memory), requires external server DB (PostgreSQL) in production, and marks CIMD (`--features=cimd`, refuses ChatGPT metadata) and RFC 8707 (`--features=resource-indicators`) experimental. |
| **Logto** (1.46.0) | Requires PostgreSQL 14+ and documents 8 GiB RAM / 2 vCPU recommended sizing. |
| **Zitadel** (4.20.6) | Requires PostgreSQL 14–18, lacks RFC 8707 support, and uses a non-flat roles claim (`ZITADEL_IDP_IDEAS.md`). |
| **authentik** (2026.8) | Requires PostgreSQL and limits Dynamic Client Registration to enterprise edition (third-party source). |
| **Ory** (Hydra + Kratos) | Requires PostgreSQL/MySQL/CockroachDB (SQLite not for production) and requires building separate login/consent UI apps. |
| **Casdoor** | Supports SQLite, but official MCP CIMD/RFC 8707 conformance and security track record are unverified and deferred unless Rauthy and Better Auth both fail criteria. |

### 7.2 Active Candidates: Documentation Comparison (See Section 12 for Local Measurements)

All capability and resource figures in the table below come from official product documentation, release notes, and public repository issues. **Verified local container results are recorded in Section 12 (`.dev/auth-bench/evidence.json`); any claim not verified in Section 12 remains unmeasured.**

| Dimension | **Rauthy (v0.37.2, 2026-10-19)** | **Better Auth (v1.7.28 / v1.8 beta docs)** |
| :--- | :--- | :--- |
| **Form and runtime** | Standalone Rust binary/container SSO, OIDC, OAuth 2.0, and PAM IdP. | TypeScript library embedded inside a Node.js, Bun, or Deno sidecar application (for Python Claire, requires a dedicated TS sidecar container). |
| **License (K6)** | Apache-2.0. | MIT (remains MIT after 2026-07 Vercel acquisition announcement, per DevTune). |
| **Security & maintenance (K1+K3)** | Claimed independent security audit by Radically Open Security; active release cadence (v0.35–v0.37 in 2026); Passkey-first, PKCE S256, Ed25519, DPoP (RFC 9449). | Young fast-moving TS ecosystem (50+ official plugins); MCP 2026-07-28 profile is in beta docs; `@better-auth/agent-auth` is `v1.0-draft` and marked "not yet stable". |
| **SQLite weight (K5)** | Embedded **Hiqlite** (SQLite + Raft HA) with no PostgreSQL required; docs claim **~35–57 MB** single-instance RAM (~65 MB HA). *(Unmeasured.)* | SQLite via Kysely/Drizzle/Prisma or adapter with no PostgreSQL required; memory and CPU depend on TS runtime (Deno/Node). *(Unmeasured.)* |
| **MCP AS & discovery (K2)** | `/.well-known/oauth-authorization-server` (RFC 8414), `ignore_unknown_auth_flows` (handles extra `grant_type` entries from clients like Claude.ai), `rfc_8252_enable` loopback callbacks. | `@better-auth/mcp` exposes OAuth 2.1 AS + RFC 8414; MCP 2026-07-28 stateless profile documented in beta. |
| **MCP Protected Resource (RFC 9728)** | **AS only** (no built-in RFC 9728 middleware). Aligns with Claire Decision 1: Claire core implements RFC 9728 and JWT/JWKS validation itself. | Built-in `/.well-known/oauth-protected-resource` and `requireMcpAuth` in `@better-auth/mcp`, though Claire core still implements its own vendor-neutral Resource Server layer. |
| **CIMD & DCR (K2)** | Ephemeral Clients (CIMD) + DCR. **v0.37.1 SSRF guard**: blocks private/loopback IPs, allows max 5 HTTPS redirects, 64 KB body cap. *(Local harness must test exact SSRF behavior against local mock CIMD.)* | `@better-auth/cimd` (draft-00) recommended; DCR disabled by default per MCP spec (explicit opt-in available). |
| **Resource binding (RFC 8707) & JWT** | Per-client `allowed_resources` allowlist (default deny), `default_aud`, RFC 9068 `at+jwt` header. *(Claimed in v0.36.0–v0.37.0 release notes.)* | `mcp({ resource })` binds target URI and rejects opaque tokens without `aud`; DPoP with `dpop.replayStore`. |
| **D3 Delegation & M2M** | **RFC 8693 Token Exchange** (v0.36.1) with impersonation and nested `act` chain (no refresh token issued on exchange; `may_act` not supported; actor-chain auto-propagation open in `#1900`; ID-JAG open in `#1896`). `client_credentials` supports custom JSON claims up to 1024 chars (v0.36.0). | **No built-in RFC 8693** (`resolveHeaders` proxy pattern instead). Optional `@better-auth/agent-auth` (`v1.0-draft`, unstable) offers independent agent principals (`agentSession.agent`), `autonomous` mode, JSON Schema capabilities, `createFromOpenAPI`, and `session` vs `webauthn`/CIBA approval strength. |
| **Consent & grant revocation UX** | Built-in Admin UI and user dashboard, **but** per-app user consent and connected-app revocation UI is an open issue (`#1738`). | Requires custom `loginPage` and `consentPage` views in the TS sidecar (`oauthProviderClient` passes signed request back without custom OAuth code); `deviceAuthorizationPage` also requires app UI. |
| **OIDC Client fit & Korean UI** | Built-in login UI, passkeys, WebAuthn, Device Grant (RFC 8628), OIDC `prompt=login`/`max_age`/`auth_time`/`sid`, back-channel logout. Korean locale support must be verified in harness. | Login and consent UI live in the TS sidecar templates (Korean UI is directly under sidecar control); step-up (`prompt=login`, `max_age`, `auth_time`, `sid`), back-channel logout, and `XD3` refresh behavior must be measured. |

---

## 8. 7-Point Local Measurement Harness Plan

To replace unmeasured claims with local evidence (`docs/PRINCIPLES.md` A2, B4), the benchmark harness lives under `tests/auth_bench/` and `tests/test_auth_bench.py` (gated by `CB_AUTH_BENCH_TEST=1` for live Docker runs, with fast non-Docker unit tests in `tests/test_auth_bench_unit.py`).

### 8.1 Harness Components (Zero Public Internet Calls)

- `tests/auth_bench/common.py`: Shared `AuthBenchConfig`, `CandidateMetrics`, `TokenCheckResult`, `AuthBenchDriver` protocol, `ResourceServerStub` (local RFC 9728 `/.well-known/oauth-protected-resource` + JWKS verification of `iss`, `aud`, `sub`, `scope`, `at+jwt` + `401 WWW-Authenticate` challenge), and `EvidenceRecorder` (recursive secret scrubbing; writes sanitized JSON to `.dev/auth-bench/evidence.json` or `CB_AUTH_BENCH_EVIDENCE_FILE`). Reuses Docker/browser helpers from `tests/idp_stack.py`.
- `tests/auth_bench/cimd_fixture.py`: Local HTTP/HTTPS mock CIMD metadata server serving realistic Claude.ai and ChatGPT CIMD JSON fixtures (including an unknown `grant_type` test case and valid PKCE/redirect URIs) with zero public internet calls.
- `tests/auth_bench/docker-compose.yml`: Defines `rauthy` and `better-auth` profiles on `127.0.0.1` loopback ports with SQLite/Hiqlite storage and **no PostgreSQL**, using random per-run secrets in `.dev/auth-bench/` (mode `0700`).
- `tests/auth_bench/rauthy/` and `tests/auth_bench/rauthy_driver.py`: Rauthy `v0.37.2` embedded Hiqlite configuration and `AuthBenchDriver` implementation.
- `tests/auth_bench/better_auth/` and `tests/auth_bench/better_auth_driver.py`: Minimal TypeScript + SQLite sidecar (`better-auth` + MCP/CIMD plugins + thin `loginPage`/`consentPage`) and `AuthBenchDriver` implementation.
- `tests/test_auth_bench_unit.py`: Non-Docker unit tests for `ResourceServerStub`, `cimd_fixture`, `EvidenceRecorder` secret scrubbing, and compose configuration.
- `tests/test_auth_bench.py`: Live 7-point Docker benchmark suite (`CB_AUTH_BENCH_TEST=1`).

### 8.2 The 7 Measured Points

1. **Runtime weight and SQLite/Hiqlite backup and restore**: Measure idle RSS (MB), load RSS (MB), CPU %, p95 latency (ms), and verify live backup/restore round-trip without PostgreSQL.
2. **MCP 2026-07-28 discovery, CIMD, and RFC 8707**: Verify RFC 8414 / OIDC discovery, Claude.ai (including unknown `grant_type` handling) and ChatGPT CIMD fixtures, RFC 8707 `resource`/`aud` binding, and `ResourceServerStub` `401` -> `200` enforcement. Record any Rauthy `v0.37.1` private-IP CIMD SSRF guard rejection honestly with exact error details and local-vs-production HTTPS differences.
3. **Third-party consent screen and grant revocation UX**: Check whether the candidate displays client identity and scopes at consent and lets a user inspect and revoke third-party app grants (`#1738` check for Rauthy; `consentPage` check for Better Auth).
4. **XD3 immediate user cutoff**: Disable and delete an active user on the candidate service and verify immediate refresh `invalid_grant` and access denial at `ResourceServerStub`.
5. **D3 delegation and machine identities**: Verify Rauthy RFC 8693 token exchange (`act` claim) + `client_credentials` custom claims, and Better Auth M2M + optional agent identity status.
6. **OIDC Client compatibility and Korean UI**: Verify `prompt=login`, `max_age`, fresh `auth_time`, `sid` behavior, logout (RP-initiated / back-channel), and Korean locale availability.
7. **Structured evidence output**: Write sanitized metrics and pass/fail findings via `EvidenceRecorder` with zero raw tokens or secrets stored.

---

## 9. Risks

- **Rauthy CIMD SSRF guard vs local testing and consent UX**: Rauthy `v0.37.1` blocks private/loopback IPs in CIMD fetches, which protects production deployments but can block loopback test fixtures unless explicitly configured or fronted appropriately. Rauthy also lacks a mature per-app user consent/revocation UI (`#1738`).
- **Better Auth runtime and spec stability**: Better Auth adds a TypeScript runtime sidecar next to Python Claire, relies on custom `loginPage`/`consentPage` templates in that sidecar, lacks native RFC 8693 `act` token exchange, and keeps its MCP 2026-07-28 profile in beta docs and `@better-auth/agent-auth` at `v1.0-draft` ("not yet stable").
- **Sidecar availability**: Under D1/D2, the external auth sidecar and its SQLite/Hiqlite data store run next to every Claire server (including single mode); if the sidecar stops, new sign-ins and token refreshes fail.
- **Re-authorization at cutover**: Existing Claire OAuth grants end at D1 cutover, so MCP clients must authorize again against the new external AS.

---

## 10. Post-Measurement Next Steps

1. Review the verified local measurements in Section 12 (`.dev/auth-bench/evidence.json`) and re-run `tests/test_auth_bench.py` (`CB_AUTH_BENCH_TEST=1`) if candidate versions or configurations change.
2. Review and lock owner decisions `RD1`–`RD8` in [`RAUTHY_AUTH_CUTOVER_DESIGN.md`](../design/RAUTHY_AUTH_CUTOVER_DESIGN.md), which addresses the measured Issue `#1738` findings (silent SSO CIMD `write` issuance and missing non-admin per-app revocation UI), D2 `/setup` and `/invite/{code}` flows, C-1 Telegram bot evolution, gateway header stripping, and Hiqlite backup/restore.

---

## 11. Sources (Reviewed 2026-11-29 and 2026-11-30)

- **MCP Authorization**: https://modelcontextprotocol.io/specification/2026-07-28/basic/authorization, https://modelcontextprotocol.io/specification/2026-07-28/basic/authorization/client-registration
- **Rauthy**: https://sebadob.github.io/rauthy/, https://github.com/sebadob/rauthy, https://github.com/sebadob/rauthy/releases (v0.35.2 – v0.37.2), issue `#1738` (https://github.com/sebadob/rauthy/issues/1738), issues `#1896`/`#1900` (https://github.com/sebadob/rauthy/issues), discussion `#1590` (https://github.com/sebadob/rauthy/discussions/1590)
- **Better Auth**: https://better-auth.com/docs/plugins/oauth-provider, https://better-auth.com/docs/plugins/oauth-provider/sign-in-flow, https://better-auth.com/docs/plugins/oauth-provider/reference, https://better-auth.com/docs/plugins/mcp, https://better-auth.com/docs/beta/plugins/mcp, https://better-auth.com/docs/plugins/agent-auth, https://better-auth.com/docs/adapters/sqlite, https://agentauthprotocol.com/, third-party overview: https://devtune.ai/verticals/agent-authentication-identity-for-ai/better-auth
- **Earlier Screening Sources (2026-11-29)**:
  - Keycloak: https://www.keycloak.org/securing-apps/mcp-authz-server, https://www.keycloak.org/securing-apps/token-exchange, https://www.keycloak.org/server/features, https://www.keycloak.org/26.6/high-availability/single-cluster/concepts-memory-and-cpu-sizing
  - Logto: https://docs.logto.io/use-cases/ai/mcp-server-add-auth, https://docs.logto.io/logto-oss/get-started-with-oss, https://logto.io/pricing
  - Casdoor: https://casdoor.org/docs/mcp-auth/overview, https://casdoor.org/docs/application/dynamic-client-registration
  - Zitadel: https://zitadel.com/docs/guides/integrate/dynamic-client-registration, https://zitadel.com/docs/guides/integrate/token-exchange, https://zitadel.com/docs/self-hosting/manage/requirements
  - authentik: https://docs.goauthentik.io/install-config/install/docker-compose/
  - Ory: https://www.ory.com/docs/hydra/self-hosted/dependencies-environment, https://www.ory.com/docs/oss/deployment

---

## 12. Verified Local Measurement Summary (2026-11-30)

All values below come from the verified test run and `.dev/auth-bench/evidence.json` (recorded `2026-11-29T16:49:28.485946+00:00`, zero raw tokens or secrets).

### 12.1 Executed Commands and Outcomes

- `UV_CACHE_DIR=/tmp/uv-cache /home/fow/.local/bin/uv run --no-sync pytest tests/test_docs_consistency.py tests/test_auth_bench_unit.py -q` -> `163 passed in 5.00s`
- `.venv/bin/ty check tests/auth_bench/ tests/test_auth_bench_unit.py tests/test_auth_bench.py` -> `All checks passed!`
- `CB_AUTH_BENCH_TEST=1 UV_CACHE_DIR=/tmp/uv-cache /home/fow/.local/bin/uv run --no-sync pytest tests/test_auth_bench.py -q -p no:cacheprovider --basetemp=.dev/auth-bench-pytest` -> `13 passed in 43.59s`
- Follow-on Rauthy Issue `#1738` targeted probe: `CB_AUTH_BENCH_TEST=1 UV_CACHE_DIR=/tmp/uv-cache /home/fow/.local/bin/uv run --no-sync pytest tests/test_auth_bench.py -k "rauthy or test_07_write_and_verify_evidence" -q -p no:cacheprovider --basetemp=.dev/auth-bench-pytest` -> `8 passed, 1 skipped, 6 deselected in 31.72s` (`.dev/auth-bench/evidence.json` recorded `2026-11-29T17:56:21.632903+00:00`)

### 12.2 Measured Candidate Results (7-Point Suite + `#1738` Probe)

| Measured Point | **Rauthy (`ghcr.io/sebadob/rauthy:0.37.2`, embedded Hiqlite)** | **Better Auth (`better-auth@1.7.28`, `denoland/deno:2.9.8` `node:sqlite`)** |
| :--- | :--- | :--- |
| **1. Weight (RSS, CPU, latency)** | Idle `40.15`–`40.19 MB` RSS (`0.11`–`0.16%` CPU); load `40.25`–`40.30 MB` RSS (`0.11`–`0.17%` CPU); `1.826`–`2.104 ms` p95 latency across 20 token requests. | Idle `60.52 MB` RSS (`0.0%` CPU; point-1 sample `60.62 MB`); load `62.76 MB` RSS (`0.01%` CPU); `2.493 ms` p95 latency. |
| **1. SQLite / Hiqlite backup & restore** | `backup_ok=true`, `restore_ok=true` (`1,069,056` bytes); verified with `PRAGMA integrity_check` and `HQL_BACKUP_RESTORE`. | `backup_ok=true`, `restore_ok=true` (`315,392` bytes); verified with `node:sqlite` online backup and `PRAGMA integrity_check=ok` (`user: 3`, `oauthClient: 3`, `jwks: 1`). |
| **2. Discovery & OIDC RFC 8707 `resource`** | Discovery reports `client_id_metadata_document_supported=true`, `authorization_response_iss_parameter_supported=true`, and `token-exchange` grant support. OIDC `resource` issued `at+jwt` (`aud`: `["claire", "<resource_uri>"]`, HTTP `200` at `ResourceServerStub`). | Discovery reports `client_id_metadata_document_supported=true` and `authorization_response_iss_parameter_supported=true` (`grant_types_supported`: `authorization_code`, `client_credentials`, `refresh_token`). OIDC `resource` issued `at+jwt` (`aud`: `["<resource_uri>", "<issuer>/oauth2/userinfo"]`, HTTP `200` at `ResourceServerStub`). |
| **2. Local CIMD fixtures (`/claude.json`, `/chatgpt.json`, `/chatgpt-unknown-grant.json`)** | All 3 fixtures returned HTTP `200` and passed `ResourceServerStub` (`200`, `at+jwt`) **when local overrides `danger_allow_private_addresses=true` and `danger_unencrypted=true` were enabled**. Production defaults block private/HTTP CIMD via `GuardedFetcher` SSRF guard. | All 3 local fixtures **failed** (`status_code=302`, `error="invalid_client"`, `error_description="client not found"`). `@better-auth/cimd` enforces `https:` and public-routable hosts in `validateClientIdUrl()` and `fetchClientMetadataResource()`. |
| **3. Consent & grant revocation UX** | `consent_shown=false`, `client_named=true` (`client_name`/`client_url` shown on login page, no separate scope consent screen). `/oidc/token/revoke` succeeded (`revoked=true`); post-revoke refresh failed (`404 NotFound`). | `consent_shown=true`, `client_named=true` via thin sidecar `consentPage`. **Caveat**: `/oauth2/delete-consent` deleted the consent row without revoking the refresh token; explicit `/oauth2/revoke` returned `200`, and post-revoke refresh failed (`400 invalid_grant`). |
| **3b. Issue `#1738` SSO CIMD `write` & user Account UI probe** | **Silent SSO CIMD `write` confirmed**: `GET /oidc/authorize` with active Alice SSO session returned `200` (`tpl_login_action="Refresh"`, `consent_ui_detected=false`), `POST /oidc/authorize/refresh` returned `202` (`silent_code_issued=true`), token exchange returned `200` with `granted_scopes=["openid", "profile", "write"]`, and `ResourceServerStub` accepted `write` (`200`). **User Account UI**: `/auth/v1/account` (`200`) exposes only self profile/OTP/passkey/devices (`user_self=200`, `user_devices=200`, `sessioninfo=200`); `clients_list=403`, `sessions_list=401`, `oidc_grants=404` (`per_app_list_available=false`, `per_app_revoke_available=false`). | Not applicable (`#1738` is Rauthy-specific; Better Auth `consentPage` showed scopes). |
| **4. XD3 user disable cutoff** | Disable (`401 Disabled`, `"User is not enabled"`) and relogin (`authorize_http_401`) both blocked access immediately. | Relogin blocked (`login_rejected`), **but existing `offline_access` refresh succeeded (`200`)** after `admin.banUser` + `revokeUserSessions`. |
| **4. XD3 user delete cutoff** | Delete cut off refresh immediately (`404 NotFound`, `"no rows returned"`). | Delete (`admin.removeUser`) cut off refresh immediately (`400 invalid_grant`, `"session not found"`). |
| **5. D3 RFC 8693 token exchange & M2M** | RFC 8693 `token-exchange` succeeded (`200`, `act={"sub": "claire-agent"}`); `client_credentials` succeeded (`200`, `client_credentials_map_sub=true`, root claims `agent_role`, `tenant`, `sub`). | RFC 8693 `token-exchange` failed (`400 unsupported_grant_type`, `act_claim=null`). `client_credentials` succeeded (`200`, resource-bound JWT). `@better-auth/agent-auth@0.6.2` (`1.0-draft`) exposed `modes=["delegated", "autonomous"]` and `approval_methods=["ciba", "device_authorization"]`. |
| **6. OIDC step-up, logout, & Korean locale** | `step_up_prompted=true` (`auth_time` updated by `+1s`, `sid` unchanged); logout `302` with `backchannel_received=true` (`bcl_tokens=1`) and `session_ended=true`. `ui_locales=ko` rendered `<html lang='en-US'>`; `Accept-Language=ko` rendered `<html lang='ko-KR'>`. | `step_up_prompted=true` (`auth_time` `1795971009` -> `1795971010`, new `sid`); logout `302` (`session_ended=true`, `backchannel_received=false`). Thin sidecar `loginPage` rendered Korean labels for `ui_locales=ko`. |

### 12.3 Caveats and Remaining Unmeasured Areas

- **Rauthy `#1738` gap (verified)**: Because Rauthy `v0.37.2` silently issues `write` CIMD tokens during active SSO without a consent prompt and lacks a non-admin per-app revoke UI, [`RAUTHY_AUTH_CUTOVER_DESIGN.md`](../design/RAUTHY_AUTH_CUTOVER_DESIGN.md) §4.3 enforces a Claire-side client registry, `write`-scope approval gate, and instant per-app revocation in `/account/mcp`.
- **Better Auth XD3 gap**: Because `admin.banUser` + `revokeUserSessions` did not reject existing `offline_access` refresh tokens (`200`), Better Auth cannot guarantee `XD3` disable-only cutoff without additional token revocation or upstream fix.
- **CIMD local vs production caveat**: Neither candidate allows local HTTP loopback CIMD by default. Rauthy passed with local dev config overrides (`danger_allow_private_addresses=true`, `danger_unencrypted=true`); Better Auth rejected all local HTTP/loopback CIMD URLs (`302 invalid_client`). Production public-HTTPS CIMD behavior against real Claude.ai and ChatGPT servers remains unmeasured.
- **Unmeasured claims still open**: Multi-user concurrency and Hiqlite HA cluster memory (`~65 MB` claim), multi-instance DPoP (`RFC 9449`) replay resistance, Rauthy open issues `#1896`/`#1900`, `@better-auth/agent-auth` runtime execution stability (`1.0-draft`), and formal security advisory/CVE response history (`K1`+`K3`) remain unmeasured.
