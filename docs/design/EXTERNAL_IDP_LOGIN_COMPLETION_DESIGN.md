# External IdP Login (Keycloak, Authentik): Verified State and Completion Design

- **Document Identifier**: `DESIGN-EXTERNAL-IDP-20261128`
- **Status**: Ready for implementation (2026-11-28). Owner decisions XD1 to XD4 are locked (Section 8). Section 12 is the implementation specification. The measurements of XI7 differ from assumptions of XA6 and XA13 (Section 5.2); the owner gave principles on 2026-11-29 and Section 8.2 has the decisions. Implemented work units: XI1 to XI14 (XI2 with the auth.db version 8 schema of Section 12.1; XI7 is the development stack, the measured facts of Section 5.1, and `tests/test_idp_docker.py`). Sections 4 to 6 describe the code at the base commit, and Section 11 shows the flows after the work units; [`ACCOUNTS.md`](../implementation/ACCOUNTS.md) §10 describes the code now.
- **Updated By**: [`BUILTIN_MCP_OAUTH21_AND_RAUTHY_RETIREMENT_DESIGN.md`](BUILTIN_MCP_OAUTH21_AND_RAUTHY_RETIREMENT_DESIGN.md) (`BO5`, 2026-12-01) removes `GitHubAdapter` (`type="github"`) and Google `hosted_domain` (`hd`), keeping pure standard OIDC (`type="oidc"`) and `tenant_id` (`tid`).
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

### 5.1 Measured Facts with Real IdPs (XI7, 2026-11-29)

Source: `tests/test_idp_stack_selfcheck.py` (32 tests, gated by `CB_IDP_TEST=1`) on the development stack `tests/idp_stack.py`. Pins: Keycloak `quay.io/keycloak/keycloak:26.8.2`, Authentik `ghcr.io/goauthentik/server:2026.8.7` with `postgres:16-alpine` (the official compose file of that release has no Redis). Each row is asserted by a test, so a later release that changes a fact fails the test.

| Fact | Keycloak 26.8.2 | Authentik 2026.8.7 |
| :--- | :--- | :--- |
| ID token | RS256, `typ: JWT`, `kid`. Claims: `acr at_hash aud auth_time azp email email_verified exp family_name given_name groups iat iss jti name nonce preferred_username sid sub typ` | RS256 with the signing key set. Claims: `acr amr aud auth_time email email_verified exp given_name groups iat iss jti name nickname nonce preferred_username sid sub`. No `azp` |
| `sid`, `auth_time` | Both present | Both present |
| `email_verified` | JSON `true` (user flag) | JSON `false` (default email scope mapping) |
| `groups` (Group Membership mapper or scope) | alice `["claire-users"]`; a user in no group has **no `groups` claim** | alice `["claire-users"]`; a user in no group has `[]` |
| `sub` | User UUID | 64 hexadecimal characters (subject mode `hashed_user_id`) |
| Token lengths (characters) | ID token 1139, refresh token 708 (JWT), access token 1337 | ID token 1632, refresh token 128 (opaque), access token 1779 |
| Refresh token | Given with `offline_access` (`typ: Offline`) **and also without it** (`typ: Refresh`, bound to the browser session). Only the `scope` of the token response shows an offline grant | Given only with `offline_access` |
| Refresh | New refresh token text; **the old one still works** (no rotation enforced by default). New ID token with the same `sub`, `sid`, `auth_time`, no `nonce` | New refresh token; **the old one is refused at once** (`invalid_grant`). New ID token as Keycloak |
| Life of the offline grant | 30 days idle; each refresh starts it again; no maximum by default | 30 days; each refresh gives 30 days again |
| First authorization with `offline_access` and no browser session at the IdP | **Keycloak keeps only the offline session, no browser session**: the next authorization asks for the password again, and a user logout or an administrator sign-out sends no logout token. Only the removal of the offline session sends one | A browser session exists |
| `prompt=login` | Asks each time; new `auth_time`; same `sid` | **Obeyed one time only in a browser session** |
| `max_age=0` | Asks each time | **Ignored**, also with `prompt=login` |
| `prompt=login&max_age=1` | Asks each time | Asks each time |
| Re-authentication | `sid` stays | **New `sid`, and a logout token for the old `sid`** |
| Disable the person, then refresh | `400 invalid_grant` ("User disabled") | `400 invalid_grant` |
| Logout token at disable | **None** | One with `sub` and `sid` for each valid access token of the session; none when all are expired |
| Delete the person, then refresh | `400 invalid_grant` | `400 invalid_grant` |
| Logout token at delete | **None** | As at disable |
| Enable again after disable | **The old offline token works again** | The old token is gone; a new sign-in is necessary (same `sub`) |
| Logout token | `alg: RS256`, `typ: logout+jwt`. Claims `iss aud iat exp jti sub sid events typ`; `exp - iat = 120` | Same header. Claims `iss aud iat exp jti sub sid events`; `exp - iat = 3600` |
| Logout token with `sid` | With the client option "session required"; without the option the tokens have `sub` only | Always (`sub` and `sid`) |
| Events that send a logout token | User logout at the end-session endpoint, administrator logout of one session, administrator logout of all sessions, removal of the offline session. Not: disable, delete, session expiry | User logout, administrator logout (one token for each valid access token: several tokens with one `sid`), re-authentication, disable, delete. Not: session expiry |
| Offline token after a user logout or the logout of one session | Valid | Valid |
| Offline token after the administrator logout of **all** sessions of the user | **`400 invalid_grant` ("Stale token")** | Valid |
| End-session with `id_token_hint`, `post_logout_redirect_uri`, `client_id` | Redirect with no confirmation page; the browser session ends. Without `id_token_hint`: a confirmation page | Redirect with no confirmation page, and a logout token is sent, but **the browser session at Authentik stays**. Without `id_token_hint`: HTTP 400 |
| Discovery | Issuer without a trailing slash; `end_session_endpoint`; `backchannel_logout_supported` and `backchannel_logout_session_supported` true; 13 signing algorithms (also HS256); `offline_access` listed | Issuer with a trailing slash; the same three; `["RS256"]`; `offline_access` listed |
| Authentik without a signing key | — | Discovery lists `["HS256"]`, the JWKS is empty, the ID token and the logout token use HS256 |
| Back-channel request | `POST`, `application/x-www-form-urlencoded`, field `logout_token`, `Host` = host and port of the configured logout URL | Same |

Network facts of the development stack (Docker Engine 29 in WSL2): `host.docker.internal` is the address of `docker0` in a container, and **a listener on `127.0.0.1` only is not reachable from a container**. The relying party must listen on `0.0.0.0` or the gateway address, or use `idp_stack.forward_gateway_port`. The text of Section 12.6 on this point is not correct. Measured with the Claire server (`tests/test_idp_docker.py`): Claire answers only to its public host name (another `Host` gets HTTP 421), and a development public URL must be an IPv4 address or a `.test` name. Thus the public origin for the browser and the containers is `http://<gateway IPv4>:<port>`, and the three URLs in the IdP come from `GET /api/admin/idp`; a back-channel logout URL with `host.docker.internal` does not arrive. Keycloak sends the logout token before it completes the administrator action, so the result of a check at that moment depends on timing (XA6: the check waits 2 seconds; the scheduler is the guarantee).

### 5.2 Differences from the Assumptions of the Design (Decided in Section 8.2)

The implementation stopped before unit XI13 because these measured facts differ from the assumptions of XA6, XA13, and Section 12.3. The owner gave principles on 2026-11-29, and Section 8.2 has the decision for each point.

