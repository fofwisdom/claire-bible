# External IdP Login (Keycloak, Authentik): Verified State and Completion Design

- **Document Identifier**: `DESIGN-EXTERNAL-IDP-20261128`
- **Status**: Proposal (2026-11-28). Owner decisions XD1 to XD4 (Section 8) are open. Units XI1 to XI6 (Section 9) need no owner decision.
- **Base commit**: `ca51365b`
- **Related Documents**:
  - [`ACCOUNTS.md`](../implementation/ACCOUNTS.md) §5.3, §8, §9, §10 (current behavior of accounts, step-up, auth.db, IdP login)
  - [`MULTI_ACCOUNT_NAMESPACE_AND_SINGLE_FQDN_DESIGN.md`](MULTI_ACCOUNT_NAMESPACE_AND_SINGLE_FQDN_DESIGN.md) §8.8, §12, §13.3, D9 (origin of the IdP rules; that design is retired and gets no more implementation)
  - [`ACCOUNT_IDP_AND_FEDIFY_SIDECAR_INTEGRATION_DESIGN.md`](ACCOUNT_IDP_AND_FEDIFY_SIDECAR_INTEGRATION_DESIGN.md) principle 5 (no external identity data in federation)
  - [`IMPLEMENTATION_STATUS.md`](../implementation/IMPLEMENTATION_STATUS.md) (known limit: the login policy card of `/admin/idp` is a prototype)
  - [`ENVIRONMENT_VARIABLES.md`](../implementation/ENVIRONMENT_VARIABLES.md) (`CLAIRE_OIDC_<ID>_CLIENT_SECRET`)

## 1. Goal

A person who has an account in the IdP of an organization (Keycloak or Authentik) can use a Claire account through that IdP: sign up, sign in, confirm identity again for sensitive changes, and lose access when the organization ends it.

This document records the state that the code has now (Sections 3 to 5), the defects and gaps (Section 6), the target (Section 7), the decisions that only the owner can make (Section 8), and the work units (Section 9).

## 2. Terms

| Term | Meaning | Code |
| :--- | :--- | :--- |
| IdP | An external OpenID Connect identity provider, for example Keycloak or Authentik. Claire is the relying party. | — |
| IdP entry | One IdP that the administrator configures in Claire. Its identifier appears in the callback path and in the secret variable name. | `IdpProviderMeta`, `data/auth/idp_providers.json` |
| External identity | The pair `(iss, sub)` from a verified ID token. Claire identifies a person at an IdP only by this pair. | `account_identities` in auth.db |
| Link | The record that binds one external identity to one Claire account. | `link_account_identity` |
| Claire OAuth server | The OAuth 2.1 server of Claire for API and MCP clients. It is a different function: there Claire is the authorization server, not the relying party. | `src/claire/api/oauth.py` |

Do not write "provider" alone for an IdP entry. In Claire, "provider" also means an LLM provider ([`PROVIDERS.md`](../implementation/PROVIDERS.md)).

## 3. Lineage of the Earlier Preparation

| When | What | Where |
| :--- | :--- | :--- |
| 2026-11-02 to 11-03 | IdP rules 1 to 8, invite-only signup (owner decision D9), auth.db tables | Retired multi-account design §12, §13.3 |
| 2026-11-04 | Phase P5: OIDC core, GitHub adapter, account link, invite signup with an IdP, `/admin/idp` | Commit `27965537` |
| 2026-11-09 to 11-10 | Reserved names `idp`, `oidc`, `openid`, `auth`; federation principle 5 (no IdP data in federation) | Commit `7bc536f`, sidecar design |
| 2026-11-05 to 11-22 | `/admin/idp` moved into the console shell; identities moved to `/account/security` | Console commits `cdc0f2a`, `ebddc155` |

The design rules that stay in force (from the retired design §12):

1. Claire identifies a person by `(iss, sub)` only. Claire never merges accounts by email.
2. One redirect URI per IdP entry: `https://{CLAIRE_FQDN}/auth/oidc/{id}/callback`.
3. IdP claims never set the USERNAME (rule 4).
4. IdP claims never make or promote the administrator (rule 6).
5. Claire stores `state`, `nonce`, and the PKCE `code_verifier` on the server for 10 minutes.
6. The client secret never goes into `idp_providers.json`.
7. Issuer, subject, and email never appear in federation documents (sidecar design principle 5).

