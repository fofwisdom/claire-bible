# Delegation of Sign-In, Token Issuance, and Service Accounts to an External Authentication Service

- **Status**: Idea (2026-11-29). No owner decision. Do not implement from this document (`AGENTS.md`, documentation folders).
- **Purpose given by the owner (2026-11-29)**: an external service does three functions for Claire: (D1) it issues the tokens of MCP and API clients (Claire stops being an OAuth authorization server); (D2) it does all sign-in (passwords, passkeys, MFA, password reset, sessions; the local password sign-in of Claire ends); (D3) it gives agent and service accounts (machine-to-machine). The external service is not one IdP entry among others (that review is [`ZITADEL_IDP_IDEAS.md`](ZITADEL_IDP_IDEAS.md)).
- **Evidence**: official documentation of each product, read on 2026-11-29 (Section 9); third-party comparisons are marked. Nothing in this document is measured.

## 1. Summary

1. **D2 needs almost no new protocol work.** The implemented IdP function already makes an IdP the only sign-in of an account that came from a trusted IdP entry (owner decisions XD1 and XD4), with step-up through the IdP, back-channel logout, and the removal check. D2 for every account needs a server switch that turns off the local password sign-in, and a rule for the administrator account (made by `/setup`). Any of the products below can be that IdP.
2. **D1 is the large change.** Claire would become an OAuth resource server only: it would validate tokens of the external service and stop issuing its own. That replaces `src/claire/api/oauth.py` (registration, authorization with the write or read-only choice, consent, token, revocation, device flow, token exchange, the Telegram approval of an authorization) and changes the agent clients.
3. **Only Logto covers the current MCP authorization rules without experimental flags**, according to its documentation: Client ID Metadata Documents, RFC 8707 resource indicators with the access token audience set to the resource, custom permissions in the `scope` claim, and a consent screen for third-party clients. Keycloak covers them with experimental features. Zitadel does not support RFC 8707 and does not state Client ID Metadata Documents.
4. **The free cloud plans do not fit D1 as published**: Logto Cloud Free has no API resources and no third-party apps; Zitadel Cloud Free counts a token refresh as daily activity and allows 100 daily active users. Large free plans exist at commercial MCP-focused vendors (WorkOS, Auth0, Stytch), with an external dependency that `GOALS.md` lists as a non-goal when it is forced.
5. **The current Claire authorization server is also behind the MCP specification of 2026-07-28**: it has Dynamic Client Registration (now deprecated but permitted), and no Client ID Metadata Documents, no handling of the `resource` parameter, and no RFC 9207 `iss`. So "keep Claire's server and complete it" is an option with a cost to compare (Section 7, option O1).

## 2. Requirements

| ID | Requirement | Source |
| :--- | :--- | :--- |
| R1 | MCP authorization (specification 2026-07-28): the authorization server gives RFC 8414 or OpenID Connect discovery (MUST); a client registration path: Client ID Metadata Documents (SHOULD), pre-registration, Dynamic Client Registration (MAY, deprecated); clients MUST send the RFC 8707 `resource` parameter in authorization and token requests, and the MCP server MUST validate that the token audience is that server; RFC 9207 `iss` in authorization responses (SHOULD); refresh tokens at the discretion of the server. | MCP specification, authorization and client registration pages |
| R2 | Claire permissions: `readonly` and `write` in the token, with the choice of the person at consent; a consent screen that names the third-party client. | `oauth.py`, `e2e/oauth_consent_write_choice.spec.js` |
| R3 | Claire flows that use its own server now: device flow (CLI and agent clients), token exchange (agent clients, account binding), Telegram approval of an authorization, magic links of the CLI and Telegram. | `oauth.py`, `security.py`, `telegram/bot.py`, `cli.py` |
| R4 | Sign-in: passwords, passkeys, TOTP and recovery codes, password reset, invitation-only signup (decision D9) and trusted signup (XD1), Korean user interface (i18n rule en/ko), step-up (`prompt=login`, `max_age`, `auth_time`), back-channel logout. | `ACCOUNTS.md` §5, §10 |
| R5 | Removal at the service stops every Claire service (owner decision XD3); a push event (webhook) helps. | `ACCOUNTS.md` §10 "IdP 상태 확인" |
| R6 | Migration of existing local accounts: Claire stores scrypt hashes (n=2^15, r=8). | `auth_db.py` |
| R7 | Machine identities: client credentials, personal access tokens, delegation (`act` claim) so that an agent acts for one Claire account ("no account, no action"). | sidecar design principle 4 |
| R8 | Development tests run against a self-hosted copy (`PRINCIPLES.md` A2). Claire is MIT; a separate service over HTTP does not change the Claire license. | `LICENSE.md` |