| ID | Fact | Assumption that it breaks | Effect |
| :--- | :--- | :--- | :--- |
| XM1 | Keycloak: an authorization with `offline_access` and no browser session before leaves no browser session | XA13 and XA14 (Claire asks for `offline_access`), XA6, XA8 | No single sign-on at the next sign-in, and no logout token for a user logout or an administrator sign-out. The back-channel logout of XD3 has no effect for Keycloak sign-ins that ask for `offline_access` |
| XM2 | Keycloak: the administrator logout of all sessions of a user makes the offline token invalid | XA6 ("a logout is not a removal") with XA13 and XA15 | The status check suspends the account of a person who is active at the IdP. The person returns by a new sign-in (XA16) |
| XM3 | Authentik: a used refresh token is refused at once | XA13 ("refreshes it and stores the new refresh token") | A lost answer of one refresh, or two checks with the same token at the same time (the scheduler and the immediate check of XA6), give `invalid_grant` for an active person, and XA15 suspends the account |
| XM4 | Authentik: `max_age=0` is ignored and `prompt=login` works one time | Section 12.3 point 2 (`prompt=login` and `max_age=0`) | The step-up of XI6 fails at Authentik with `reauth_not_fresh`. `prompt=login&max_age=1` works for the two IdPs |
| XM5 | Authentik: a re-authentication gives a new `sid` and sends a logout token for the old `sid` | Section 12.3 with XA6 | The step-up at Authentik deletes the Claire session that started it (logout by `sid`) before the callback arrives |
| XM6 | Keycloak gives a refresh token also without `offline_access` | XA14 ("needs a refresh token in the token response") | The signup check must read the `scope` of the token response |
| XM7 | Authentik: the RP-initiated logout does not end the browser session at Authentik | XA8, XD3 ("a Claire logout also ends the IdP session") | The next authorization signs the person in again with no prompt |
| XM8 | Keycloak sends no logout token at disable or delete; Authentik sends none when all access tokens are expired | — (agrees with the reason of XA13) | The status check is the only certain signal |
| XM9 | Keycloak: after enable, the stored offline token works again | XA16 | No conflict: the return still needs a sign-in, because Claire suspended the account |
| XM11 | A logout token with `sid` ends only the sessions that Claire recorded with that `sid` (XA6). A session of the same identity with no recorded `sid` stays until its maximum age | XA6 | Review of XI10: the choice "also end the sessions with no recorded `sid` when the token has `sid` and `sub`" is open |
| XM12 | "Managed" (XD4) is found by the issuer of the origin link. Two IdP entries with one issuer, a trusted entry that is disabled, and a trusted `github` entry (no step-up through GitHub) give accounts that cannot sign in, or cannot do step-up after the first 15 minutes | XA1, XA11 | Review of XI11: the owner decides if two entries can have one issuer, and if `trusted_signup` is permitted for `github` |
| XM13 | A trusted signup with no claim filter on a public IdP or on GitHub lets each person of that IdP make an account | XD1, XA4 | The entry check permits it (XD1 says "no filter means every person"). A warning in `/admin/idp` is possible |
| XM10 | Text conflict in this document: the XD3 row and the Section 12.7 row say that a back-channel logout by `sub` revokes the OAuth tokens of the account; the revised XA6 says that a logout token does not revoke OAuth tokens | — | The code of XI10 follows the revised XA6 (`oauth_revoked` is always false) |

## 6. Findings

### 6.1 Defects (the code is wrong or does not agree with its design)

| ID | Severity | Finding | Evidence |
| :--- | :--- | :--- | :--- |
| XF1 | Medium | `PUT /api/admin/idp` does not call `require_recent_auth`. The retired design §8.5 and `ACCOUNTS.md` §5.3 say that an IdP setting change needs step-up. | `idp.py` `admin_idp_put` |
| XF2 | Medium | A purge does not delete the links of the account in auth.db. The person cannot sign up again with the same IdP account (409), and `(iss, sub)` stays after the purge. `account_passwords` also stays. | `admin.py` purge branch, `features.purge_account_features`, `accounts._clear_account_credentials` |
| XF3 | Low probability, high effect | In the IdP signup, the link is committed in auth.db before claire.db commits the account. If the claire.db commit fails, the link points to an account ID that was not kept. SQLite `AUTOINCREMENT` does not reserve an ID of a rolled-back insert, so the next account can get that ID and the old external identity then signs in to it. | `idp.py` `_create_account_and_link` |
| XF4 | High (function) | The invitation page `/invite/{code}` shows only the password form. No page links to `/auth/oidc/{id}/start?invite={code}`, so an IdP signup needs a hand-made URL. | `invites.py` `_render_invite_html` |
| XF5 | High (function) | An account without a password cannot do step-up 15 minutes after sign-in: `POST /api/auth/reauth` needs a password and returns 409 `password_not_set`. Such an account can change the USERNAME, link, unlink, or set a password only in the first 15 minutes after an IdP sign-in. The interface does not tell this. | `login.reauth_post`, `common.require_recent_auth` |
| XF6 | Medium | The callback answers a browser with raw JSON. The `detail` field contains the error text of the IdP. When the person cancels at the IdP (`error=access_denied`), Claire shows `invalid_callback_parameters`. `POST /invite/complete` also answers a form error (USERNAME, display name) with JSON, so the person loses the form. | `idp.py` `oidc_callback`, `invite_complete_post` |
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

## 8. Owner Decisions (Locked 2026-11-28)

| ID | Decision | Effect |
| :--- | :--- | :--- |
| XD1 | **B.** Per IdP entry, the administrator can trust the IdP for signup. At the first sign-in, the person chooses a USERNAME, with no invitation. The administrator can limit this to one claim value. Off by default. | Changes D9 and rule §12-5 of the retired design for trusted IdP entries only. Invitations stay for local accounts and for IdP entries that are not trusted. |
| XD2 | **B.** The administrator sets the client secret in a write-only field of `/admin/idp`. Claire encrypts it with `SecretService` in auth.db. On upgrade, Claire imports an existing variable or file value one time. | `CLAIRE_OIDC_<ID>_CLIENT_SECRET` and the `/run/secrets` file are read only by the one-time import. |
| XD3 | **C.** Back-channel logout from the IdP ends the Claire sessions of that IdP sign-in (by `sid`), or all sessions of the account (by `sub` only). A Claire logout also ends the IdP session (RP-initiated logout). Sessions from an IdP sign-in have a fixed maximum age. A logout from the IdP ends browser sessions only: it does not revoke the OAuth tokens of the account (reworded on 2026-11-29 by owner principle OP5; the first text revoked them for a logout by `sub`). | A Claire suspension stays the one certain stop for a person that the IdP disables without a logout event. **Owner refinement (2026-11-28):** the goal of XD3 is that an account created through an IdP stops every Claire service when the IdP removes or suspends the person. XA6 and XA13 to XA17 implement this goal. |
| XD4 | **B (no).** An account that came from a trusted IdP cannot have a local password while it has a link to that trusted IdP entry. | The IdP is the only way to sign in for such an account. |

### 8.1 Design Choices for the Decisions (XA)

The agent made these choices to make the decisions implementable. They are not owner decisions. The owner can change each one.