## 4. Current State (Verified in Code)

### 4.1 Components

| File | Role |
| :--- | :--- |
| `src/claire/api/oidc.py` | `OidcClient`: discovery (24-hour cache), JWKS (1-hour cache, one forced refresh on unknown `kid`), authorization URL with PKCE S256 and `nonce`, token exchange with `client_secret_post`, ID token check (RS256 and ES256 P-256 only; `iss`, `aud`, `azp`, `exp`, `iat` with 60 s leeway, `nonce`, optional `hd` and `tid`). `GitHubAdapter`: OAuth 2.0 with `state` only. |
| `src/claire/api/accounts_routes/idp.py` | Routes of Section 4.2, the signup token, and the `/admin/idp` page. |
| `src/claire/store/auth_db.py` | `oidc_states`, `account_identities`, `load_idp_providers`, `save_idp_providers`, `redeem_invitation_atomic`. |
| `src/claire/api/accounts_routes/login.py` | `/login` shows one link per enabled IdP entry (`_enabled_idp_links_html`), and keeps the OAuth `tx` and the `/device` destination. |
| `src/bible/static/js/console_account.js` | `/account/security`: list, link, and unlink external identities. |
| `src/bible/static/js/console_admin.js` | `/admin/idp`: add, enable, allow signup, remove. The login policy card and the simulator are prototypes. |

### 4.2 Flows

| Flow | Route and access rule | Behavior now |
| :--- | :--- | :--- |
| Sign in | `GET /auth/oidc/{id}/start` (public, both modes) → IdP → `GET /auth/oidc/{id}/callback` | A linked `(iss, sub)` of an `active` account gets a new owner session with `authenticated_at = now`. An unlinked identity gets 403 "invitation needed". The flow keeps an OAuth `tx` or a `/device` destination. |
| Sign up | `GET /auth/oidc/{id}/start?invite={code}` (network mode only, IdP entry must allow signup) → callback → `GET`/`POST /invite/complete` | The callback checks the invitation only. It sends a 10-minute encrypted signup token in the URL. The form asks for the USERNAME and the display name. The final submit uses the invitation atomically, makes the account and its personal KB, and links the identity. The new account has no password. |
| Link | `POST /api/me/identities/oidc/{id}/start` (owner, step-up) → IdP → callback | Links the identity to the session account. A conflict with another account gives 409. |
| Unlink | `DELETE /api/me/identities/oidc/{id}?sub=` (owner, step-up) | Refuses to remove the last way to sign in (no password and one identity). |
| Administer | `GET /admin/idp`, `GET`/`PUT /api/admin/idp` (administrator) | `PUT` replaces the full list of IdP entries. |

### 4.3 Data

| Data | Place | Note |
| :--- | :--- | :--- |
| IdP entries | `data/auth/idp_providers.json` (0600, atomic write) | Fields: `id`, `type` (`oidc` or `github`), `display_name`, `client_id`, `enabled`, `allow_signup`, `issuer`, `scopes`, `hosted_domain`, `tenant_id`. |
| Client secret | Variable `CLAIRE_OIDC_<ID>_CLIENT_SECRET`, else file `/run/secrets/claire_oidc_<id>_client_secret` | Read on each request. A change of the variable needs a container restart. |
| Links | auth.db `account_identities (iss, sub) → account_id, provider_id, linked_at, last_login_at` | — |
| Exchange state | auth.db `oidc_states` (10 minutes, deleted on first use, expired rows pruned on each auth.db connection) | Cookie `claire_oidc_state` on path `/auth/oidc`, `SameSite=Lax`. |
| Signup token | AES-GCM with the master key, AAD `claire:signup_token`, in the query string of `/invite/complete` | Holds `invitation_id`, IdP entry, `iss`, `sub`, email, display name. |

### 4.4 Verification State

- `tests/test_oidc_core.py` and `tests/test_oidc_flow.py`: 25 tests pass on 2026-11-28. The core tests use `httpx.MockTransport`. The flow tests replace `OidcClient` methods with mocks.
- No browser E2E covers an IdP flow.
- No test or record shows a sign-in with a real Keycloak or Authentik.

