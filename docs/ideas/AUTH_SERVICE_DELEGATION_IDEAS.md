# Delegation of Sign-In, Token Issuance, and Service Accounts to an External Authentication Service

- **Status**: Idea (2026-11-29). No owner decision. Do not implement from this document (`AGENTS.md`, documentation folders).
- **Purpose given by the owner (2026-11-29)**: an external service does three functions for Claire: (D1) it issues the tokens of MCP and API clients (Claire stops being an OAuth authorization server); (D2) it does all sign-in (passwords, passkeys, MFA, password reset, sessions; the local password sign-in of Claire ends); (D3) it gives agent and service accounts (machine-to-machine). The external service is not one IdP entry among others (that review is [`ZITADEL_IDP_IDEAS.md`](ZITADEL_IDP_IDEAS.md)).
- **Reason given by the owner**: other communities maintain these standards for a long time; Claire must not make problems with its own immature code for them. The reason is not a smaller code base, so this document does not compare options by the size of the change.
- **Evidence**: official documentation of each product, read on 2026-11-29 (Section 10); third-party sources are marked. Nothing in this document is measured.

## 1. Summary

1. **The criteria follow the owner's reason** (Section 3): long-term maintenance by a community or project with a track record, stable (not experimental) support of the current MCP authorization rules, security response, license, and the weight of self-hosting.
2. **No candidate is verified on all criteria yet** (K3 is not reviewed for any). One standard for all (K4): where the protocol logic and the security decisions live. They live in the external product for Keycloak, Logto, Casdoor, Zitadel, authentik, and Better Auth; Ory Hydra gives the login and consent decision to an application that the product writes. MCP rules (K2): Logto and Better Auth document Client ID Metadata Documents and RFC 8707 (the Better Auth MCP profile of 2026-07-28 is in beta documentation); Casdoor documents an MCP guide with claims to verify; Keycloak marks them experimental; Zitadel has no RFC 8707. Weight (K5): Casdoor and Better Auth can use SQLite; Keycloak (about 1250 MB per instance) and Logto (recommended 8 GiB) are the heaviest by their documents.
3. **All self-hosted candidates except Casdoor and Better Auth need PostgreSQL (or another server database) in production.** Claire runs on SQLite now, so the database is a large part of the added weight.
4. **D2 alone is possible with the implemented IdP function**: an IdP can already be the only sign-in of an account (owner decisions XD1, XD4); all accounts need a switch that turns off the password sign-in and a rule for the administrator account. The sign-in work itself is then done by the external product.
5. **The Claire authorization server is behind the MCP specification of 2026-07-28**: Dynamic Client Registration (now deprecated but permitted) exists; Client ID Metadata Documents, the handling of the `resource` parameter (RFC 8707), and RFC 9207 `iss` do not. Keeping it means keeping security-critical protocol work in Claire's own code, against the owner's reason.

## 2. Requirements

| ID | Requirement | Source |
| :--- | :--- | :--- |
| R1 | MCP authorization (specification 2026-07-28): RFC 8414 or OpenID Connect discovery (MUST); a client registration path: Client ID Metadata Documents (SHOULD), pre-registration, Dynamic Client Registration (MAY, deprecated); clients MUST send the RFC 8707 `resource` parameter in authorization and token requests, and the MCP server MUST validate that the token audience is that server; RFC 9207 `iss` (SHOULD). | MCP specification |
| R2 | `readonly` and `write` permissions in the token, with the choice of the person at consent; a consent screen that names the third-party client. | `oauth.py`, `e2e/oauth_consent_write_choice.spec.js` |
| R3 | Flows on the Claire server now: device flow, token exchange, Telegram approval of an authorization, magic links of the CLI and Telegram. | `oauth.py`, `security.py`, `telegram/bot.py`, `cli.py` |
| R4 | Sign-in: passwords, passkeys, TOTP and recovery codes, password reset, invitation-only signup (D9) and trusted signup (XD1), Korean user interface, step-up (`prompt=login`, `max_age`, `auth_time`), back-channel logout. | `ACCOUNTS.md` §5, §10 |
| R5 | Removal at the service stops every Claire service (XD3); a push event (webhook) helps. | `ACCOUNTS.md` §10 |
| R6 | Migration of local accounts: Claire stores scrypt hashes (n=2^15, r=8). | `auth_db.py` |
| R7 | Machine identities that act for one Claire account (delegation, `act`). | sidecar design principle 4 |
| R8 | Development tests run against a self-hosted copy (`PRINCIPLES.md` A2). Claire is MIT; a separate service over HTTP does not change the Claire license. | `LICENSE.md` |