| ID | Choice | Reason |
| :--- | :--- | :--- |
| XA1 | **Accepted by the owner (2026-11-28).** Scope of XD4: "came from" means that an IdP signup through that IdP entry created the account (link flag `created_account = 1`). The rule applies while that IdP entry has `trusted_signup = true`. An account that `/setup` or a local signup made keeps its password, also when it links a trusted IdP entry later. | The question was about accounts that came from a trusted IdP. The administrator (made by `/setup`) must keep the password sign-in when the IdP is not available. |
| XA2 | XD4 applies at use time. Claire does not delete a password row that exists. Password sign-in, password step-up, and password change refuse it. | Reversible when the administrator turns off the trust. |
| XA3 | The owner of such an account cannot unlink its origin link (`409 identity_managed_by_idp`). | An unlink would end the IdP control and make the password usable again. |
| XA4 | Claim filter: `signup_claim` (a claim name, for example `groups`) and `signup_claim_values` (exact strings). It matches when the ID token claim (a string or a list of strings) contains one of the values. Claire reads it only from the ID token. No filter means every person that the IdP authenticates. The filter applies at signup only. | XD1 limits the signup. A check at each sign-in is not decided (Section 8.3). |
| XA5 | Fixed maximum age: 12 hours from the IdP sign-in (`IDP_SESSION_MAX_AGE_SECONDS = 43200`). The session does not renew past it. | Near the Keycloak default for the maximum SSO session (10 hours). After it, the person signs in through the IdP again, with no prompt while the IdP session is valid. |
| XA6 | **Revised after the owner refinement of XD3.** A logout token is a logout, not a removal. A logout token with `sid` deletes the Claire sessions recorded with that IdP entry and `sid`, and the sessions of the same identity at that entry that have no recorded `sid` (XM11). A logout token without `sid` deletes all Claire sessions that came from a sign-in through that IdP entry for that identity and its linked account. A logout token does not revoke OAuth tokens. For an account created through an IdP (link flag `created_account = 1`), each logout token also starts the status check of XA13 for that account at once. | A person who only signs out of the IdP keeps API and MCP access. A person whom the IdP removes or suspends loses every service by XA13 and XA15. Unit XI7 records which IdP events send `sid` and which send `sub` only. |
| XA7 | The IdP session record (`sid`, `sub`, ID token) is in auth.db (`idp_sessions`). Only the maximum age is in claire.db (`auth_sessions.max_expires_at`), because the session check reads only claire.db. | External identity data stays out of claire.db, graph bundles, and support bundles. |
| XA8 | RP-initiated logout sends `id_token_hint` (the stored ID token), `post_logout_redirect_uri = {origin}/login`, and `client_id`. An IdP entry without `end_session_endpoint` (GitHub) uses the normal logout. | `id_token_hint` lets Keycloak end the session without a confirmation page. |
| XA9 | One signup route for the invitation path and the trusted path: `GET`, `HEAD`, `POST /auth/oidc/signup`. The signup token moves to the HttpOnly cookie `claire_oidc_signup` (path `/auth/oidc/signup`, 10 minutes, `SameSite=Lax`). `/invite/complete` is removed with no alias. | "invite" is a wrong name for a signup with no invitation. Claire has no external API consumers. |
| XA10 | The import of XD2 runs at start one time (auth.db `meta` key `idp_secret_import_done`). For each IdP entry with no stored secret, it reads the variable, else the file, encrypts the value, and stores it. After the import, Claire never reads them. While the variable is still present, Claire logs one warning at each start. | One-time import, as XD2 says. A cleared secret does not come back at the next restart. |
| XA11 | Step-up through the IdP works only for `type = oidc` IdP entries. | GitHub has no `prompt=login`, `max_age`, or `auth_time`. |
| XA12 | The signup trace (`/api/admin/accounts/signup-trace`) shows a trusted signup with origin `idp` and the IdP entry ID (from the link with `created_account = 1`), method `oidc`. | Today such an account would show origin `direct`. |
| XA13 | Status check at the IdP (the guarantee). For each account created through an IdP, Claire keeps the refresh token of the latest IdP sign-in, requested with the scope `offline_access`, encrypted in auth.db (`idp_account_grants`). A scheduler in the API process (beside the account backup scheduler) refreshes it every 15 minutes (`IDP_ACCOUNT_CHECK_INTERVAL_SECONDS = 900`) and stores the new refresh token. Result `invalid_grant` means that the IdP does not accept the person now (removed, suspended, or the grant revoked): XA15, at once (OP1, XM2, XM3). One check runs at a time for one account, and Claire stores the new refresh token first (XM3). The check uses the client of the IdP entry that got the grant (two entries can serve one issuer, XM12). Another failure (network, timeout, HTTP 5xx, `invalid_client`) changes no account: `/admin/idp` shows it with its time, and the next run tries again. For a `github` IdP entry, the check is `GET https://api.github.com/user` with the stored access token, and HTTP 401 has the meaning of `invalid_grant`. The grant belongs to the origin link: the unlink of that link deletes the grant. | A push event alone is not sufficient: an IdP does not always send a logout token when an administrator disables or deletes a person. A refresh with an offline grant is standard OAuth, works the same for Keycloak and Authentik, and needs no administrator credentials of the IdP in Claire. Longest delay: 15 minutes, or at once when a logout token arrives (XA6). |
| XA14 | Every IdP signup of a `type = oidc` IdP entry needs an offline grant: a refresh token in the token response, with `offline_access` in the `scope` of the response (XM6). Without it, Claire refuses the signup with a page that tells the administrator to allow offline access in the IdP. When the response has no `scope`, the scopes of the request count (RFC 6749 Section 5.1). An entry with `allow_signup` and no `offline_access` in `scopes` gets a warning in `/admin/idp` (Section 8.2: a warning, not a refusal). Each later IdP sign-in of such an account replaces the stored grant. Consequence (found at implementation): an OpenID Connect IdP that does not use the scope `offline_access` (Google uses the parameter `access_type=offline`) cannot serve signups; sign-in and link through it still work. | An account that Claire cannot check would break the goal of XD3. |
| XA15 | Action on `invalid_grant` (or GitHub 401) for an `active` account created through that IdP entry: `AccountStore.suspend` (it deletes the sessions, OAuth tokens, codes, and pending authorization requests; sign-in, API, MCP, Telegram bot, backups, notifications, and the federation actor stop because each needs an `active` account). Claire records `suspended_by_idp_at` in `idp_account_grants` and the audit action `account.suspend_idp` (detail: `provider`). An account in another status is not changed. | The existing suspension already stops every service and is reversible. A purge stays a decision of the administrator. |
| XA16 | Return: when that IdP identity signs in again with success and Claire suspended the account by XA15, Claire resumes the account (audit action `account.resume_idp`), stores the new grant, and signs the person in. An account that the administrator suspended stays suspended; the sign-in gets the 403 page. A person whom the IdP deleted and created again has a new `sub`, so the old account does not come back. Added at implementation: a return through a `type = oidc` entry needs a new offline grant, else the page of XA14 (the next check would suspend the account again). When the administrator suspends an account that XA15 suspended, or resumes it, the mark `suspended_by_idp_at` goes away: the suspension is then a suspension of the administrator. | The successful sign-in is the proof that the IdP accepts the person again. |
| XA17 | Accounts created through an IdP before this change have no grant. At upgrade (one time for one auth.db), Claire deletes their browser sessions, so the next sign-in through the IdP stores a grant. `/admin/idp` lists the accounts created through an IdP that have no grant, as accounts outside the check. | Their OAuth tokens stay until the next sign-in or an administrator action; the list makes this visible. |

### 8.2 Owner Principles and the Decisions for XM1 to XM13 (2026-11-29)

The measurements of XI7 (Section 5.1) broke assumptions of the design (Section 5.2). The owner gave principles, and the agent decides each open point from them.

| ID | Principle of the owner |
| :--- | :--- |
| OP1 | An ambiguous signal of the IdP: stop the removed person first. Claire suspends at once. A wrong suspension is acceptable: the person returns by a new sign-in through the IdP (XA16). |
| OP2 | When one IdP cannot give two functions together, the guarantee "removal at the IdP stops every Claire service" comes before single sign-on and logout delivery. Claire gives those where they work, and the documents tell the limit. |
| OP3 | IdP products that behave differently: an explicit setting of the IdP entry. No product detection, and not one fixed behavior for all. |
| OP4 | The administrator gives the value of such a setting; it has no default. The setup steps give the recommended values. A stored entry gets the value of the behavior before the upgrade. |
| OP5 | A logout from the IdP ends browser sessions only; OAuth and MCP tokens stay. When it is not certain which sessions a logout names, Claire ends them. |
| OP6 | A dangerous configuration, or one that locks accounts out: Claire permits it and shows a warning. It does not refuse the save. |
| OP7 | Claire never delays or ignores a security signal (a logout token) to help one IdP. It solves the problem another way, or it does not give the function for that IdP. |
| OP8 | The agent can change the XA choices, Section 12, and the wording of XD1 to XD4 when the change serves the purpose of the decision. It implements, then reports. |