## 5. Compatibility with Keycloak and Authentik

| Item | Keycloak 26.x | Authentik 2026.x | Claire now |
| :--- | :--- | :--- | :--- |
| Issuer | `https://{host}/realms/{realm}` | `https://{host}/application/o/{slug}/` (trailing slash, per-provider issuer mode) | Compatible. Claire removes a trailing slash before it compares. |
| ID token signature | RS256 by default | RS256 with a selected signing key. **Without a signing key, Authentik signs with HS256 and the client secret.** | RS256 and ES256 only. HS256 fails with "unsupported algorithm". |
| Client authentication | `client_secret_basic` and `client_secret_post` | Client ID and secret | `client_secret_post`. Compatible. |
| PKCE | S256 supported | Supported | Always sends S256. |
| `sub` | User UUID, stable | Depends on the subject mode of the provider. A username or email mode is mutable. | Claire trusts `sub` as stable. The IdP setup must use a stable subject mode. |
| `email_verified` | From the user flag | `false` by default since 2025.10 | Not used for decisions. |
| RP-initiated logout | `end_session_endpoint` | `/application/o/{slug}/end-session/` | Not used. |
| Back-channel logout | Supported (logout URL per client, "session required" option adds `sid`) | Preview since 2025.8 (logout URI with the back-channel method; `sid` when available) | Not supported. |

Claire must reach the token endpoint and the JWKS of the IdP at the issuer host that the browser also uses. If the IdP runs behind the same reverse proxy, the server needs a route to the public host name.

## 6. Findings

### 6.1 Defects (the code is wrong or does not agree with its design)

| ID | Severity | Finding | Evidence |
| :--- | :--- | :--- | :--- |
| XF1 | Medium | `PUT /api/admin/idp` does not call `require_recent_auth`. The retired design §8.5 and `ACCOUNTS.md` §5.3 say that an IdP setting change needs step-up. | `idp.py` `admin_idp_put` |
| XF2 | Medium | A purge does not delete the links of the account in auth.db. The person cannot sign up again with the same IdP account (409), and `(iss, sub)` stays after the purge. `account_passwords` also stays. | `admin.py` purge branch, `features.purge_account_features`, `accounts._clear_account_credentials` |
| XF3 | Low probability, high effect | In the IdP signup, the link is committed in auth.db before claire.db commits the account. If the claire.db commit fails, the link points to an account ID that was not kept. SQLite `AUTOINCREMENT` does not reserve an ID of a rolled-back insert, so the next account can get that ID and the old external identity then signs in to it. | `idp.py` `_create_account_and_link` |
| XF4 | High (function) | The invitation page `/invite/{code}` shows only the password form. No page links to `/auth/oidc/{id}/start?invite={code}`, so an IdP signup needs a hand-made URL. | `invites.py` `_render_invite_html` |
| XF5 | High (function) | An account without a password cannot do step-up 15 minutes after sign-in: `POST /api/auth/reauth` needs a password and returns 409 `password_not_set`. Such an account can change the USERNAME, link, unlink, or set a password only in the first 15 minutes after an IdP sign-in. The interface does not tell this. | `login.reauth_post`, `common.require_recent_auth` |
| XF6 | Medium | The callback answers a browser with raw JSON. The `detail` field contains the error text of the IdP. When the person cancels at the IdP (`error=access_denied`), Claire shows `invalid_callback_parameters`. | `idp.py` `oidc_callback` |
| XF7 | Medium | `PUT /api/admin/idp` does not check the input: the ID format (used in a URL path and a variable name), unique IDs, the `type`, the issuer scheme, and `scopes` (a string becomes a tuple of characters). A change of the issuer or the removal of an IdP entry with links makes those accounts unable to sign in, without a warning. | `idp.py` `admin_idp_put` |
| XF8 | Medium | An Authentik IdP entry without a signing key fails (HS256), and the error does not tell the cause. | `oidc.verify_id_token` |
| XF9 | Low | `email_verified` is read with `bool()`, so the string `"false"` becomes true. No decision reads it now. | `oidc.py` `verify_id_token` |
| XF10 | Low | Discovery does not compare the `issuer` of the document with the configured issuer (OpenID Connect Discovery 1.0 §4.3). | `oidc.get_discovery_doc` |
| XF11 | Low | The signup token is in the query string, so it goes into the browser history and access logs. It is valid for 10 minutes. | `idp.py` callback, `invite_complete_get` |
| XF12 | Low | A new `OidcClient` is made on each request, so the discovery cache is never used. Each sign-in reads discovery two times and the JWKS one time. | `idp.get_auth_client` |
| XF13 | Low | The redemption method is `oidc`. The design data model says `oidc:<provider_id>`. | `idp.py` `invite_complete_post` |

