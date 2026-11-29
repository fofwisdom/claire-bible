# Zitadel as an IdP of Claire: Zitadel Community (Self-Hosted) and Zitadel Cloud Free

- **Status**: Idea (2026-11-29). No owner decision. Do not implement from this document (`AGENTS.md`, documentation folders).
- **Scope note (2026-11-29)**: the owner's purpose for Zitadel is not an IdP entry. The purpose (token issuance for MCP and API clients, all sign-in, and service accounts) and the comparison with other products are in [`AUTH_SERVICE_DELEGATION_IDEAS.md`](AUTH_SERVICE_DELEGATION_IDEAS.md). This document stays for the Zitadel facts (activity counting of Zitadel Cloud, refresh token lifetimes, roles claim, license).
- **Base**: the implemented IdP function at commit `b0fca49c` ([`ACCOUNTS.md`](../implementation/ACCOUNTS.md) §10, [`EXTERNAL_IDP_LOGIN_COMPLETION_DESIGN.md`](../design/EXTERNAL_IDP_LOGIN_COMPLETION_DESIGN.md) §5.1 and §8.2).
- **Evidence**: official Zitadel documentation, `cmd/defaults.yaml`, the license files, and the Zitadel Cloud pricing and terms pages, read on 2026-11-29 (Section 10). Nothing in this document is measured with a real Zitadel. A fact marked "not stated" is not in the sources.

## 1. Question

Can Claire use Zitadel as an IdP entry, and which form fits: Zitadel Community (self-hosted, open source) or Zitadel Cloud Free?

## 2. Summary

1. **Protocol fit.** On paper, Zitadel gives what the Claire IdP function needs: RS256 ID tokens by default, `client_secret_post`, PKCE S256, `sid` and `auth_time` in the ID token, `offline_access` refresh tokens, `prompt=login` and `max_age`, back-channel logout by default, and RP-initiated logout with `id_token_hint`. Basic use needs setup steps in Zitadel, not code changes in Claire.
2. **The deciding unknown.** The guarantee of owner decision XD3 (removal at the IdP stops every Claire service) depends on one behavior: a refresh with the stored offline grant must fail with `invalid_grant` after Zitadel deactivates or deletes the person. The Zitadel documentation does not state this behavior (Z3). A measurement with a real Zitadel must come before any adoption.
3. **Two Zitadel-specific risks.** The roles claim is not a flat list, so the Claire claim filter cannot read it (Z1); Zitadel has an absolute refresh token lifetime of 90 days by default, which can cause the suspension of an active person who uses only API or MCP access (Z2).
4. **Form.** Zitadel Community is the form that fits a production server. Zitadel Cloud Free fits only a short trial: Zitadel counts a token refresh as activity, and the Claire status check refreshes the grant of each account created through the IdP every 15 minutes, so each such account is a daily active user every day (C1). The free plan also has no custom domain, no SLA, and an automatic termination rule.

## 3. What Claire Needs from an IdP (Implemented Behavior)

| ID | Need | Source in Claire |
| :--- | :--- | :--- |
| N1 | ID token signed with RS256 or ES256 (P-256) | `oidc.py` (`OidcUnsupportedAlgorithmError` otherwise) |
| N2 | Token endpoint client authentication `client_secret_post` | `OidcClient.exchange_code`, `OidcClient.refresh` |
| N3 | Discovery `issuer` equal to the configured issuer (a trailing `/` is ignored) | `OidcClient.get_discovery_doc` |
| N4 | A refresh token for `offline_access`, and `offline_access` in the `scope` of the token response (or the request scopes when the response has no `scope`) | XA14, XM6 |
| N5 | A refresh with the stored grant gives `invalid_grant` when the IdP does not accept the person now; Claire then suspends at once | XA13, XA15, owner principle OP1 |
| N6 | `prompt=login` with a `max_age` value that forces a new authentication, and a fresh `auth_time` | entry setting `reauth_max_age` (XM4) |
| N7 | Known behavior of `sid` at a re-authentication | entry setting `reauth_session` (`same` or `new`, XM5) |
| N8 | Back-channel logout (optional: the status check is the guarantee, OP2) | revised XA6 |
| N9 | RP-initiated logout with `id_token_hint`, `post_logout_redirect_uri`, `client_id` | XA8 |
| N10 | For a claim filter: a top-level claim that is a string or a list of strings | XA4, `signup_claim_matches` |