| Point | Decision | From |
| :--- | :--- | :--- |
| XM1 | Claire asks for the scopes of the IdP entry at each authorization, with `offline_access` when the administrator put it there (XA14). No second authorization request. With Keycloak, a sign-in that asks for `offline_access` and had no browser session before leaves no browser session: no single sign-on at the next sign-in, and no logout token for a user logout. The setup steps tell this limit. The status check (XA13) and the maximum age (XA5) are the guarantees. | OP2 |
| XM2 | `invalid_grant` suspends at once, also when the cause is the Keycloak action "sign out all sessions". The person returns by a new sign-in (XA16). The setup steps tell the administrator of the IdP. | OP1 |
| XM3 | `invalid_grant` suspends at once. Two things lower the wrong suspensions and delay nothing: one check at a time for one account (the scheduler and the check after a logout token never use one refresh token together), and Claire stores the new refresh token before each other step. A lost answer of the IdP can still suspend an active person; the person returns by a new sign-in. | OP1 |
| XM4 | New entry setting `reauth_max_age` (integer 0 to 300, seconds): the `max_age` of the step-up request. `prompt=login` goes with it always. Claire checks `auth_time` in each case. Recommended: 0 for Keycloak, 1 for Authentik. | OP3, OP4 |
| XM5 | New entry setting `reauth_session` (`same` or `new`). `same`: the step-up marks the browser session that started it (Keycloak keeps the `sid`). `new`: the IdP makes a new IdP session at a re-authentication and sends a logout token for the old one (Authentik); Claire applies that logout token at once, and the step-up callback makes a new owner session from the fresh authentication, as a sign-in does. The callback is bound to the account of the state and to the state cookie of the browser that started. | OP3, OP4, OP7 |
| XM6 | A signup has an offline grant when the token response has a refresh token and its `scope` has `offline_access` (when the response has no `scope`, the scopes of the request count). | fact |
| XM7 | No setting in Claire can end the Authentik browser session at an RP-initiated logout. The setup steps tell it. | OP2 |
| XM8, XM9 | No change. | — |
| XM10 | A logout token does not revoke OAuth tokens (the XD3 text is reworded). The audit detail `oauth_revoked` is always false. When the status check that the logout token started suspends the account, the audit record `account.suspend_idp` has the trigger `logout_token` (changed at the review of XI13: the logout record is written with the session end, and the check runs after the answer to the IdP). | OP5, OP7, OP8 |
| XM11 | A logout token with `sid` and `sub` also ends the sessions of that identity at this IdP entry that have no recorded `sid`. | OP5 |
| XM12 | Two IdP entries with one issuer, a trusted entry that is off, and a trusted `github` entry are permitted. `GET /api/admin/idp` gives warnings for each entry, and `/admin/idp` shows them. | OP6 |
| XM13 | A trusted signup with no claim filter is permitted, with a warning. | OP6 |
| Scope rule of Section 12.4 | A signup entry of type `oidc` with no `offline_access` in `scopes` is permitted with a warning (it was `400 invalid_scopes`). The signup itself still needs the offline grant (XA14), so such an entry makes no account. Stored entries of before stay valid. | OP6 |

### 8.3 Not Decided (Out of Scope Until the Owner Decides)

- A claim check at each sign-in (a person removed from the IdP group, but still active in the IdP, still signs in; XA13 does not see a group change).
- A setting for the maximum age per IdP entry (XA5 uses one constant).
- SAML and SCIM stay non-goals.

## 9. Work Units

Order: XI1 to XI6, then XI7 (real IdPs show the remaining differences before the new functions), then XI8 to XI13. Each unit lists its findings and decisions.

| Unit | Content | Covers |
| :--- | :--- | :--- |
| XI1 | `PUT /api/admin/idp`: step-up; input check (Section 12.4; the `trusted_signup` and `signup_claim` rules come with XI8, the `offline_access` rule with XI13); a change of `issuer` or `type`, or the removal of an IdP entry that has links, needs `confirm_orphans: true` in the body, else `409 idp_entry_has_links` with the number of linked accounts. A link belongs to the IdP entry that serves its issuer, because a sign-in finds a link by `(iss, sub)`. | XF1, XF7 |
| XI2 | A purge deletes the account rows of `account_identities`, `account_passwords`, `idp_sessions`, and `idp_account_grants` (new function in `auth_db`, called from the purge branch of `admin.py`). At start, Claire deletes the links of accounts with status `purged` (self-completing, no operator action). | XF2 |
| XI3 | One account-creation function for the local and the IdP signup (the two copies in `invites.py` and `idp.py`). The IdP signup commits the account in claire.db first, then writes the link. On a link conflict, it deletes the new account row and its personal KB row, and the invitation count goes back (existing compensation of `redeem_invitation_atomic`). Invariant: no link points to an ID that claire.db did not commit. The redemption method becomes `oidc:<entry id>`. | XF3, XF13 |
| XI4 | Localized HTML pages for each callback failure, with a next step (back to `/login` or to the invitation). The IdP error text goes only to the log. `error=access_denied` returns to `/login` with a notice. HS256 gives the message "select a signing key in the IdP". `/auth/oidc/signup` shows its form again with the error. JSON answers stay for requests that ask for JSON. | XF6, XF8 |
| XI5 | `/invite/{code}` shows one button per enabled IdP entry with `allow_signup`. The signup token moves to the cookie of XA9. | XF4, XF11, XA9 |
| XI6 | Step-up through the IdP (Section 12.3). OIDC core: compare the discovery `issuer` with the configured issuer; read `email_verified` only as a JSON boolean; keep one client object per IdP entry (cache key: the entry content and a hash of the secret); expose `sid`, `auth_time`, and the claims of the ID token. | XF5, XF9, XF10, XF12, XA11 |
| XI7 | Real IdPs in development (Section 12.6). | XG6 |
| XI8 | Trusted signup (XD1, XA4, XA12): IdP entry fields `trusted_signup`, `signup_claim`, `signup_claim_values`; the callback of an unlinked identity with purpose `login`, in network mode, on a trusted IdP entry whose filter matches, sends the person to `/auth/oidc/signup` with no invitation. Otherwise the 403 page "invitation needed" stays. `trusted_signup` needs `allow_signup`. | XG1 |
| XI9 | Secret in the console (XD2, XA10): table `idp_client_secrets`, `PUT`/`DELETE /api/admin/idp/{id}/secret`, the one-time import, the warning. `secret_configured` comes from auth.db. | XG4 |
| XI10 | Session end (XD3, XA5 to XA8, revised XA6): `idp_sessions`, `auth_sessions.max_expires_at`, the back-channel logout route, RP-initiated logout in `POST /logout`. | XG2, XG3 |
| XI11 | Password rule (XD4, XA1 to XA3). | XG2 |
| XI12 | `/admin/idp` without the prototype cards (Section 12.5); updated documents and diagrams (Section 12.8). | XG5 |
| XI14 | Entry settings and warnings from the XI7 measurements (Section 8.2): `reauth_max_age` and `reauth_session` (file version 3), the step-up with a new session, the logout rule of XM11, warnings for each entry. Done before XI13. | XM4, XM5, XM11, XM12, XM13 |
| XI13 | Removal at the IdP stops every service (owner refinement of XD3, XA13 to XA17): `idp_account_grants`, the scheduler, the suspension and the return, the upgrade step, the coverage list in `/admin/idp`. | XG2 |

## 10. Rejected Alternatives

| Alternative | Reason |
| :--- | :--- |
| Merge an IdP identity with an account by the same email | An email can change owner, and Authentik sends `email_verified: false` by default. Rule 1 of Section 3. |
| USERNAME from `preferred_username` | The USERNAME is a public, long-lived name chosen by the person. Rule 3. |
| Administrator role from an IdP group | One administrator per server, set only in Claire. Rule 4. |
| Sign-in by headers from a reverse proxy (forward authentication) | It makes a second identity path outside the session, OAuth, and step-up rules (sidecar design principle FK2). |
| SAML and SCIM | Non-goals in [`GOALS.md`](../GOALS.md). Keycloak and Authentik both give OIDC. |
| HS256 ID tokens | They need the client secret as a verification key and publish no JWKS. Both IdPs can sign with RS256. |

## 11. Diagrams

The diagrams show the flows after work units XI1 to XI14: the IdP connection, the first sign-in that registers a person, the end of sessions, and the status check at the IdP. The diagrams of the base commit (with the defects of Section 6.1 marked) are in the history of this file before 2026-11-29. Legend: a red box is a failure exit; a grey box is a table that an IdP signup does not write; a thick arrow crosses two databases.

### 11.1 Workflow