### 6.2 Gaps (not designed or not built)

| ID | Gap | Fact |
| :--- | :--- | :--- |
| XG1 | Provisioning | Signup is by invitation only (D9). Each member of the organization needs an invitation from Claire. The prototype card shows "approval" and "automatic" modes, but no API exists. |
| XG2 | End of access | A browser session lasts 7 days and renews when less than half remains (`validate_session_binding`). OAuth tokens last 30 days (access) and 1 year (refresh). When the organization disables a person at the IdP, Claire access continues. Only a Claire suspension stops it. |
| XG3 | Logout | A Claire logout does not end the IdP session. Claire has no back-channel logout endpoint. |
| XG4 | Secret management | The client secret comes only from a variable or a secret file. Other secrets of the server (`/admin/storage`, LLM keys, BYOK) are set in the console and encrypted with `SecretService`. |
| XG5 | Administration | The add form has no scopes field. An IdP entry cannot be edited. Nothing checks the discovery document before save. |
| XG6 | Verification | No E2E and no check with a real IdP (Section 4.4). |

## 7. Target

1. **One identity authority stays Claire.** An IdP proves who a person is. Claire decides if that person has an account, what the account can do, and if the account is active.
2. **A complete path in both IdPs.** Sign up (by the XD1 decision), sign in, step-up through the IdP, link, unlink, logout, and the end of access (by XD3), each verified with a real Keycloak and a real Authentik in development.
3. **No silent failure.** Each failure gives the person a localized page with a next step, and gives the administrator the cause in the log and in the `/admin/idp` check.
4. **The rules of Section 3 stay.** No merge by email, no USERNAME from claims, no administrator from claims, no IdP data in federation.

## 8. Owner Decisions (Open)

| ID | Question | Options | Recommendation |
| :--- | :--- | :--- | :--- |
| XD1 | How does a member of the IdP get a Claire account? | (A) Invitation only, as now (D9). (B) Per IdP entry, the administrator can trust the IdP for signup: at the first sign-in the person chooses a USERNAME, with no invitation. The administrator can limit this to one claim value (for example a Keycloak group or an Authentik group). (C) The first sign-in makes a request, and the administrator approves it. | (B), off by default for each IdP entry. An organization IdP already decides who is a member. Invitations stay for local accounts and for other IdPs. This changes D9 and rule §12-5 of the retired design for trusted IdP entries only. |
| XD2 | Where does the administrator set the client secret? | (A) Variable or secret file, as now. (B) A write-only field in `/admin/idp`, encrypted with `SecretService` in auth.db. On upgrade, Claire imports an existing variable or file value once. | (B). It agrees with `/admin/storage` and the LLM keys, and needs no restart. |
| XD3 | What ends Claire access when the IdP ends it? | (A) Nothing, as now; the administrator suspends the account. (B) Back-channel logout from the IdP ends the browser sessions that came from that IdP sign-in (by `sid`, or all sessions of the account for `sub` only). A Claire logout also ends the IdP session (RP-initiated logout). (C) (B), plus a fixed maximum age for sessions from an IdP sign-in and the revocation of the OAuth tokens of the account on a back-channel logout by `sub`. | (B). (C) only if the organization needs a firm end of API and MCP access. Note: Claire cannot see a person that the IdP disables without a logout event; a Claire suspension stays the one certain stop. |
| XD4 | Can an account that came from a trusted IdP also have a local password? | (A) Yes, as now. (B) No, while the account has a link to a trusted IdP entry. Then the IdP is the only way to sign in. | (B) together with XD1 (B). Otherwise a person that the organization disables can still sign in with a password. |

## 9. Work Units

