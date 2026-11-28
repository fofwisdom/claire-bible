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
| XI4 | Localized HTML pages for callback failures, with a next step. `/invite/complete` shows its form again with the error. The IdP error text goes only to the log. `error=access_denied` returns to `/login` with a notice. A clear message for HS256 ("select a signing key in the IdP"). | XF6, XF8 |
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

## 11. Diagrams

The diagrams show the IdP connection and the first SSO sign-in that registers a person. They show the code at the base commit. Legend: a thick red border is a defect of Section 6.1, a dashed border or a dashed arrow is a proposal that waits for an owner decision (Section 8), a red box is a failure exit, and a grey box is a table that an IdP signup does not write.

### 11.1 Workflow

```mermaid
flowchart TD
  classDef defect stroke:#d33,stroke-width:3px
  classDef proposal stroke-dasharray:6 4,stroke-width:2px
  classDef fail fill:#fde8e8,stroke:#d33,color:#611

  subgraph P0["0 · Connect the IdP (one time)"]
    C1["IdP administrator: make an OIDC client<br/>Keycloak: confidential client, standard flow<br/>Authentik: OAuth2 provider + application,<br/>select a signing key (XF8)"]
    C2["Claire administrator: /admin/idp<br/>add IdP entry: id, type, issuer, client_id<br/>no step-up (XF1)"]
    C3["IdP administrator: add the redirect URI<br/>https://{CLAIRE_FQDN}/auth/oidc/{id}/callback"]
    C4["Operator: set CLAIRE_OIDC_#lt;ID#gt;_CLIENT_SECRET<br/>and restart (XD2 proposes a console field)"]
    C1 --> C2 --> C3 --> C4
  end

  subgraph P1["1 · Entry"]
    E0{"Entry path"}
    E1["Inviter (administrator, or member if the server allows)<br/>issues a code · person opens /invite/{code}"]
    E2["Person writes the URL by hand<br/>/auth/oidc/{id}/start?invite={code}<br/>the invitation page has no IdP button (XF4)"]
    E3["Proposal XD1-B: person selects<br/>'Continue with IdP' on /login, no invitation"]
    E0 -->|"current: invitation"| E1 --> E2
    E0 -.->|"proposal: trusted IdP entry"| E3
  end
  C4 --> E0

  subgraph P2["2 · Start (Claire)"]
    S1{"network mode · entry enabled ·<br/>signup allowed · invitation active ·<br/>not throttled"}
    S2["auth.db oidc_states (10 min):<br/>state, nonce, PKCE verifier, purpose, invitation_id<br/>cookie claire_oidc_state (path /auth/oidc)"]
    S3["302 to the IdP authorization endpoint<br/>code flow + S256 challenge + nonce + state"]
    S1 -->|yes| S2 --> S3
  end
  E2 --> S1
  E3 -.-> S2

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
    V3["Verify the ID token: JWKS signature,<br/>iss, aud, azp, exp, iat, nonce"]
    V4{"(iss, sub) linked?"}
    V1 --> V2 --> V3 --> V4
  end
  I3 --> V1

  V4 -->|"yes: sign-in"| L1{"account active?"}
  L1 -->|yes| L2["New owner session<br/>→ home, OAuth tx, or /device"]

  V4 -->|"no · purpose signup"| R0{"identity free ·<br/>invitation still active?"}
  R0 -->|yes| R1["Signup token: AES-GCM, master key, 10 min<br/>302 /invite/complete?token=... (XF11)"]
  V4 -.->|"no · purpose login · trusted entry ·<br/>claim filter matches (XD1-B)"| R2["Signup token in an HttpOnly cookie (XI5)"]

  subgraph P5["5 · Registration"]
    U1["Form: USERNAME, display name<br/>display name prefilled from the IdP 'name'"]
    U2{"USERNAME rules · not taken · not retired ·<br/>reserved name of the invitation matches"}
    U3["auth.db: use the invitation atomically<br/>uses_count + 1, redemption 'pending'"]
    U4["claire.db: account (member, active, profile_public 0)<br/>+ personal KB 'General' (private)"]
    U5["auth.db: link (iss, sub) → account<br/>written before the claire.db commit (XF3)"]
    U6["Redemption 'completed'<br/>new owner session (authenticated now)"]
    U1 --> U2 -->|ok| U3 --> U4 --> U5 --> U6
    U2 -.->|"XD1-B: no invitation"| U4
  end
  R1 --> U1
  R2 -.-> U1
  U6 --> H["/@{username}/ · the account is also an ActivityPub actor"]
  L2 --> H

  S1 -->|no| F1["404 · 403 · 410 · 429"]:::fail
  I2 -->|"person cancels"| F2["error=access_denied<br/>→ 400 JSON (XF6)"]:::fail
  V3 -->|fail| F3["400 JSON with the IdP error text (XF6)"]:::fail
  V4 -->|"no · purpose login"| F4["403 'invitation needed'"]:::fail
  R0 -->|no| F5["409 identity linked · 410 invitation"]:::fail
  U2 -->|fail| F6["400 JSON, the form is lost (XF6)"]:::fail
  L1 -->|no| F7["403"]:::fail

  class C1,C2,E2,R1,U5 defect
  class E3,R2 proposal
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
  C->>I: GET {issuer}/.well-known/openid-configuration
  I-->>C: authorization, token, and JWKS endpoints
  C->>C: auth.db oidc_states (state, nonce, verifier, purpose signup, invitation_id)
  C-->>P: 302 to the authorization endpoint, Set-Cookie claire_oidc_state
  P->>I: GET authorize (client_id, redirect_uri, scope, state, nonce, S256 challenge)
  alt no IdP session
    I-->>P: sign-in page
    P->>I: credentials, MFA
  else IdP session exists (SSO)
    Note over P,I: no prompt
  end
  I-->>P: 302 to /auth/oidc/{id}/callback with code and state
  P->>C: GET callback (cookie claire_oidc_state)
  C->>C: consume oidc_states once
  C->>I: GET discovery again (new client per request, XF12)
  C->>I: POST token (code, verifier, client_id, client_secret)
  I-->>C: id_token
  C->>I: GET jwks_uri
  C->>C: verify signature and claims, (iss, sub) not linked, invitation active
  C-->>P: 302 /invite/complete?token=... (encrypted, 10 min, XF11)
  P->>C: GET /invite/complete
  C-->>P: form (USERNAME, display name)
  P->>C: POST /invite/complete (token, USERNAME, display name)
  C->>C: auth.db uses_count + 1, redemption pending
  C->>C: claire.db account + personal KB, auth.db link (iss, sub), claire.db commit (XF3)
  C->>C: auth.db redemption completed, claire.db auth_sessions
  C-->>P: 302 /@{username}/, Set-Cookie claire_session
```