```mermaid
flowchart TD
  classDef fail fill:#fde8e8,stroke:#d33,color:#611

  subgraph P0["0 · Connect the IdP (one time)"]
    C1["IdP administrator: make an OIDC client<br/>Keycloak: confidential client, standard flow, offline_access<br/>Authentik: OAuth2 provider + application,<br/>signing key, offline_access"]
    C2["Claire administrator: /admin/idp (step-up)<br/>add IdP entry: id, type, issuer, client_id, scopes<br/>step-up settings: reauth_max_age, reauth_session"]
    C3["Claire administrator: client secret in /admin/idp<br/>(auth.db, encrypted, write-only)"]
    C4["IdP administrator: copy from /admin/idp<br/>callback URL · back-channel logout URL ·<br/>post-logout redirect URL"]
    C5["Claire administrator: 'Check' (discovery, JWKS),<br/>then the switches: enabled, signup, trusted signup<br/>(warnings tell each risk)"]
    C1 --> C2 --> C3 --> C4 --> C5
  end

  subgraph P1["1 · Entry"]
    E0{"Entry path"}
    E1["Invitation: person opens /invite/{code}<br/>and selects the button of an IdP entry"]
    E3["Trusted IdP entry: person selects<br/>the IdP button on /login, no invitation"]
    E0 -->|invitation| E1
    E0 -->|"trusted entry"| E3
  end
  C5 --> E0

  subgraph P2["2 · Start (Claire)"]
    S1{"entry enabled · (invitation path:<br/>network mode, signup allowed,<br/>invitation active) · not throttled"}
    S2["auth.db oidc_states (10 min):<br/>state, nonce, PKCE verifier, purpose, invitation_id<br/>cookie claire_oidc_state (path /auth/oidc)"]
    S3["302 to the IdP authorization endpoint<br/>code flow + S256 challenge + nonce + state<br/>scopes of the entry (with offline_access)"]
    S1 -->|yes| S2 --> S3
  end
  E1 --> S1
  E3 --> S1

  subgraph P3["3 · IdP"]
    I1{"IdP session exists?"}
    I2["Person signs in at the IdP<br/>password, MFA, IdP policy"]
    I3["302 to the Claire callback<br/>with code + state"]
    I1 -->|no| I2 --> I3
    I1 -->|"yes: SSO"| I3
  end
  S3 --> I1

  subgraph P4["4 · Callback (Claire)"]
    V1["Consume oidc_states once<br/>cookie key + state"]
    V2["Token request:<br/>code + PKCE verifier + client secret"]
    V3["Verify the ID token: JWKS signature (RS256, ES256),<br/>iss, aud, azp, exp, iat, nonce"]
    V4{"(iss, sub) linked?"}
    V1 --> V2 --> V3 --> V4
  end
  I3 --> V1

  V4 -->|"yes: sign-in"| L0{"account suspended<br/>by the status check?"}
  L0 -->|"yes, and a new grant"| L3["Resume the account (XA16)<br/>audit account.resume_idp"]
  L0 -->|no| L1{"account active?"}
  L3 --> L2
  L1 -->|yes| L2["Store the new grant (origin link) ·<br/>new owner session, maximum age 12 h ·<br/>idp_sessions row<br/>→ home, OAuth tx, or /device"]

  V4 -->|"no · purpose signup ·<br/>invitation active"| G1{"offline grant?<br/>(type oidc)"}
  V4 -->|"no · purpose login · trusted entry ·<br/>claim filter matches · network mode"| G1
  G1 -->|yes| R1["Signup token: AES-GCM, 10 min,<br/>HttpOnly cookie claire_oidc_signup ·<br/>tokens of the sign-in wait in idp_pending_signups<br/>303 /auth/oidc/signup"]

  subgraph P5["5 · Registration"]
    U1["Form: USERNAME, display name<br/>shows the IdP name and the identity ·<br/>an error shows the form again"]
    U2{"USERNAME rules · not taken · not retired ·<br/>reserved name of the invitation matches ·<br/>the IdP entry still permits the signup"}
    U3["auth.db: use the invitation atomically<br/>(invitation path only)"]
    U4["claire.db: account (member, active, profile_public 0)<br/>+ personal KB 'General' (private), commit"]
    U5["auth.db: link (iss, sub) → account,<br/>created_account = 1 · grant · audit identity.signup"]
    U6["New owner session (authenticated now),<br/>maximum age 12 h · idp_sessions row"]
    U1 --> U2 -->|ok| U3 --> U4 --> U5 --> U6
  end
  R1 --> U1
  U6 --> H["/@{username}/ · the account is also an ActivityPub actor"]
  L2 --> H

  subgraph P6["6 · After the sign-in"]
    X1["Claire logout: 303 to the end-session endpoint<br/>of the IdP with id_token_hint (XA8)"]
    X2["IdP logout: logout token → sessions of that<br/>IdP sign-in end; OAuth tokens stay (XA6)"]
    X3["Status check every 15 min, and after a logout token:<br/>refresh with the stored grant (XA13)"]
    X4{"IdP answer"}
    X5["invalid_grant: suspend the account at once<br/>every service stops (XA15)"]
    X6["ok: store the new refresh token ·<br/>other failure: no change, shown in /admin/idp"]
    X2 --> X3 --> X4
    X4 -->|"refused"| X5
    X4 -->|"other"| X6
  end
  H --> X1
  H --> X2
  H --> X3
  X5 -.->|"new sign-in through the IdP"| L0

  S1 -->|no| F1["404 · 403 · 410 · 429"]:::fail
  I2 -->|"person cancels"| F2["error=access_denied<br/>→ back to the start page with a notice"]:::fail
  V3 -->|fail| F3["Localized failure page with a next step;<br/>the IdP error text goes to the log only"]:::fail
  V4 -->|"no · purpose login ·<br/>not trusted or no match"| F4["403 page 'invitation needed'"]:::fail
  G1 -->|no| F8["403 page 'offline access needed' (XA14),<br/>nothing is made"]:::fail
  L0 -->|"yes, no new grant (type oidc)"| F8
  U2 -->|"flow failure"| F5["409 identity has an account · 410 invitation ·<br/>403 signup closed"]:::fail
  L1 -->|no| F7["403 page 'account not active'<br/>(also a suspension by the administrator)"]:::fail
```

### 11.2 Protocol Messages (Invitation Path)

```mermaid
sequenceDiagram
  autonumber
  actor P as Person (browser)
  participant C as Claire
  participant I as IdP (Keycloak or Authentik)

  P->>C: GET /auth/oidc/{id}/start?invite={code}
  C->>C: check mode, IdP entry, invitation, throttle
  C->>I: GET {issuer}/.well-known/openid-configuration (cached 24 h, issuer compared)
  I-->>C: authorization, token, JWKS, and end-session endpoints
  C->>C: auth.db oidc_states (state, nonce, verifier, purpose signup, invitation_id)
  C-->>P: 302 to the authorization endpoint, Set-Cookie claire_oidc_state
  P->>I: GET authorize (client_id, redirect_uri, scope with offline_access, state, nonce, S256 challenge)
  alt no IdP session
    I-->>P: sign-in page
    P->>I: credentials, MFA
  else IdP session exists (SSO)
    Note over P,I: no prompt
  end
  I-->>P: 302 to /auth/oidc/{id}/callback with code and state
  P->>C: GET callback (cookie claire_oidc_state)
  C->>C: consume oidc_states once
  C->>I: POST token (code, verifier, client_id, client_secret)
  I-->>C: id_token, refresh_token, scope
  C->>I: GET jwks_uri (cached 1 h)
  C->>C: verify signature and claims, (iss, sub) not linked, invitation active, offline grant present
  C->>C: auth.db idp_pending_signups (id_token, sid, grant), encrypted, 10 min
  C-->>P: 303 /auth/oidc/signup, Set-Cookie claire_oidc_signup (encrypted, HttpOnly, 10 min)
  P->>C: GET /auth/oidc/signup
  C-->>P: form (USERNAME, display name)
  P->>C: POST /auth/oidc/signup (cookie, USERNAME, display name)
  C->>C: auth.db uses_count + 1, redemption pending
  C->>C: claire.db account + personal KB, commit
  C->>C: auth.db link (iss, sub, created_account 1), redemption completed, idp_account_grants, audit
  C->>C: claire.db auth_sessions (max_expires_at), auth.db idp_sessions
  C-->>P: 303 /@{username}/, Set-Cookie claire_session
  loop every 15 minutes
    C->>I: POST token (grant_type refresh_token)
    alt the IdP accepts the person
      I-->>C: new refresh_token
      C->>C: store the new grant
    else the person is removed or suspended
      I-->>C: 400 invalid_grant
      C->>C: suspend the account, audit account.suspend_idp
    end
  end
  opt the IdP session ends
    I->>C: POST /auth/oidc/{id}/backchannel-logout (logout_token)
    C->>C: verify, record jti, delete the sessions of that IdP sign-in, run the status check now
    C-->>I: 200
  end
```

### 11.3 Data

A solid arrow is a stored reference. A dotted line is the same value in two places. The thick arrow from an auth.db table to `accounts` crosses two databases, so no foreign key protects it: the account commits first (XI3), and a purge deletes the auth.db rows of the account (XI2).