Units XI1 to XI6 need no owner decision. They make the current function correct.

| Unit | Content | Finding |
| :--- | :--- | :--- |
| XI1 | `PUT /api/admin/idp`: step-up; check the ID (`^[a-z0-9][a-z0-9-]{0,31}$`, unique), `type`, issuer (`https`, `http` only in development), `scopes` (list of strings, `openid` required for `oidc`). A change of the issuer or the type, or the removal of an IdP entry that has links, needs an explicit confirmation that shows the number of linked accounts. | XF1, XF7 |
| XI2 | A purge deletes the links and the password of the account in auth.db. At start, Claire deletes the links of accounts that are already purged (a self-completing step, no operator action). | XF2 |
| XI3 | The signup commits the account in claire.db first, then writes the link. On a link conflict, Claire deletes the new account and its personal KB, and keeps the invitation count. Invariant: no link points to an ID that claire.db did not commit. One account-creation function serves the local and the IdP signup (the two copies in `invites.py` and `idp.py` are the same now). | XF3, XF13 |
| XI4 | Localized HTML pages for callback failures, with a next step. The IdP error text goes only to the log. `error=access_denied` returns to `/login` with a notice. A clear message for HS256 ("select a signing key in the IdP"). | XF6, XF8 |
| XI5 | `/invite/{code}` shows one button per enabled IdP entry that allows signup. The signup token moves from the query string to an HttpOnly cookie on path `/invite/complete`. | XF4, XF11 |
| XI6 | Step-up through the IdP: `POST /api/auth/reauth/oidc/{id}/start` sends `prompt=login` and `max_age=0`; the callback (purpose `reauth`) needs the same linked `(iss, sub)` and an `auth_time` after the start, then marks the session as authenticated. The step-up dialog offers the linked IdP entries. OIDC core: compare the discovery issuer, read `email_verified` only as a JSON boolean, keep one client per IdP entry (cache key: the entry content). | XF5, XF9, XF10, XF12 |
| XI7 | Real IdPs in development: Keycloak (`start-dev`) and Authentik containers on the development network, a setup record for each, and a Playwright E2E (through `scripts/e2e.sh`) for sign-in, link, invite signup, step-up, and unlink. No test calls a public server. | XG6 |
| XI8 | By XD1: trusted signup per IdP entry, the claim filter, and the USERNAME screen at the first sign-in. | XG1 |
| XI9 | By XD2: write-only secret field, encrypted storage, one-time import of the variable or file value. | XG4 |
| XI10 | By XD3: record the IdP entry, `sid`, and `sub` with each session from an IdP sign-in (claire.db schema change); `POST /auth/oidc/{id}/backchannel-logout` (logout token check: signature, `iss`, `aud`, `iat`, `events`, no `nonce`, `jti` used once); RP-initiated logout from `/logout`. | XG2, XG3 |
| XI11 | By XD4: no local password for accounts linked to a trusted IdP entry. | XG2 |
| XI12 | `/admin/idp`: edit an IdP entry, scopes field, a "check" action that reads discovery and the JWKS and shows the result; remove the prototype cards that the decisions replace. Update `ACCOUNTS.md` §10 and write the Keycloak and Authentik setup steps in `docs/implementation/` after the verification of XI7. | XG5 |

Order: XI1 to XI6, then XI7 (the real-IdP check shows the remaining differences before new functions), then XI8 to XI12 by the decisions.

## 10. Rejected Alternatives

| Alternative | Reason |
| :--- | :--- |
| Merge an IdP identity with an account by the same email | An email can change owner, and Authentik sends `email_verified: false` by default. Rule 1 of Section 3. |
| USERNAME from `preferred_username` | The USERNAME is a public, long-lived name chosen by the person. Rule 3. |
| Administrator role from an IdP group | One administrator per server, set only in Claire. Rule 4. |
| Sign-in by headers from a reverse proxy (forward authentication) | It makes a second identity path outside the session, OAuth, and step-up rules (sidecar design principle FK2). |
| SAML and SCIM | Non-goals in [`GOALS.md`](../GOALS.md). Keycloak and Authentik both give OIDC. |
| HS256 ID tokens | They need the client secret as a verification key and publish no JWKS. Both IdPs can sign with RS256. |