## 4. Zitadel Facts Against the Needs

| Need | Zitadel (documentation) | Result |
| :--- | :--- | :--- |
| N1 | Web keys default to RSA with SHA-256 (RS256). Web keys also support RS384, RS512, ES256, ES384, ES512, and Ed25519. | Compatible while the active web key is RS256 or ES256. A setup step must say: do not activate another algorithm. |
| N2 | The token endpoint accepts `client_secret_basic`, `client_secret_post`, `private_key_jwt`, and `none`. | Compatible when the application uses the POST method (setup step). |
| N3 | Endpoints are at the instance domain (`${CUSTOM_DOMAIN}/.well-known/openid-configuration`); no path. | Compatible. |
| N4 | `offline_access` gives a refresh token in the code flow. The application setting that must be on: not stated (the console has grant type options). `scope` in the token response: not stated. | Setup step; measure. |
| N5 | `invalid_grant` is the general error for an invalid, expired, or revoked refresh token. The result after deactivation, lock, or deletion of the person: **not stated**. | **Unknown: measure first (Z3).** |
| N6 | `prompt=login` ("user must reauthenticate") and `max_age` are supported; `auth_time` is in the ID token. Whether a re-authentication updates `auth_time`: not stated. | Probably compatible; measure the value for `reauth_max_age`. |
| N7 | Not stated. | Measure the value for `reauth_session`. |
| N8 | On by default; the application registers a back-channel logout URI. Documented event: the user signs out (end-session). Other events (administrator termination, deactivation, lock, deletion): not stated. The logout token has `sub` and `sid`, lifetime 15 minutes; delivery is asynchronous with up to 3 attempts in 5 minutes. | Compatible: the Claire `iat` window is 5 minutes plus 60 seconds. Measure the events. |
| N9 | `/oidc/v1/end_session` with `id_token_hint`, `client_id`, `post_logout_redirect_uri` (must be registered in the console). | Compatible (setup step). |
| N10 | The roles claim `urn:zitadel:iam:org:project:roles` is a list that holds an object keyed by role key (values map organization ID to domain). No built-in flat list of roles or groups. | **Not compatible** (Z1). |

## 5. Zitadel-Specific Points

| ID | Point | Options |
| :--- | :--- | :--- |
| Z1 | The Claire claim filter cannot read the Zitadel roles claim. | (a) Gate in Zitadel: project setting "Check Role Assignment on Authentication" (only users with at least one role in the project can sign in) and "Check for Project on Authentication"; then a trusted entry with no Claire filter (Claire shows the warning of XM13, which is then expected). This gate also applies at each sign-in, which is the point of `EXTERNAL_IDP_LOGIN_COMPLETION_DESIGN.md` §8.3 that is not decided, on the IdP side. (b) The organization scope `urn:zitadel:iam:org:id:{id}` in the `scopes` of the IdP entry (the Claire entry check accepts it: it refuses only spaces) limits sign-in to one Zitadel organization. (c) An action that adds a flat claim, for example `groups`: Actions v1 (JavaScript in Zitadel) are still in the documentation, with no stated deprecation; Actions v2 call an HTTP endpoint that the operator must host. (d) A Claire change: a filter that reads the keys of an object claim (an explicit entry setting, by owner principle OP3). Options (a) and (b) need no Claire change. |
| Z2 | Default refresh token lifetimes: idle 30 days, **absolute 90 days** (`DefaultRefreshTokenExpiration: 2160h`), instance settings that an administrator can change. Whether the absolute lifetime counts from the first authentication or from each refresh: not stated. If it counts from the authentication, an account with no IdP sign-in for 90 days (API or MCP use only) gets `invalid_grant`; by OP1 Claire suspends it, and the suspension deletes its OAuth tokens. Each IdP sign-in stores a new grant and starts the 90 days again; a person who uses the web interface signs in at least each 12 hours (XA5). | (a) Set a long "Refresh Token Expiration" in the Zitadel instance (allowed range: not stated). (b) A Claire change for an owner decision: an explicit entry setting for the grant lifetime, and a notice that asks the person to sign in through the IdP before the end. Measure first. |
| Z3 | The guarantee of XD3 depends on the refresh result after deactivation, lock, and deletion (N5). A lock after failed passwords can also give `invalid_grant`; by OP1 that suspends the Claire account, and the person returns by a sign-in after the unlock (acceptable by OP1). | Measure. If deactivation does not make the refresh fail, Zitadel cannot give the XD3 guarantee through the status check, and another signal is necessary (for example an Actions v2 event to Claire, which is a new design). |
| Z4 | Back-channel logout events other than the user sign-out are not stated. | Measure (as in `EXTERNAL_IDP_LOGIN_COMPLETION_DESIGN.md` §5.1). |
| Z5 | An administrator can activate a web key with an algorithm that Claire refuses (ES384, ES512, Ed25519). | Setup step; the `/admin/idp` check already shows the accepted algorithms. |