```mermaid
flowchart LR
  classDef unused fill:#f2f2f2,color:#777,stroke:#bbb

  subgraph IDP["IdP: Keycloak realm or Authentik"]
    IU["User<br/>sub: Keycloak user UUID ·<br/>Authentik: by subject mode<br/>name, email, groups"]
    IC["OIDC client<br/>client_id, client_secret, redirect URI,<br/>back-channel logout URL,<br/>post-logout redirect URI"]
    IK["Signing key → JWKS<br/>RS256 or ES256"]
    IS["Issuer URL"]
    IG["Offline grant of the user<br/>for this client"]
  end

  subgraph BR["Browser"]
    K1["cookie claire_oidc_state<br/>path /auth/oidc · 10 min"]
    K2["cookie claire_oidc_signup<br/>HttpOnly · path /auth/oidc/signup · 10 min"]
    K3["cookie claire_session<br/>IdP sign-in: 12 h maximum"]
  end

  subgraph CF["Claire files: data/auth/"]
    PJ["idp_providers.json (version 3) · IdP entry<br/>id, type, issuer, client_id, scopes,<br/>enabled, allow_signup, trusted_signup,<br/>signup_claim, signup_claim_values,<br/>reauth_max_age, reauth_session"]
    MK["master.key<br/>AES-256-GCM"]
  end

  subgraph AU["data/auth/auth.db (version 8)"]
    OS["oidc_states · 10 min, deleted on use<br/>key, provider_id, state, nonce,<br/>code_verifier, purpose, invitation_id, account_id"]
    PS["idp_pending_signups · 10 min<br/>key, encrypted id_token, sid, grant"]
    CS["idp_client_secrets<br/>provider_id, encrypted secret"]
    INV["invitations<br/>id, public_id, code_hmac, max_uses,<br/>uses_count, expires_at, reserved_username, created_by"]
    RED["invitation_redemptions<br/>invitation_id, account_id,<br/>method 'oidc:#lt;entry id#gt;', status"]
    AI["account_identities<br/>PK (iss, sub), account_id, provider_id,<br/>created_account, linked_at, last_login_at"]
    IDS["idp_sessions<br/>session_nonce, account_id, provider_id,<br/>iss, sub, sid, id_token, expires_at"]
    GR["idp_account_grants<br/>account_id, provider_id, iss, sub,<br/>encrypted grant, last_check_at,<br/>last_check_result, suspended_by_idp_at"]
    JT["idp_logout_jti<br/>iss, jti, expires_at"]
    PW["account_passwords<br/>no row for an IdP signup"]:::unused
  end

  subgraph CD["data/claire.db"]
    ACC["accounts<br/>id, public_id, username, role member,<br/>status active or suspended, display_name"]
    KB["knowledge_bases<br/>personal 'General', is_public 0"]
    SS["auth_sessions<br/>account_id, scope owner, nonce,<br/>authenticated_at, expires_at, max_expires_at"]
  end

  IC -.-|"same client_id"| PJ
  IC -.-|"same secret"| CS
  IS -.-|"same issuer"| PJ
  IG -.-|"same grant"| GR
  IK -->|"signs the ID token and<br/>the logout token"| AI

  K1 -->|key| OS
  OS -->|provider_id| PJ
  OS -->|invitation_id| INV
  MK -->|encrypts| K2
  MK -->|encrypts| CS
  MK -->|encrypts| GR
  MK -->|encrypts| PS
  K2 -->|"pending key"| PS
  K2 -->|"invitation_id, provider_id,<br/>iss, sub, entry digest"| INV
  CS -->|provider_id| PJ
  RED -->|invitation_id| INV
  RED ==>|account_id| ACC
  AI -->|"iss + sub"| IU
  AI -->|"provider_id (no foreign key)"| PJ
  AI ==>|"account_id"| ACC
  GR ==>|"account_id · the status check<br/>sets status suspended"| ACC
  IDS ==>|account_id| ACC
  IDS -.-|"session_nonce = nonce"| SS
  JT -.-|"jti of a logout token"| IK
  KB -->|account_id| ACC
  SS -->|account_id| ACC
  K3 -->|session token| SS
  PW -.->|account_id| ACC
```

## 12. Implementation Specification

This section is the input of the implementation session. File references are to the base commit `ca51365b`.

### 12.1 Data

**auth.db version 8** (the code is at version 7: `server_key_pairs`; `ACCOUNTS.md` §8 still says 6 and must be corrected). Self-completing migration, no operator action:

```sql
ALTER TABLE account_identities ADD COLUMN created_account INTEGER NOT NULL DEFAULT 0;  -- 1: the signup that created the account made this link (XA1)
CREATE TABLE idp_client_secrets (                -- XD2
    provider_id TEXT PRIMARY KEY,
    ciphertext BLOB NOT NULL, nonce BLOB NOT NULL, key_version INTEGER NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE idp_sessions (                      -- XD3, XA7
    session_nonce TEXT PRIMARY KEY,              -- auth_sessions.nonce in claire.db (stable when the token rotates)
    account_id INTEGER NOT NULL, provider_id TEXT NOT NULL,
    iss TEXT NOT NULL, sub TEXT NOT NULL, sid TEXT,
    id_token TEXT NOT NULL,                      -- id_token_hint of RP-initiated logout (XA8)
    created_at REAL NOT NULL, expires_at REAL NOT NULL
);
CREATE INDEX idx_idp_sessions_sid ON idp_sessions(provider_id, sid);
CREATE INDEX idx_idp_sessions_account ON idp_sessions(account_id);
CREATE TABLE idp_account_grants (               -- XA13 to XA17: one row for each account created through an IdP
    account_id INTEGER PRIMARY KEY,
    provider_id TEXT NOT NULL, iss TEXT NOT NULL, sub TEXT NOT NULL,
    ciphertext BLOB NOT NULL, nonce BLOB NOT NULL, key_version INTEGER NOT NULL,  -- refresh token (oidc) or access token (github)
    updated_at REAL NOT NULL,
    last_check_at REAL, last_check_result TEXT,  -- ok | invalid_grant | error:<code>
    suspended_by_idp_at REAL                     -- set by XA15, cleared by XA16
);
CREATE TABLE idp_logout_jti (                    -- replay check of logout tokens
    iss TEXT NOT NULL, jti TEXT NOT NULL, expires_at REAL NOT NULL,
    PRIMARY KEY (iss, jti)
);
```

- Added at implementation (not in the first design): the table `idp_pending_signups (key TEXT PRIMARY KEY, ciphertext BLOB, nonce BLOB, key_version INTEGER, expires_at REAL)`. It keeps the tokens of an IdP sign-in (ID token, `sid`; with XI13 also the refresh token) encrypted on the server for the 10 minutes between the callback and the submit of the signup form (AAD `claire:idp_pending_signup:<key>`). They are too large for the signup cookie (Section 5.1: ID token 1139 to 1632 characters), and they must not leave the server. The signup token holds the key.
- The migration sets `created_account = 1` on the earliest link of each account that has a `completed` redemption with method `oidc` or `oidc:%`.
- `connect_auth_db` prunes expired rows of `idp_sessions` and `idp_logout_jti`, as it prunes `oidc_states` now.
- The secret uses `SecretService` with AAD `claire:idp_client_secret:<entry id>`. The grant uses AAD `claire:idp_account_grant:<account id>`. Both stay out of support bundles, graph bundles, and logs.
- Upgrade step of XA17: Claire deletes the claire.db sessions of each account that has a link with `created_account = 1` and no `idp_account_grants` row. The step runs at start, acts one time for one auth.db (`meta` key `idp_grant_upgrade_done`; a later start does not sign out an account that still has no grant), and needs no operator action.

**claire.db version 58** (the code is at 57): `ALTER TABLE auth_sessions ADD COLUMN max_expires_at REAL` (NULL: no maximum). `accounts.create_account_session` gets a maximum-age argument; `accounts.validate_session_binding` renews to `min(now + SESSION_TTL, max_expires_at)` when the column is not NULL.

**`data/auth/idp_providers.json` version 2**: adds `trusted_signup` (JSON boolean), `signup_claim` (string or null), `signup_claim_values` (list of strings). A version 1 file reads with `trusted_signup = false` and no filter (the feature is off until the administrator turns it on). `save_idp_providers` writes version 2. The file never holds a secret.