## 3. Candidates

| Product (version) | License, form | D1: MCP authorization | D2: sign-in | D3: machines |
| :--- | :--- | :--- | :--- | :--- |
| **Logto** (1.46.0) | MPL-2.0 self-hosted (Node.js, PostgreSQL 14+; recommended 2 vCPU, 8 GiB); Logto Cloud | Client ID Metadata Documents **supported** ("Dynamic app", tenant switch, needs the SSRF protection; dynamic clients get authorization code with PKCE and refresh only, and share one permission set). RFC 8707 **supported**: API resources, `resource` in authorize, token, and refresh requests, `aud` = resource, a default resource for clients that send none. Custom permissions in `scope`. Consent screen always for third-party and dynamic clients. Refresh rotation on by default (refresh TTL 14 days, at most 180; grant TTL 180 days). Dynamic Client Registration: not stated. | Passwords, magic links, email and SMS codes, social connectors, invitation-only signup, passkeys and MFA (Cloud: Pro or add-on; self-hosted availability not stated), Korean (`ko` locale). Import with hashes: bcrypt, MD5, SHA1, SHA256, and a "Legacy" format for Node.js algorithms (examples: salted SHA256, PBKDF2, Firebase scrypt); a generic scrypt: not stated. Webhooks: `User.SuspensionStatus.Updated`, `User.Deleted`, HMAC-SHA256 signature, retries on 5xx. | Client credentials (M2M apps with roles; `sub` = app ID). Token exchange (off by default per app). Personal access tokens and impersonation: Pro on Cloud; self-hosted availability not stated. |
| **Keycloak** (26.8.2, 2026-11-05) | Apache-2.0 self-hosted (Java); already in the Claire development stack | Official MCP guide. RFC 8414, RFC 9207, Dynamic Client Registration: supported. Client ID Metadata Documents: **experimental** (`--features=cimd`; trusted domains required; "does not support ChatGPT's Client ID Metadata Document"). RFC 8707: **experimental** (`--features=resource-indicators`; else an audience mapper per client scope). Conformance to MCP 2026-07-28: experimental. Custom client scopes and "Consent required" per client. | Passkeys, WebAuthn, TOTP, recovery codes (supported, on by default). Hashes: argon2, PBKDF2; no scrypt (a custom hash provider is Java code). Korean locale: not stated. Events: event listener SPI and a Workflows function on user events (details not read). Measured as an IdP in Claire (design document §5.1). | Client credentials with service accounts, device flow (supported). Standard token exchange V2 (supported); delegation with `act` is preview; impersonation not in V2. |
| **Zitadel** (4.20.6, 2026-11-25) | AGPL-3.0 core, MIT login; self-hosted (Go, Next.js, PostgreSQL 14–18) or Cloud | Dynamic Client Registration off by default; MCP needs open unauthenticated registration. Client ID Metadata Documents: not stated. RFC 8707: **not supported** (`resource` ignored; `invalid_target` in token exchange). Audience by a project scope. Custom scopes: not stated (permissions are project roles). Consent: not stated. | Not read in full (research stopped). Login V2 is a separate application. | Service users, token exchange (impersonation needs instance settings and roles), device flow. |
| **authentik** (2026.8) | MIT core plus enterprise features; self-hosted | Dynamic Client Registration only in the enterprise edition of 2026.8 (third-party gateway documentation); Client ID Metadata Documents and RFC 8707: not stated. | Measured as an IdP in Claire. | Not reviewed. |
| **Ory** (Hydra, Kratos) | Apache-2.0 self-hosted; Ory Network (free plan for development only) | Hydra: Dynamic Client Registration; Client ID Metadata Documents not supported (third-party guide). | Kratos has no built-in hosted login pages; the product builds them. | Not reviewed. |
| **WorkOS AuthKit, Auth0, Stytch, Descope** | Commercial cloud | Vendors report Client ID Metadata Documents (Auth0, Descope, WorkOS) and resource indicators (WorkOS). | Full. | Full. |