## 6. Zitadel Cloud Free

| ID | Point | Fact (source) |
| :--- | :--- | :--- |
| C1 | **Activity counting.** A user is active on a day after a login, **a token refresh**, or a service user authentication; each user counts once per day; billing is the sum of daily active users over a month. The free plan shows "100 Daily Active Users"; the Pro plan says "25'000 Daily Active Users per month". The Claire status check refreshes each grant every 15 minutes, so **each account created through the IdP is active every day**, also when the person does not use Claire. If the free limit is per day, the limit is near 100 such accounts (other applications and service users of the instance count too). If it is a monthly sum, as the Pro wording is, the limit is near 3 accounts. Behavior over the limit: not stated. If Zitadel answered a refresh over the limit with `invalid_grant`, OP1 would suspend every account of that IdP. | pricing page, DAU help page (2026-04-30) |
| C2 | One instance, one administrator, 3 external identity providers, 5,000 management API requests (Claire does not use the management API). No custom domain on the free plan: the issuer is the Zitadel Cloud domain. No SLA; community support only. | pricing and pricing detail pages, support description |
| C3 | The terms say that a free plan ends automatically after 30 days without any daily active user, and that Zitadel can delete all data at termination (the published sentence is garbled; dated 2023-11-15). While Claire has accounts created through the IdP, its refreshes keep the instance active. If the instance ends, the Claire status check gets discovery or network errors, which change no account (by design an IdP outage does not suspend), so those accounts keep working with no IdP control until the administrator acts. | terms of service |
| C4 | Development and tests cannot use Zitadel Cloud: no test calls a public server (`PRINCIPLES.md` A2), and Zitadel Cloud cannot reach a development Claire for back-channel logout. A measurement needs a self-hosted Zitadel in any case. | — |
| C5 | Identity data is processed by a third party in the selected region (EU, US, Switzerland, Australia). | pricing page |

## 7. Zitadel Community (Self-Hosted)

| ID | Point | Fact (source) |
| :--- | :--- | :--- |
| S1 | License: the core is AGPL-3.0 (from v3); the login application is MIT. The license FAQ: unmodified distributions are "generally permissible", and communication through HTTP-based APIs "likely" indicates separate applications. Claire talks to an unmodified Zitadel only through OIDC, so Claire is a separate application. The repository rule for copyleft projects applies: use the documentation, never copy source. | root `LICENSE`, `apps/login/LICENSE`, license FAQ (2025-08-29) |
| S2 | Current release v4.20.6 (2026-11-25). Requirements: PostgreSQL 14 to 18 (no CockroachDB), the Zitadel API (Go) and the Zitadel Login (Next.js) containers, a reverse proxy with HTTP/2 upstream (h2c or h2), `ExternalDomain`, port, and TLS mode that match the public address exactly (else "Instance not found"), a 32-character master key that cannot change, `ZITADEL_FIRSTINSTANCE_*` variables applied at the first start only. About 512 MB of memory and less than one CPU core. | releases, self-hosting requirements, production, Compose pages |
| S3 | Placement: its own host name (for example `id.<site>`) with its own proxy rules, not under the Claire edge routes. The Claire server must reach the issuer host name (see the network facts of `EXTERNAL_IDP_LOGIN_COMPLETION_DESIGN.md` §5.1). | — |
| S4 | Operations: frequent releases, PostgreSQL backups, custody of the master key. The work is similar to Keycloak or Authentik. | — |
| S5 | Token lifetimes are instance settings, so the operator controls Z2. | `cmd/defaults.yaml` |