**`data/auth/idp_providers.json` version 3** (XI14): adds `reauth_max_age` (integer 0 to 300) and `reauth_session` (`same` or `new`) for `oidc` entries; both are null for a `github` entry. A file of version 1 or 2 reads with `reauth_max_age = 0` and `reauth_session = "same"`, the behavior before the upgrade (OP4). `PUT /api/admin/idp` needs the two values for each `oidc` entry (`400 invalid_reauth`); the add form has no default.

### 12.2 Routes

| Method and path | Access rule (`ROUTE_POLICY`) | Behavior |
| :--- | :--- | :--- |
| `GET /auth/oidc/{id}/start` | public, both modes | Purpose `login`; with `?invite=` purpose `signup` (network mode). Unchanged checks. |
| `GET /auth/oidc/{id}/callback` | public, both modes | Purposes `login`, `link`, `signup`, `reauth`. `error=` from the IdP gives the page of XI4. |
| `POST /auth/oidc/{id}/backchannel-logout` | public, both modes | Form field `logout_token`. No cookie and no `Origin` are needed (the request comes from the IdP server). Answers `200` with an empty body, or `400 {"error": "invalid_request"}`; `Cache-Control: no-store`. |
| `GET`, `HEAD`, `POST /auth/oidc/signup` | public, network mode only | Form of XA9; reads the cookie `claire_oidc_signup`; same-origin check on `POST`. |
| `POST /api/auth/reauth/oidc/{id}/start` | owner, session channel only | Body `{"return_to": "<path>"}`; answers `{"authorization_url": ...}` and sets the state cookie (Section 12.3). |
| `POST /api/me/identities/oidc/{id}/start` | owner + step-up | Unchanged. |
| `GET /api/me/identities` | owner | Each item adds `managed` (true for the origin link of an account under XD4). |
| `DELETE /api/me/identities/oidc/{id}?sub=` | owner + step-up | Adds `409 identity_managed_by_idp` (XA3). Writes the audit action `identity.unlink`. |
| `GET /admin/idp` | administrator | Section 12.5. |
| `GET /api/admin/idp` | administrator | Each item adds `trusted_signup`, `signup_claim`, `signup_claim_values`, `secret_configured` (from auth.db), `linked_accounts` (count), the three URLs to copy into the IdP (callback, back-channel logout, post-logout redirect), `reauth_max_age`, `reauth_session`, and `warnings` (a list of codes: `trusted_no_filter`, `trusted_github`, `trusted_disabled`, `issuer_shared`, `signup_without_offline_access`, `enabled_without_secret`). The answer also has `status_check` (XI13): `interval_seconds`, `checked_accounts`, and the lists `outside_check` (accounts created through an IdP that have no grant), `failures` (last check `error:<code>`, with its time), and `suspended_by_idp`; each item has `public_id`, `username`, `status`, `entry`. |
| `PUT /api/admin/idp` | administrator + step-up | Full list, checked by Section 12.4; `confirm_orphans` of XI1. |
| `PUT /api/admin/idp/{id}/secret` | administrator + step-up | Body `{"client_secret": "<string>"}`; never returns the value. |
| `DELETE /api/admin/idp/{id}/secret` | administrator + step-up | Removes the stored secret. |
| `POST /api/admin/idp/{id}/check` | administrator | Reads discovery (no cache) and the JWKS with a 10-second limit. Answers: issuer match, the endpoints, `end_session_endpoint`, `backchannel_logout_supported`, `backchannel_logout_session_supported`, the signing algorithms that Claire accepts among `id_token_signing_alg_values_supported`, the JWKS key types, and `secret_configured`. |
| `GET`, `HEAD`, `POST /invite/complete` | removed | No alias. |

Grant (XA13, XA14): the callback of a signup, and of each sign-in of an account created through that IdP entry, stores the refresh token (or the GitHub access token) in `idp_account_grants`. A signup without an offline grant from a `type = oidc` IdP entry gets the page of XA14 (`403 offline_access_required`) and creates nothing; the submit of the signup form checks again. The code is `accounts_routes/idp_status.py`. A linked identity of an account that XA15 suspended: XA16. The scheduler of XA13 runs in the API process lifespan (`server.py`, beside `_account_backup_scheduler`), checks one account at a time, and skips accounts that are not `active`.

Callback for purpose `login`, linked identity of an `active` account: new owner session with the maximum age of XA5, one `idp_sessions` row, `record_identity_login`. `POST /logout`: when the session has an `idp_sessions` row and the IdP entry has an `end_session_endpoint`, answer `303` to that endpoint with `id_token_hint`, `post_logout_redirect_uri`, and `client_id`, and delete the row; else the current `303 /login`. The `Clear-Site-Data` header stays.

Back-channel logout check (OpenID Connect Back-Channel Logout 1.0): signature with the JWKS of the IdP entry (RS256 or ES256), `iss` equals the issuer, `aud` contains the client ID, `iat` present and not more than 5 minutes in the future or past (60-second leeway), `exp` checked when present, `events` contains the key `http://schemas.openid.net/event/backchannel-logout`, no `nonce`, `sid` or `sub` present, `jti` present and not in `idp_logout_jti`. Then the revised XA6 (and the immediate check of XA13 for an account created through the IdP). Audit action `idp.backchannel_logout` with detail `provider`, `by` (`sid` or `sub`), `sessions`, `oauth_revoked` (always false: a logout token does not revoke OAuth tokens). The status check runs after the answer to the IdP (the IdP does not wait for it); when it suspends the account, the audit record `account.suspend_idp` has the trigger `logout_token`.

XD4 enforcement (XA1, XA2): a helper in `auth_db` answers "the account is managed by IdP entry X" (a link with `created_account = 1` to an IdP entry with `trusted_signup = true`).
- `POST /login`: after the password matches, a managed account gets `401` with the text "This account signs in through {IdP}" and no session. A wrong password keeps the current single failure text (no account enumeration).
- `POST /api/auth/reauth` and `POST /api/me/password`: `409 password_managed_by_idp`.

Signup: the invitation path and the trusted path call the one creation function of XI3. Audit action `identity.signup` with detail `provider` and `invitation` (boolean); never the USERNAME (rule K4 of `record_admin_audit`).

### 12.3 Step-up Through the IdP (XI6)

1. A step-up dialog shows one button for each linked IdP entry of type `oidc` of the account. When the account has no usable password (no password row, or XD4), the dialog does not show the password field.
2. The button calls `POST /api/auth/reauth/oidc/{id}/start` with `return_to` = the current console path. Claire accepts only a same-origin path under `/account/`, `/admin/`, `/settings/`, `/moderation/`, `/laboratory/`, or `/support/`; another value becomes `/account/security`. Claire saves `oidc_states` with purpose `reauth` and the session account ID, keeps `return_to` in the cookie `claire_oidc_next` (bound to the state key, as the OAuth `tx` is now), and sends `prompt=login` and `max_age=<reauth_max_age of the entry>` (XM4).
3. The callback needs: the linked `(iss, sub)` belongs to the state account; `auth_time` is present and not earlier than the state creation minus 60 seconds. With `reauth_session = same`, the browser session cookie must belong to the same account; then `accounts.mark_session_authenticated`. With `reauth_session = new`, the callback makes a new owner session of the account from this authentication (maximum age of XA5, one `idp_sessions` row with the new `sid`) and deletes the session of the cookie if it is still there (XM5). Then `303` to `return_to?reauth=done`. The page shows "identity confirmed; do the action again".
4. Failures use the pages of XI4.

The step-up surfaces at the base commit: the modal `console-reauth-modal` in `console_shell.html` (handled in `console_shell.js` and `console_admin.js`; `console_kb.js` uses it), `openStepUpDialog` and the security form in `console_account.js`, and the reauth form in `console_features.js`. Put the IdP buttons in one helper of `ClaireConsoleUI` (`src/bible/static/js/console_ui.js`). The common console bootstrap (`console.py`, `bootstrap_payload`) gets `reauth: {"password": <bool>, "idps": [{"id", "display_name"}]}`.

### 12.4 Check of an IdP Entry (`PUT /api/admin/idp`)