### 11.3 Data

A solid arrow is a stored reference. A dotted line is the same value in two places. The thick arrow from `account_identities` to `accounts` crosses two databases, so no foreign key protects it (XF2, XF3).

```mermaid
flowchart LR
  classDef defect stroke:#d33,stroke-width:3px
  classDef proposal stroke-dasharray:6 4,stroke-width:2px
  classDef unused fill:#f2f2f2,color:#777,stroke:#bbb

  subgraph IDP["IdP: Keycloak realm or Authentik"]
    IU["User<br/>sub: Keycloak user UUID ·<br/>Authentik: by subject mode<br/>name, email, email_verified, groups"]
    IC["OIDC client<br/>client_id, client_secret,<br/>redirect URI"]
    IK["Signing key → JWKS<br/>RS256 or ES256<br/>(Authentik without key: HS256, XF8)"]
    IS["Issuer URL"]
  end

  subgraph BR["Browser"]
    K1["cookie claire_oidc_state<br/>path /auth/oidc · 10 min"]
    K2["signup token in the URL<br/>10 min (XF11)"]
    K3["cookie claire_session<br/>7 days, renews at half (XG2)"]
  end

  subgraph CF["Claire files: data/auth/ and process"]
    PJ["idp_providers.json · IdP entry<br/>id, type, issuer, client_id,<br/>enabled, allow_signup, scopes"]
    SE["CLAIRE_OIDC_#lt;ID#gt;_CLIENT_SECRET<br/>or /run/secrets/claire_oidc_#lt;id#gt;_client_secret"]
    MK["master.key<br/>AES-256-GCM"]
  end

  subgraph AU["data/auth/auth.db"]
    OS["oidc_states · 10 min, deleted on use<br/>key, provider_id, state, nonce,<br/>code_verifier, purpose, invitation_id, account_id"]
    INV["invitations<br/>id, public_id, code_hmac, max_uses,<br/>uses_count, expires_at, reserved_username, created_by"]
    RED["invitation_redemptions<br/>invitation_id, account_id,<br/>method 'oidc', status"]
    AI["account_identities<br/>PK (iss, sub), account_id,<br/>provider_id, linked_at, last_login_at"]
    PW["account_passwords<br/>no row for an IdP signup"]:::unused
    AK["actor_keys<br/>made at the first sidecar request"]:::unused
  end

  subgraph CD["data/claire.db"]
    ACC["accounts<br/>id, public_id, username, role member,<br/>status active, display_name, profile_public 0"]
    KB["knowledge_bases<br/>personal 'General', is_public 0"]
    SS["auth_sessions<br/>account_id, scope owner, authenticated_at,<br/>expires_at"]
  end

  IC -.-|"same client_id"| PJ
  IC -.-|"same secret"| SE
  IS -.-|"same issuer"| PJ
  IK -->|"signs the ID token that gives"| AI

  K1 -->|key| OS
  OS -->|provider_id| PJ
  OS -->|invitation_id| INV
  MK -->|encrypts| K2
  K2 -->|"carries invitation_id, provider_id,<br/>iss, sub, email, name"| INV
  RED -->|invitation_id| INV
  RED -->|account_id| ACC
  AI -->|"iss + sub"| IU
  AI -->|"provider_id (no foreign key)"| PJ
  AI ==>|"account_id (other database, no foreign key, XF2, XF3)"| ACC
  KB -->|account_id| ACC
  SS -->|account_id| ACC
  K3 -->|session token| SS
  PW -.->|account_id| ACC
  AK -.->|account_id| ACC

  P1["Proposal XD1-B: IdP entry +<br/>trusted_signup, signup_claim"]:::proposal
  P2["Proposal XD2-B: auth.db encrypted<br/>IdP client secret (replaces the variable)"]:::proposal
  P3["Proposal XD3-B: auth_sessions +<br/>IdP entry, sid, sub (back-channel logout)"]:::proposal
  P1 -.-> PJ
  P2 -.-> SE
  P3 -.-> SS

  class AI,K2 defect
```