Not reviewed: Casdoor, Rauthy, Kanidm, Authelia, Pocket ID, Janssen, WSO2 Identity Server, SuperTokens, Better Auth.

## 4. Free Cloud Plans

| Plan | Fact | Fit for D1 |
| :--- | :--- | :--- |
| Logto Cloud Free | $0; 50,000 MAU; 50,000 access tokens a month (each refresh that issues an access token counts); 3 applications, 1 M2M app; **API resources "-"**; **third-party apps "-"**; 1 webhook. | No: MCP needs API resources and third-party (dynamic) apps. |
| Zitadel Cloud Free | 100 daily active users; a token refresh and a service user authentication count; no custom domain; no SLA; termination after 30 days with no activity ([`ZITADEL_IDP_IDEAS.md`](ZITADEL_IDP_IDEAS.md) §6). | Weak: RFC 8707 not supported, and the activity limit. |
| WorkOS AuthKit | Free up to 1,000,000 MAU (third-party comparisons; official page not read). | Possible; commercial dependency. |
| Auth0 Free | 25,000 MAU or fewer (sources disagree); MCP support generally available in May 2026, inclusion in the free plan not confirmed. | Not confirmed. |
| Stytch Free | 10,000 MAU and agents, 1,000 M2M tokens (third-party). | Not confirmed. |

## 5. Effect on Claire of Each Function

| Function | Claire keeps | Claire changes |
| :--- | :--- | :--- |
| D2 sign-in | Accounts, USERNAME, roles, status, knowledge bases, federation identity, the IdP function (links by `(iss, sub)`, trusted signup, step-up, back-channel logout, removal check). | A server switch that turns off password sign-in and the password routes; the bootstrap of the administrator through the service; migration of local accounts (R6: password reset or an import that verifies scrypt); the invitation rule (D9) or trusted signup for all. |
| D1 tokens | Authorization decisions per knowledge base. | Remove the authorization server of `oauth.py`; validate the access tokens of the service (JWKS or introspection, `aud` = the Claire MCP URL, `iss`), map `sub` to an account (the `account_identities` links can do it), map `readonly`/`write` to permissions of the service; the Protected Resource Metadata names the service as authorization server; rebuild or drop the Telegram approval, the device flow, the token exchange, and the magic links; update the agent clients. Every request of an MCP client then depends on the service. |
| D3 machines | The rule "no account, no action". | A model for machine identities: one service client per agent with delegation (`act`) to one account, or client credentials bound to an account by Claire; the service must support delegation (Logto token exchange, Keycloak delegation preview). |

Removal at the service (XD3): with D1 and D2, the service refuses new tokens and refreshes for a removed person, so MCP access ends when the last access token expires (its lifetime becomes the delay); a webhook (Logto) or an event listener (Keycloak) can tell Claire at once. The Claire removal check stays useful for the Claire-side suspension.

## 6. Risks

- The MCP authorization rules change often (four revisions since 2025-03; Dynamic Client Registration became deprecated in 2026-07-28). Delegation moves this work to the vendor, but Claire then depends on the release pace of that vendor; Keycloak still marks the needed parts experimental.
- Claire-specific behavior (the write or read-only choice at consent, the Telegram approval) has no direct equivalent in the products; per-scope consent choices are not stated for Logto or Keycloak.
- A self-hosted service adds a process and PostgreSQL to each Claire server, also in single mode; a Claire server without the service cannot sign anyone in.
- Migration of existing accounts and existing OAuth grants of agent clients: every MCP client must authorize again.

## 7. Options