## 3. Criteria (from the owner's reason)

| ID | Criterion |
| :--- | :--- |
| K1 | Maintenance: age of the project, governance (foundation or community, or one company), release cadence. |
| K2 | Conformance: the MCP rules of R1 are supported as stable features, not experimental or beta. |
| K3 | Security response: published advisories and fixes (not yet reviewed for any candidate). |
| K4 | The protocol logic and the security decisions (authentication result, consent result, token issuance) live in software maintained by the external project, not in code that Claire writes. Configuration, pages that only show and pass back the request, and the deployment of the product are not security decisions. |
| K5 | Weight of self-hosting: processes, database, memory, CPU. |
| K6 | License compatible with distribution next to Claire. |

## 4. Candidates: Functions

| Product (version) | Form, license, maintainer | D1: MCP authorization | D2: sign-in | D3: machines |
| :--- | :--- | :--- | :--- | :--- |
| **Keycloak** (26.8.2, 2026-11-05) | Server; Apache-2.0; community project (foundation and age not verified in this review) | Official MCP guide. RFC 8414, RFC 9207, Dynamic Client Registration: supported. Client ID Metadata Documents: **experimental** (`--features=cimd`; refuses ChatGPT's document). RFC 8707: **experimental** (`--features=resource-indicators`). MCP 2026-07-28 conformance: experimental. Custom client scopes; "Consent required" per client. | Passkeys, WebAuthn, TOTP, recovery codes (supported). Hashes argon2, PBKDF2; no scrypt (a Java provider is needed). Korean: not stated. Measured as an IdP in Claire. | Client credentials, device flow, standard token exchange V2 (supported); delegation preview. |
| **Logto** (1.46.0) | Server; MPL-2.0; company-led (not verified in this review) | Client ID Metadata Documents and RFC 8707 **supported**; custom permissions in `scope`; consent screen for third-party clients; refresh rotation. Dynamic Client Registration: not stated. | Passwords, magic links, codes, social connectors, invitation-only signup, Korean; passkeys and MFA on Cloud Pro (self-hosted: not stated). Import: bcrypt, MD5, SHA1, SHA256, "Legacy" Node.js formats; generic scrypt not stated. Webhooks for suspension and deletion. | Client credentials, token exchange; personal access tokens and impersonation on Cloud Pro (self-hosted: not stated). |
| **Casdoor** (version not read) | Server (Go, web UI); Apache-2.0 (not confirmed in an official source read); Casbin organization | Official page "Casdoor as MCP Auth Provider": OAuth 2.1 endpoints, RFC 8414, PKCE. Dynamic Client Registration RFC 7591 and 7592: supported, off by default, per organization. Client ID Metadata Documents: the docs say Casdoor follows the draft. RFC 8707: listed in a comparison table on the Casdoor page (to verify). | Not read in this review. | Not read in this review. |
| **Zitadel** (4.20.6, 2026-11-25) | Server; AGPL-3.0 core, MIT login; one company | Dynamic Client Registration off by default (MCP needs open registration). Client ID Metadata Documents: not stated. RFC 8707: **not supported**. | Not read in full. | Service users, token exchange, device flow. |
| **authentik** (2026.8) | Server; MIT core plus enterprise; one company | Dynamic Client Registration only in the enterprise edition (third party). | Measured as an IdP in Claire. | Not reviewed. |
| **Better Auth** (v1.8 beta docs for MCP) | **TypeScript library**, not a server; license not confirmed in sources read; one project, young | OAuth 2.1 Provider plugin: Dynamic Client Registration, Client ID Metadata Documents, RFC 8707 resource binding; MCP plugin with RFC 9728 metadata and a 2026-07-28 profile **in beta documentation**. | Through plugins (not read). | Not read. |
| **Ory** (Hydra, Kratos) | Servers without built-in login pages; Apache-2.0; one company | Hydra: Dynamic Client Registration; Client ID Metadata Documents not supported (third party). | Kratos: login and consent pages must be built by the product. | Not reviewed. |

Better Auth runs inside a Node.js, Bun, or Deno application. For Claire (Python), that is a separate TypeScript service: a small application that loads the library with its configuration, and the sign-in and consent pages (`loginPage` and `consentPage` are required options). The pages receive a signed copy of the authorization request and pass it back; with the `oauthProviderClient` plugin "your page needs no OAuth code", and the community package better-auth-ui supplies views. So the protocol and the consent decision stay in the library (K4 holds); the added items are a second runtime and its operation (K5). The Python package `better-auth-server` is an independent port, not the official project.

Not reviewed: Rauthy, Kanidm, Authelia, Pocket ID, Janssen, WSO2 Identity Server, SuperTokens.

## 5. Candidates: Self-Hosting Requirements

| Product | Processes | Database in production | Memory and CPU (source) |
| :--- | :--- | :--- | :--- |
| Keycloak | One Java server | External server database required (the embedded development database is for development) | Base memory of one instance about **1250 MB** (with caches and 10,000 sessions); about 300 MB more outside the heap; a worked example sets a 1360 MB limit. CPU about 1 vCPU for 15 password sign-ins a second, plus 1 vCPU for 120 refreshes a second (official benchmark post); 150% CPU headroom recommended (sizing guide 26.6). |
| Logto | Node.js server (Node.js 22, 24, or 26) | **PostgreSQL 14+** | **Recommended 2 vCPU, 8 GiB memory, 256 GiB disk** (official getting-started page; whether this is a minimum: not stated). |
| Casdoor | One Go server with its web UI | MySQL, PostgreSQL, or SQLite (driver setting); the all-in-one image is for testing only | Official: at least 2 GB of memory to **build** the image; running figures only from third parties (100 MB; 512 MB and 1 vCPU). |
| Zitadel | Zitadel API (Go) and Zitadel Login (Next.js) | **PostgreSQL 14–18** | "about 512MB of RAM and less than one CPU core" for Zitadel itself; tests: 1 CPU and 512 MB; high availability: 3 nodes of 4 CPU and 16 GB (official). The login container and PostgreSQL come in addition. |
| authentik | Server and worker (no Redis in 2026.8, measured in `tests/idp_stack.py`) | **PostgreSQL** | At least 2 CPU cores and 2 GB of memory (official page of 2023.6; the current page does not show the section). |
| Better Auth | A TypeScript service (Node.js, Bun, or Deno) that loads the library | SQLite, PostgreSQL, MySQL, or MSSQL through Kysely, Drizzle, or Prisma | Not stated (depends on the runtime and the load). |
| Ory | Hydra, Kratos, and a login/consent UI application (for example the Node.js reference UI) | PostgreSQL, MySQL, or CockroachDB (SQLite not for production) | Not stated. |

For comparison, the development stack of Claire measured Keycloak 26.8.2 and authentik 2026.8.7 with PostgreSQL 16 in Docker (`tests/idp_stack.py`); memory was not recorded.

## 6. Free Cloud Plans

| Plan | Fact | Fit for D1 |
| :--- | :--- | :--- |
| Logto Cloud Free | 50,000 MAU; 50,000 access tokens a month (each refresh that issues an access token counts); 3 applications, 1 M2M app; **no API resources**; **no third-party apps**. | No. |
| Zitadel Cloud Free | 100 daily active users; a refresh counts; no custom domain; no SLA ([`ZITADEL_IDP_IDEAS.md`](ZITADEL_IDP_IDEAS.md) §6). | Weak. |
| WorkOS AuthKit, Auth0, Stytch | Large free plans by third-party comparisons; not confirmed on official pages. | Not confirmed; commercial dependency. |

## 7. Effect on Claire of Each Function

| Function | Claire keeps | Claire changes |
| :--- | :--- | :--- |
| D2 sign-in | Accounts, USERNAME, roles, status, knowledge bases, federation identity, the IdP function. | A switch that turns off password sign-in; the administrator bootstrap through the service; migration of local accounts (R6); the invitation rule (D9) or trusted signup for all. |
| D1 tokens | Authorization decisions per knowledge base. | Remove the authorization server of `oauth.py`; validate the tokens of the service (`aud` = the Claire MCP URL, `iss`); map `sub` to an account (the `account_identities` links can do it); map `readonly`/`write`; Protected Resource Metadata names the service; rebuild or drop the Telegram approval, device flow, token exchange, and magic links; update the agent clients. |
| D3 machines | "No account, no action". | Machine identities with delegation to one account. |

With D1 and D2, the service refuses new tokens for a removed person, so MCP access ends when the last access token expires; a webhook (Logto) or an event listener (Keycloak) can tell Claire at once (XD3).

## 8. Risks

- The MCP authorization rules change often (four revisions since 2025-03). Delegation puts this work with the product's maintainers; Claire then depends on their pace (Keycloak still marks the needed parts experimental; Better Auth documents its MCP profile as beta).
- The write or read-only choice at consent and the Telegram approval have no direct equivalent in the products.
- The service and its database run next to every Claire server, also in single mode; without the service nobody can sign in.
- Existing OAuth grants of agent clients end: every MCP client must authorize again.

## 9. Next Steps (Owner Decisions Needed)

1. Confirm the criteria K1 to K6 and their order (for example K2 against K5).
2. Choose candidates for a measurement with a self-hosted copy in `tests/idp_stack.py`. The measurement records, for each candidate: real memory and CPU at rest and under sign-in load; Client ID Metadata Documents with the real documents of Claude and ChatGPT; RFC 8707 audience; mapping of `readonly`/`write`; consent; refresh and revocation; webhooks or events; delegation for agents; import of a Claire scrypt hash; the security advisories of the last years (K3).
3. Keep in mind option D2-only (the external product as the single IdP through the implemented IdP function); it leaves D1 in Claire's own code.

## 10. Sources (read 2026-11-29)

- MCP: https://modelcontextprotocol.io/specification/2026-07-28/basic/authorization, https://modelcontextprotocol.io/specification/2026-07-28/basic/authorization/client-registration
- Keycloak: https://www.keycloak.org/securing-apps/mcp-authz-server, https://www.keycloak.org/securing-apps/token-exchange, https://www.keycloak.org/server/features, https://www.keycloak.org/docs/latest/server_admin/index.html, https://github.com/keycloak/keycloak/releases, sizing: https://www.keycloak.org/26.6/high-availability/single-cluster/concepts-memory-and-cpu-sizing, benchmark: https://www.keycloak.org/2025/10/keycloak-benchmark
- Logto: https://docs.logto.io/use-cases/ai/mcp-server-add-auth, https://docs.logto.io/integrate-logto/third-party-applications/dynamic-apps, https://docs.logto.io/authorization/global-api-resources, https://docs.logto.io/quick-starts/m2m, https://docs.logto.io/user-management/user-migration, https://docs.logto.io/developers/webhooks/webhooks-events, https://docs.logto.io/logto-oss/get-started-with-oss, https://logto.io/pricing, https://github.com/logto-io/logto
- Casdoor: https://casdoor.org/docs/mcp-auth/overview, https://casdoor.org/docs/application/dynamic-client-registration, https://casdoor.org/docs/basic/try-with-docker; third party: https://railway.com/deploy/casdoor-sso
- Zitadel: https://zitadel.com/docs/guides/integrate/dynamic-client-registration, https://zitadel.com/docs/guides/integrate/token-exchange, https://zitadel.com/docs/self-hosting/manage/requirements
- authentik: https://docs.goauthentik.io/install-config/install/docker-compose/, https://version-2023-6.goauthentik.io/docs/installation/docker-compose; third party: https://agentgateway.dev/docs/kubernetes/latest/documentation/mcp/auth/authentik/
- Better Auth: https://better-auth.com/docs/plugins/oauth-provider/sign-in-flow, https://better-auth.com/docs/plugins/oauth-provider/reference, https://better-auth.com/docs/plugins/oauth-provider, https://better-auth.com/docs/beta/plugins/mcp, https://better-auth.com/docs/adapters/sqlite; independent port: https://pypi.org/project/better-auth-server/
- Ory: https://www.ory.com/docs/hydra/self-hosted/dependencies-environment, https://www.ory.com/docs/oss/deployment, https://www.ory.com/docs/kratos/guides/deploy-kratos-example; third party: https://dev.to/this-is-learning/securing-mcp-servers-with-oauth2-ory-hydra-claude-code-chatgpt-58hm
- Commercial (third party unless noted): https://workos.com/blog/best-mcp-server-authentication-providers, https://auth0.com/blog/auth0-auth-for-mcp-servers-generally-available/ (vendor)