| Field | Rule | Error |
| :--- | :--- | :--- |
| `id` | `^[a-z0-9][a-z0-9-]{0,31}$`, unique in the list | `400 invalid_idp_id`, `400 duplicate_idp_id` |
| `type` | `oidc` or `github` | `400 invalid_idp_type` |
| `display_name` | 1 to 64 characters, the rules of `common.validate_display_name` | `400 invalid_display_name` |
| `client_id` | not empty, at most 255 characters | `400 invalid_client_id` |
| `issuer` | `oidc`: absolute `https` URL without query or fragment; `http` only when `CLAIRE_ENVIRONMENT=development`. `github`: empty | `400 invalid_issuer` |
| `scopes` | list of strings with no space; `oidc` needs `openid`. No `offline_access` with `allow_signup` gives a warning, not an error (Section 8.2) | `400 invalid_scopes` |
| `reauth_max_age`, `reauth_session` | `oidc`: an integer 0 to 300, and `same` or `new`. `github`: both null | `400 invalid_reauth` |
| `enabled`, `allow_signup`, `trusted_signup` | JSON booleans; `trusted_signup` needs `allow_signup` | `400 invalid_flags` |
| `signup_claim`, `signup_claim_values` | both null, or a claim name of 1 to 64 characters and 1 to 20 non-empty strings | `400 invalid_signup_claim` |
| `hosted_domain`, `tenant_id` | null or a string | `400 invalid_request` |

A request with any error changes nothing.

### 12.5 Console and Pages

Follow `AGENTS.md` (Console UI): server HTML with `console_ui.py`, client HTML with `ClaireConsoleUI`, native switches, `.pref-btn` classes, no inline styles. The `/admin/idp` code at the base commit has inline `style` attributes; the new code must not.

- `/admin/idp`: remove the prototype cards `admin-idp-login-policy` and `admin-idp-login-simulator` and their prototype notes (`IMPLEMENTATION_STATUS.md` known limit 1 ends). One card per IdP entry with: status switches (enabled, signup with invitation, trusted signup), the claim filter, the write-only secret field with "set" and "remove" actions and a "configured" state, the "check" action with its result, the three URLs to copy, the number of linked accounts, an edit form for all fields, and removal with the confirmation of XI1. Add form with all fields.
- `/account/security`: for a managed account, no password form; a note "This account signs in through {IdP}"; the origin link has no unlink action.
- `/login`: unchanged links; the notice for `error=access_denied` and the managed-account text of Section 12.2.
- `/invite/{code}`: IdP buttons (XI5).
- `/auth/oidc/signup`: USERNAME and display name form, the rule text of the USERNAME, errors shown on the same form. (Correction at implementation: the USERNAME is not immutable. claire.db version 41 removed that rule and `POST /api/me/username` changes it, so the form keeps the text "you can change it later" and shows no immutability text.)
- Each new text is a key in both `src/claire/i18n/locales/en.json` and `ko.json` from the first commit. Korean: "IdP 항목" for an IdP entry, "외부 신원" for an external identity.

### 12.6 Real IdPs in Development (XI7)

- `tests/idp_stack.py`, on the pattern of `tests/garage_stack.py`; tests gated by `CB_IDP_TEST=1` and a Docker daemon. No test calls a public server (pulling images is not a test call).
- Latest stable Keycloak (`quay.io/keycloak/keycloak`) and Authentik (`ghcr.io/goauthentik/server`, with the PostgreSQL version of its compose file) at the time of the work, pinned as constants with override variables; record the pins in `docs/implementation/`.
- Keycloak: realm import JSON per run: confidential client `claire`, standard flow only, PKCE S256 required, redirect and post-logout redirect URIs, back-channel logout URL with "session required" as a parameter, group `claire-users` with a Group Membership mapper (claim `groups`, no full path, in the ID token), users `alice` (in the group) and `bob`.
- Authentik: blueprint per run: OAuth2/OpenID provider and application `claire`, confidential client, signing key = the self-signed certificate (RS256), a stable subject mode, scopes `openid email profile` with `groups` in the ID token, back-channel logout to the Claire URL if the pinned release supports it, users `alice` and `bob`.
- Issuers on `127.0.0.1` ports; containers reach Claire through `host.docker.internal:host-gateway`; Claire runs in the test under uvicorn on `127.0.0.1` so that back-channel logout can reach it.
- Login drivers without a browser: Keycloak HTML form; Authentik flow executor API (`/api/v3/flows/executor/<slug>/`).
- Configure offline access: Keycloak client scope `offline_access` for the client and the `offline_access` role for the users (default roles); Authentik scope mapping `offline_access` on the provider.
- Record in Section 5 of this document: the ID token claims of each IdP, `sid` and `auth_time` presence, which IdP events send a logout token with `sid` and which with `sub` only (XA6), `max_age` support in Authentik, end-session behavior and `post_logout_redirect_uri` support, `email_verified`, and for disable and delete of a person in each IdP: the refresh result (`invalid_grant` or another), and whether the IdP sends a logout token.

### 12.7 Tests

Repository rule: unit tests only for interfaces between modules, I/O, and calls to external libraries; at least one E2E test for each new function.

| Test | Content |
| :--- | :--- |
| `tests/test_auth_db.py` | v8 migration (also from v7 data with an `oidc` redemption), secret store round trip, one-time import, prune of the new tables. |
| `tests/test_schema_v58.py` (new) | claire.db v58 migration and the capped renewal. |
| `tests/test_oidc_core.py` | Logout token check (`cryptography`), discovery issuer mismatch, strict `email_verified`, the HS256 message, `auth_time` and `sid` exposure. |
| `tests/test_oidc_flow.py` | Route interface: the check of XA13 with a mock IdP (`invalid_grant` suspends; a network error changes nothing; an administrator suspension does not return by XA16), the refusal of XA14, the upgrade step of XA17, invitation signup through the cookie, trusted signup with matching and not matching filter, form error shown again, step-up through the IdP (`auth_time` too old fails), back-channel logout by `sid` and by `sub` (sessions deleted; OAuth tokens stay), RP-initiated logout answer, maximum age, the XD4 refusals (login, reauth, password change, unlink), purge clean-up, entry checks and `confirm_orphans`, secret set and remove. Replace the `/invite/complete` cases. |
| `tests/test_idp_docker.py` (new, E2E) | With the real IdPs of Section 12.6: trusted signup (alice accepted, bob refused by the filter), invitation signup, second sign-in by SSO, step-up with `prompt=login`, back-channel logout by `sid` and by `sub`, RP-initiated logout URL, and removal: disable alice in the IdP, run the check, then the account is `suspended` and her session, OAuth token, and API calls are refused; enable alice and sign in, then the account is `active` again; delete alice, then the check suspends the account. For Keycloak and Authentik. |
| `e2e/idp_console.spec.js` (new, Playwright) | `/admin/idp` add, edit, secret set (value never shown again), trusted signup and filter; `/account/security` of a managed account; the step-up dialog with an IdP button for an account with no password; `/auth/oidc/signup` error shown on the form. Seed through `e2e/seed_db.py`. |
| Contracts | `tests/test_route_surface_contract.py`, `tests/test_console_ui_contract.py`, `e2e/console_ui_consistency.spec.js`, the i18n catalog tests. |

Run Playwright only through `scripts/e2e.sh` (for example `CLAIRE_E2E_RUNNER=systemd bash scripts/e2e.sh run idp_console.spec.js`). Remove `/tmp/pytest-of-*` leftovers after test runs.

### 12.8 Documents to Update with the Code

- `ACCOUNTS.md`: §1 file map, §2 (suspension by the IdP check: XA15, XA16), §5.2 (logout, managed accounts), §5.3 (IdP step-up, the `PUT /api/admin/idp` step-up), §5.9 (`/admin/idp` without prototypes), §8 (auth.db version 8), §9 (audit actions `idp.secret_set`, `idp.secret_clear`, `identity.signup`, `identity.unlink`, `idp.backchannel_logout`), §10 (rewrite with the setup steps for Keycloak and Authentik from Section 12.6, including the WAF or CDN rule that lets the IdP server post to `/auth/oidc/{id}/backchannel-logout` without a browser challenge), §12 tests.
- `SCHEMA_VERSIONING.md` (claire.db 58, auth.db 8), `ENVIRONMENT_VARIABLES.md` (`CLAIRE_OIDC_<ID>_CLIENT_SECRET` read only by the one-time import), `IMPLEMENTATION_STATUS.md` (known limit 1 ends), `GLOSSARY.md` (IdP entry, external identity).
- This document: status, Section 5 facts from XI7, Section 11 diagrams to the new flows.