| Option | Content | Cost and benefit |
| :--- | :--- | :--- |
| O1 | Keep the Claire authorization server and complete it for MCP 2026-07-28 (Client ID Metadata Documents, RFC 8707 audience, RFC 9207 `iss`); do D2 with the existing IdP function and a switch that turns off password sign-in; add machine accounts to Claire. | Least change; Claire-specific flows stay; the MCP rule work stays in Claire. |
| O2 | Self-hosted Logto for D1, D2, D3. | Best documented fit for the MCP rules; largest Claire change (Section 5); MPL-2.0; Node.js and PostgreSQL per server. |
| O3 | Self-hosted Keycloak for D1, D2, D3. | Mature, Apache-2.0, already in the development stack; the MCP parts are experimental (and ChatGPT's metadata document is refused); no scrypt import. |
| O4 | Self-hosted Zitadel for D1, D2, D3. | RFC 8707 missing; Client ID Metadata Documents not stated; weakest fit for D1 of the three. |
| O5 | A commercial cloud service (WorkOS, Auth0, Stytch). | No operations; external dependency (`GOALS.md` non-goal when forced); no self-hosted test copy. |
| O6 | D2 only through an external service (Logto, Keycloak, or Zitadel as the single IdP), Claire keeps D1 and D3 (O1 without the MCP completion, or with it). | Small change; the external service does the sign-in work the owner wants delegated. |

## 8. Proposed Owner Decisions

1. Which of D1, D2, D3 must leave Claire, and why (less own code, standards completeness, operations, features such as passkeys and MFA).
2. If D1 leaves: the product (Logto first on the documented facts), and a measurement unit with a self-hosted copy in `tests/idp_stack.py`: Client ID Metadata Documents with the real metadata documents of Claude and ChatGPT, RFC 8707 audience, permission mapping for `readonly`/`write`, consent, refresh and revocation, webhooks, delegation for agents, and the import of a Claire scrypt hash.
3. If only D2 leaves: option O6, which needs a password sign-in switch and an administrator bootstrap rule in Claire.

## 9. Sources (read 2026-11-29)

- MCP: https://modelcontextprotocol.io/specification/2026-07-28/basic/authorization, https://modelcontextprotocol.io/specification/2026-07-28/basic/authorization/client-registration
- Logto: https://docs.logto.io/use-cases/ai/mcp-server-add-auth, https://docs.logto.io/use-cases/ai/mcp-server-enable-third-party-ai-agent-access, https://docs.logto.io/integrate-logto/third-party-applications/dynamic-apps, https://docs.logto.io/authorization/global-api-resources, https://docs.logto.io/quick-starts/m2m, https://docs.logto.io/user-management/personal-access-token, https://docs.logto.io/developers/user-impersonation, https://docs.logto.io/developers/webhooks/webhooks-events, https://docs.logto.io/user-management/user-migration, https://docs.logto.io/introduction/set-up-logto-oss, https://docs.logto.io/logto-oss/get-started-with-oss, https://docs.logto.io/integrate-logto/application-data-structure, https://logto.io/pricing, https://github.com/logto-io/logto
- Keycloak: https://www.keycloak.org/securing-apps/mcp-authz-server, https://www.keycloak.org/securing-apps/token-exchange, https://www.keycloak.org/server/features, https://www.keycloak.org/docs/latest/server_admin/index.html, https://github.com/keycloak/keycloak/releases
- Zitadel: https://zitadel.com/docs/guides/integrate/dynamic-client-registration, https://zitadel.com/docs/apis/openidoauth/endpoints, https://zitadel.com/docs/guides/integrate/token-exchange, https://zitadel.com/docs/guides/integrate/token-introspection, https://zitadel.com/docs/apis/openidoauth/scopes
- authentik (third party): https://agentgateway.dev/docs/kubernetes/latest/documentation/mcp/auth/authentik/
- Ory: https://www.ory.com/docs/open-source; Hydra and Client ID Metadata Documents (third party): https://dev.to/this-is-learning/securing-mcp-servers-with-oauth2-ory-hydra-claude-code-chatgpt-58hm
- Commercial (third party unless noted): https://workos.com/blog/best-mcp-server-authentication-providers, https://auth0.com/blog/auth0-auth-for-mcp-servers-generally-available/ (vendor), https://www.descope.com/blog/post/cimd-support (vendor), https://www.propelauth.com/post/auth-providers-secure-your-mcp-server-2026-comparison