## 8. Comparison

| Item | Zitadel Community | Zitadel Cloud Free | Keycloak, Authentik (measured) |
| :--- | :--- | :--- | :--- |
| XD3 guarantee (refresh fails after removal) | Not stated: measure | Not stated: measure (on a self-hosted copy) | Measured: yes |
| Accounts created through the IdP | No limit from the IdP | About 100 or about 3 (C1) | No limit from the IdP |
| Claim filter of Claire | Not usable; gate in Zitadel (Z1) | Same | Usable (`groups`) |
| Absolute grant lifetime | 90 days by default; operator can change | Same setting (instance) | No maximum by default |
| Custom domain, SLA | Operator's own | No, no | Operator's own |
| Operations work | Yes | No | Yes |
| Development tests | Possible (Docker) | Not possible (C4) | Done (`tests/idp_stack.py`) |

## 9. Proposed Next Steps (Owner Decisions Needed)

1. Decide if Zitadel is a target IdP, and in which form.
2. If yes: a measurement unit on the pattern of XI7: add self-hosted Zitadel v4.20.6 (PostgreSQL, API, Login) to `tests/idp_stack.py`, and record in `EXTERNAL_IDP_LOGIN_COMPLETION_DESIGN.md` §5.1: the ID token claims; the refresh result after deactivation, lock, deletion, reactivation, and the removal of the last project role with "Check Role Assignment on Authentication"; refresh token rotation and reuse; where the absolute lifetime counts from (with a short instance setting); `prompt=login` with `max_age` values 0 and 1, `auth_time`, and `sid` at a re-authentication (values for `reauth_max_age` and `reauth_session`); back-channel logout events; end-session behavior; `offline_access` in the discovery document and the `scope` of the token response.
3. From the measurement: the setup steps for Zitadel in `ACCOUNTS.md` §10, or the Claire changes of Z1 (d) and Z2 (b) for owner decisions.
4. Zitadel Cloud Free only after Zitadel confirms C1: that a refresh counts, whether the free limit is per day or a monthly sum, and what a request over the limit gets.
5. Choose the final issuer host before the first account is created through Zitadel: Claire finds a person by `(iss, sub)`, so a later move between Cloud and self-hosting, or to another domain, makes every link an orphan.

## 10. Sources (read 2026-11-29)

- Back-channel logout: https://zitadel.com/docs/guides/integrate/back-channel-logout
- Claims: https://zitadel.com/docs/apis/openidoauth/claims
- Scopes: https://zitadel.com/docs/apis/openidoauth/scopes
- Endpoints: https://zitadel.com/docs/apis/openidoauth/endpoints
- Client authentication methods: https://zitadel.com/docs/apis/openidoauth/authn-methods
- Web keys: https://zitadel.com/docs/guides/integrate/login/oidc/webkeys
- Default settings (console): https://zitadel.com/docs/guides/manage/console/default-settings
- Defaults: https://github.com/zitadel/zitadel/blob/main/cmd/defaults.yaml
- Projects (role checks): https://zitadel.com/docs/guides/manage/console/projects
- Actions v2: https://zitadel.com/docs/concepts/features/actions_v2
- Releases: https://github.com/zitadel/zitadel/releases
- Licenses: https://github.com/zitadel/zitadel/blob/main/LICENSE, https://github.com/zitadel/zitadel/blob/main/apps/login/LICENSE, https://help.zitadel.com/zitadel-licensing-faqs
- Self-hosting: https://zitadel.com/docs/self-hosting/manage/requirements, https://zitadel.com/docs/self-hosting/manage/production, https://zitadel.com/docs/self-hosting/deploy/compose
- Cloud: https://zitadel.com/pricing, https://zitadel.com/pricing/detail, https://help.zitadel.com/how-is-daily-active-users-calculated, https://zitadel.com/docs/legal/terms-of-service, https://zitadel.com/docs/legal/service-description/support-services
