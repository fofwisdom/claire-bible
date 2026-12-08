# Identity Continuity of Federated Servers (`SERVER_IDENTITY_CONTINUITY_DESIGN`)

- **Document Identifier**: `DESIGN-SERVER-IDENTITY-CONTINUITY-20261208`
- **Status**: Proposal (Rev. 1). Nothing of this design is implemented. The owner asked for a check of the method, a check of this server, a review of how to apply the method, a data graph, and a design (2026-12-08). There is no owner decision about the content. Each item of Section 6 is a decision of the agent that wrote this design; the owner can change each one. Section 12 has the open points.
- **Date**: 2026-12-08 · Base Commit `0168b33b`
- **Related Documents**:
  - [`FEDERATED_SERVER_MANAGEMENT_DESIGN.md`](FEDERATED_SERVER_MANAGEMENT_DESIGN.md) Sections 6, 7, 9, and 13 (known servers, availability, purge, open points). This design adds an identity state to a known server and changes the agent decision A3 of that design (Section 9.4 below).
  - [`KNOWLEDGE_FEDERATION_DESIGN.md`](KNOWLEDGE_FEDERATION_DESIGN.md) Section 14 (security decisions of the knowledge federation).
  - [`DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md`](DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md) (R11: an object is authentic when its origin serves it).
  - [`FEDERATION.md`](../implementation/FEDERATION.md) Sections 6 and 29, and [`KNOWLEDGE_FEDERATION.md`](../implementation/KNOWLEDGE_FEDERATION.md) (what exists now).

---

## 1. Question and Short Answer

The question of the owner: when a server goes away and a different party gets its domain, does ActivityPub have a method that tells a connected server that this is not the server from before? Does this server use that method?

1. **No deployed protocol proves that the server at a domain is the same server as before.** In ActivityPub the control of the origin (DNS and HTTPS) is the identity. The party that controls the domain now is the server, for each other server.
2. Three things come near to the method that the question describes. Each one is a practice or a draft, not a protocol in general use (Section 2):
   - Mastodon sends a signed `Delete` for each account when a server ends, and the receiver checks the signature against **the key that it cached before**.
   - The draft FEP-a427 (server domain migration) names the threat and gives **key continuity** as a rule for one activity of that draft.
   - The drafts FEP-c390, FEP-ef61, and FEP-8b32 with DID keys give an identity that does not depend on the domain. Few servers use them.
3. **This server does not apply key continuity.** It trusts the origin, as each other fediverse server does. It stores no key of another server. It cannot see that the keys of a domain changed. It has no procedure for its own end of life (Section 3).
4. The proposal of this design: this server **remembers** the keys that it saw, **detects** a break, **stops** the exchange with the domain, and **the server administrator decides** "same server" or "new server". Fedify does all the cryptography.

## 2. The Method of the Network

Sources were read on 2026-12-08. The status of each FEP is the status on that day.

### 2.1 The origin is the root of trust

| Source | Statement |
| :--- | :--- |
| [W3C ActivityPub](https://www.w3.org/TR/activitypub/) Sections 3, B.1, and B.2 | An object has an `id` that is an HTTPS IRI. A server must verify that an object comes from the origin of its `id`. The specification gives no identity above the origin. |
| [FEP-fe34](https://fediverse.codeberg.page/fep/fep/fe34/) (DRAFT, origin-based security model) | "Fetching from an origin is the primary authentication method." |
| [FEP-d1cb](https://fediverse.codeberg.page/fep/fep/d1cb/) (DRAFT) | "A document served from an origin is authoritative for identifiers on that origin." |

The result: a public key is a document that the origin serves. A party that controls the origin can serve each actor IRI again with new keys.

### 2.2 Keys: a failed check starts a new fetch

| Source | Statement |
| :--- | :--- |
| [SWICG report "ActivityPub and HTTP Signatures"](https://swicg.github.io/activitypub-http-signature/) | When a cached key fails: "the actor may have rotated their key", thus fetch the actor and the key again and try again. The report names a "signed" rotation (an `Update` with the new key) and a "blind" rotation (only the document changes). A 410 for the key means that the actor is deleted. |
| [Fedify: inbox](https://fedify.dev/manual/inbox) and [Fedify: send](https://fedify.dev/manual/send) | A key stays in the cache for 30 days (`publicKeyTtl`). On a failed check Fedify fetches the key again and accepts the new key. A 404 or a 410 of a delivery is a permanent failure. |

No source describes a rule that an old key must approve a new key. A new key at the same IRI is accepted with no memory of the old key.

### 2.3 Practices and drafts near to the question

| Item | Status | What it gives | Limit |
| :--- | :--- | :--- | :--- |
| Mastodon end of a server ([admin documentation](https://docs.joinmastodon.org/admin/tootctl/), [ActivityPub notes](https://docs.joinmastodon.org/spec/activitypub/), [security notes](https://docs.joinmastodon.org/spec/security/)) | In use | The server sends a `Delete` of each account to all known servers. The payload has a Linked Data signature. The receiver checks it against the actor key that it cached. | It needs an orderly end. A server that only disappears sends nothing. The cached key has a time limit on the receiver. |
| [FEP-a427](https://fediverse.codeberg.page/fep/fep/a427/) Server Domain Migration | DRAFT (2026-02-25), no implementation known | It names the takeover of a domain. A peer should accept its `ServerMove` only if the peer cached the public key of the old server actor before (key continuity), and not later than approximately 90 days after the last contact. Operators should keep the old domain as long as possible. | Heuristics for one activity of a draft. |
| [FEP-8b32](https://fediverse.codeberg.page/fep/fep/8b32/) Object Integrity Proofs | DRAFT, many implementations (Mastodon, Fedify, Mitra, Hubzilla, and others) | A signature inside the activity (`eddsa-jcs-2022`). A receiver can check it with no HTTP signature. | A verifier that cannot get the key should ignore the proof. Thus the proof helps after the end of an origin only if the receiver remembers the key. |
| [FEP-c390](https://fediverse.codeberg.page/fep/fep/c390/) Identity Proofs, [FEP-ef61](https://fediverse.codeberg.page/fep/fep/ef61/) Portable Objects | DRAFT, few implementations (Mitra, Streams, Forte, and others) | An identity that a DID key holds and not a domain. | Not usable with most servers. |
| [FEP-7628](https://fediverse.codeberg.page/fep/fep/7628/) Move actor, [FEP-e965](https://fediverse.codeberg.page/fep/fep/e965/) | FINAL (2026-08-26), DRAFT | An account moves to a new actor (`Move`, `movedTo`, `alsoKnownAs`). | The old server must be online. No help after a change of the domain owner. |
| [FEP-d556](https://fediverse.codeberg.page/fep/fep/d556/) Server-Level Actor Discovery Using WebFinger | FINAL (2025-03-15); Mastodon, Mitra, WordPress, and others | WebFinger with the origin of the server as `resource` gives the actor of the server in the link with the relation `https://www.w3.org/ns/activitystreams#Service`. | Discovery only. |
| [FEP-2677](https://fediverse.codeberg.page/fep/fep/2677/) Identifying the Application Actor | DRAFT; the FEP lists application actors of Mastodon, Lemmy, Pleroma, PeerTube, Pixelfed, and others | A link in `/.well-known/nodeinfo` with the relation `https://www.w3.org/ns/activitystreams#Application` gives the application actor. | Discovery only. |
| [FEP-521a](https://fediverse.codeberg.page/fep/fep/521a/) Representing actor's public keys | FINAL (2025-06-14) | An actor can list more than one key as `Multikey` in `assertionMethod`. | Representation only. |
| Hosting guides ([masto.host](https://masto.host/what-happens-when-a-mastodon-server-is-deleted/), [fedi.tips](https://fedi.tips/can-i-re-use-an-old-subdomain-or-domain-when-installing-a-brand-new-fediverse-server/)) | Advice | Do not use a domain again for a new server. | The advice is for the operator. It gives the peer no check. |

The search found no published analysis of an incident where a different party registered the expired domain of a fediverse server. It found no documented rule of a server that reads "a long outage and new keys" as a new server.

## 3. State of This Server (Base Commit `0168b33b`)

### 3.1 The side that receives

| Subject | State |
| :--- | :--- |
| Root of trust | The origin. Fedify verifies the HTTP signature (RFC 9421 first, then draft-cavage), the Linked Data signature, and the object integrity proof. |
| Key memory | Only the key cache of Fedify in the key-value store of the sidecar: 30 days for a good key. On a failed check the sidecar fetches the key again and writes the new key over the old key. It compares nothing and records no event. |
| `claire.db` | No table stores a key, a key ID, or a fingerprint of a remote actor or server. |
| Read of a server | `known_servers.record_read` writes the server actor IRI and the software over the old values. It compares nothing. |
| Return after `unavailable` | The first inbound request with a valid signature ends the state (agent decision A3 of the server management design). The signature is valid against the key that the domain serves **now**. |
| `Delete` of an actor | It removes the follower rows, the contributions that wait, the offers, and the grants. It keeps the follow of this server to the actor, the timeline items, the opinions, the knowledge base follower rows, the follows to its knowledge base actors, and the records of its knowledge bases. |
| `Update` of an actor | It refreshes the inboxes of followers only. |
| `Move`, `movedTo`, `alsoKnownAs` | Not handled. |

### 3.2 Trust that a new owner of a domain gets

Each row below has the IRI or the domain as its key. A party that serves the same IRIs with new keys gets the row with its rights.

| Row | Right of the new party | Weight |
| :--- | :--- | :--- |
| `kf_follows` (this server follows a remote knowledge base actor) | Its `Update` of a document changes the copies in the knowledge bases of this server **without a review** (`src/claire/federation/knowledge/handlers.py::update_document`). | Highest |
| `kf_received_grants` | Automatic offers send documents of the users of this server to the new party. | High |
| `kb_contributions` (remote contributor) | The reputation of the old contributor. | High |
| `federation_following` (accepted follow) | Its posts go into the timelines of the users. An accepted follow goes around `limit`. | Medium |
| `federation_timeline_items`, `federation_opinions` | It can change or delete the cached posts of the old party. | Medium |
| `kf_remote_knowledge_bases`, theme memberships, admin pins | Its content shows in the themes and on the root page under the name of the old party. | Medium |
| `federation_followers`, `kf_kb_followers` | Deliveries continue. The content is public. | Low |
| `kf_grants` | The IRI of a grant is random. Safe if the old data did not leak. | Low |

### 3.3 The own side

| Subject | State |
| :--- | :--- |
| Keys | Each actor has an RSA key and an Ed25519 key in `auth.db` (`actor_keys`). `ensure_actor_keys` does not replace a key. There is no key rotation function. |
| Checks | GF12 checks that the keys decrypt with the master key. GF14 checks that the served public key is the stored key. |
| End of the server | No procedure. The purge of one account sends a `Delete` to its followers and leaves a permanent tombstone (410). |
| Change of the own domain | No handling. |
| Signatures of deliveries | The account federation sends the object integrity proof (Ed25519), the Linked Data signature, and the HTTP signature. The deliveries of the knowledge federation have only the HTTP signature (`KnowledgeDeliveryDeps.sign` in `sidecar/fedify/src/knowledge.ts`). |
| Discovery of the server actor | WebFinger of `acct:` with the name of the server actor. This server answers no request of FEP-d556 and gives no link of FEP-2677. |

## 4. Data Graph of Trust

### 4.1 Now

Each arrow reads "is trusted because of". Each path ends at the party that controls the domain today. No node holds a memory of the party that made the relation.

```mermaid
flowchart TD
  DNS["Party that controls the domain now<br/>(registrar, DNS, TLS certificate)"]
  ORIGIN["Origin https://peer.example"]
  SDOC["Server actor document<br/>served now"]
  ADOC["Actor document<br/>served now"]
  KEYS["Public keys in the documents<br/>served now"]
  CACHE["Fedify key cache<br/>30 days, a failed check fetches again and overwrites"]
  SIG["Signature check of Fedify"]
  IRI["Verified actor IRI"]

  DNS --> ORIGIN
  ORIGIN --> SDOC
  ORIGIN --> ADOC
  SDOC --> KEYS
  ADOC --> KEYS
  KEYS --> CACHE
  CACHE --> SIG
  SIG --> IRI

  subgraph CLAIRE["Rows of this server, key = IRI or domain"]
    KS["federation_known_servers<br/>availability, moderation rule"]
    FOLLOWING["federation_following<br/>posts in timelines"]
    FOLLOWERS["federation_followers, kf_kb_followers<br/>deliveries"]
    KFF["kf_follows<br/>revisions of copies without review"]
    GRANTS["kf_received_grants, kf_grants<br/>automatic offers, contribution rights"]
    CONTRIB["kb_contributions<br/>reputation"]
    CACHED["Timeline items, opinions, remote knowledge bases<br/>shown under the old name"]
  end

  IRI --> KS
  IRI --> FOLLOWING
  IRI --> FOLLOWERS
  IRI --> KFF
  IRI --> GRANTS
  IRI --> CONTRIB
  IRI --> CACHED
```

### 4.2 Proposed

The origin stays the root of trust for a first contact. For a holder that this server knows, the keys that this server saw before are a second condition.

```mermaid
flowchart TD
  DNS["Party that controls the domain now"]
  ORIGIN["Origin https://peer.example"]
  DOCS["Actor documents and keys<br/>served now"]
  SIG["Signature check of Fedify"]
  OBS["Observed key set of the holder"]
  KNOWN["Known keys of the holder<br/>federation_identity_keys"]
  CMP{"Does the observed set<br/>contain a known key?"}
  FIRST["First observation:<br/>the keys become known keys"]
  CONT["Continuous:<br/>new keys join the known keys"]
  BREAK["Identity break:<br/>event, state changed"]
  STOP["Exchange with the holder or the domain stops<br/>all rows stay"]
  ADMIN{"Server administrator"}
  SAME["Same server:<br/>the observed keys become known keys"]
  NEW["New server:<br/>purge of the data of the old party"]
  ROWS["Rows of this server<br/>key = IRI or domain"]

  DNS --> ORIGIN --> DOCS --> SIG --> OBS --> CMP
  KNOWN --> CMP
  CMP -- "no known keys" --> FIRST --> ROWS
  CMP -- "yes" --> CONT --> ROWS
  CMP -- "no" --> BREAK --> STOP --> ADMIN
  ADMIN -- "same" --> SAME --> ROWS
  ADMIN -- "new" --> NEW
```

### 4.3 New data

```mermaid
erDiagram
  federation_known_servers ||--o{ federation_identity_holders : "has holders"
  federation_identity_holders ||--|{ federation_identity_keys : "has keys"
  federation_known_servers ||--o{ federation_identity_events : "has history"
  federation_identity_holders ||--o{ federation_identity_events : "is subject of"
  federation_identity_holders ||--o{ relation_rows : "holder_iri = actor IRI"

  federation_known_servers {
    text domain PK
    text availability "exists: available, failing, unavailable"
    text identity_state "new: unobserved, continuous, changed"
    real identity_changed_at "new"
    text identity_change_reason "new"
    real identity_confirmed_at "new"
    int identity_confirmed_by "new: account of the administrator"
  }
  federation_identity_holders {
    text holder_iri PK
    text domain FK
    text kind "server, actor, kb"
    text state "continuous, changed"
    real changed_at
    real first_seen_at
    real last_seen_at
  }
  federation_identity_keys {
    text holder_iri FK
    text thumbprint "RFC 7638, SHA-256"
    text key_id
    text algorithm "rsa, ed25519"
    text public_jwk
    text status "known, superseded, unconfirmed"
    real first_seen_at
    real last_seen_at
  }
  federation_identity_events {
    int id PK
    text domain FK
    text holder_iri
    text kind
    text detail
    real at
    int account_id "administrator, for a decision"
  }
  relation_rows {
    text actor_iri "federation_following, federation_followers, kf_follows, kf_kb_followers, kf_received_grants, kb_contributions"
  }
```

### 4.4 Identity state of a known server

```mermaid
stateDiagram-v2
  [*] --> unobserved
  unobserved --> continuous: first observation of a holder of the domain
  continuous --> continuous: observed set contains a known key
  continuous --> changed: break of the server holder
  continuous --> changed: breaks of two actor holders in 30 days
  continuous --> changed: return after unavailable and no holder shows a known key
  changed --> continuous: administrator decides Same server
  changed --> [*]: administrator decides New server, purge
```

### 4.5 The takeover of a domain with this design

```mermaid
sequenceDiagram
  participant Old as Old party at peer.example
  participant Claire as This server
  participant New as New party at peer.example
  participant Admin as Server administrator

  Old->>Claire: Signed requests
  Note over Claire: Known keys K of the server actor and of the actors
  Old--xClaire: The server goes away
  Note over Claire: Deliveries fail for 7 days, the state is unavailable
  New->>Claire: Request with a valid signature of a new key
  Claire->>New: Read the server actor and the known actors
  New-->>Claire: Documents with new keys, or 404
  Note over Claire: No holder shows a key of K. Identity break.
  Claire-->>New: Refusal, reason identity_changed
  Claire->>Admin: Notification with the event history
  alt Same server (a restore that lost the keys)
    Admin->>Claire: Same server
    Note over Claire: The new keys become known keys, the exchange starts again
  else New server
    Admin->>Claire: New server
    Note over Claire: Purge of the data of the old party. The domain starts as a new known server.
  end
```

## 5. Review of the Ways to Apply

| Way | What it gives | Cost | Judgement |
| :--- | :--- | :--- | :--- |
| W0. No change (the practice of the network) | Nothing. | None. | The weight of Section 3.2 is larger for this server than for a server of posts only: `kf_follows` changes documents in knowledge bases without a review. |
| W1. Key continuity: remember, detect, stop, administrator decides | Detection of a takeover and of a restore without keys, for each server software. No change of the protocol. Other servers see nothing new. | Two to three tables, one more field in the inbound events, one console card. No own cryptography. | **Proposed.** It is the rule of FEP-a427 for one activity, applied to all trust. |
| W2. Identity proofs with DID keys between Claire servers (FEP-c390, FEP-8b32) | An identity that stays through a domain change. | A new key type and its management, drafts that can change, value only between Claire servers. | Not in this design. Section 12, OP7. |
| W3. FEP-a427 (signed manifest of a server move) | An orderly domain change. | A draft with no implementation. | Wait. Section 12, OP6. |
| W4. Automatic judgement with no administrator (a break purges at once) | No work for the administrator. | A restore that lost the keys destroys the relations of users. Detection becomes a way to attack. | Rejected. A purge has no undo. |

### 5.1 Recommendation about the FEPs

This is a recommendation of the agent. The owner did not decide it.

| FEP | Status | Recommendation |
| :--- | :--- | :--- |
| FEP-d556 | FINAL | **Apply.** As a client, to find the server holder of other software (Section 8.2). As a server, to answer for the own server actor, so that other servers find the holder of this server. Cost: one WebFinger answer and one lookup. |
| FEP-8b32 | DRAFT, in wide use | **Extend.** This server sends it in the account federation. The deliveries of the knowledge federation get the proof too (unit IC7), because the check of Section 10.2 needs a signature inside the activity. |
| FEP-521a | FINAL | Applied (keys as `Multikey` in `assertionMethod`). Section 10.1 uses it for an overlap of keys. |
| FEP-fe34 | DRAFT | Applied as the base of R11. No new work. |
| FEP-7628 | FINAL | **A separate design.** This server does not handle `Move`. It is the orderly move of an account that Mastodon-compatible servers use. It does not answer the question of this design, and its handling changes follows of users, which is a decision of the owner. |
| FEP-2677 | DRAFT | Use it only as the second lookup of the server holder. Do not publish it now. |
| FEP-a427 | DRAFT, no implementation | Wait. This design takes its rule of key continuity as local behaviour, which needs no agreement with other servers. |
| FEP-c390, FEP-ef61 | DRAFT, few implementations | Do not apply now (OP7). |

### 5.2 Limit of W1

W1 has one limit that no design can remove: key continuity starts at the first observation. A takeover before this server saw a key of the domain cannot be detected. Thus the record of keys (unit IC1) has value from the day that it runs, also with no effect connected.

## 6. Decisions of the Agent (for owner review)

| ID | Decision | Reason |
| :--- | :--- | :--- |
| IA1 | The origin stays the root of trust. A first contact with a domain needs nothing more than today. | Conformance with the network. A stricter first contact would cut this server off. |
| IA2 | This server stores public keys and compares them. Fedify does each signature check. This server adds no signature code. | The rule to delegate security code to maintained software. |
| IA3 | A key is compared by its RFC 7638 thumbprint (SHA-256 of the public JWK), not by its key ID. | A new party can serve a new key with the old key ID. |
| IA4 | Each actor with a verified, accepted request becomes a holder. A relation is not a condition. | One rule at one place. The first observation comes as early as possible (limit of W1). |
| IA5 | Continuity needs one known key in the observed key set. Then new keys become known keys and absent keys become `superseded`. | An actor that adds an Ed25519 key next to its RSA key, or that changes a key with an overlap, stays continuous with no work. |
| IA6 | A break deletes nothing. It stops the exchange and waits for the administrator. | W4. |
| IA7 | A break of one actor stops the exchange with that actor only. The domain becomes `changed` on a break of the server holder, on breaks of two different actors in 30 days, or on a return after `unavailable` where no holder shows a known key. | One account that changed its key is not a takeover. A takeover changes all keys. |
| IA8 | After `unavailable`, a verified inbound request restarts the deliveries only after the continuity check. This changes the agent decision A3 of the server management design. | The state `unavailable` is the exact moment of the scenario of the owner. A3 trusts the key that the domain serves now. |
| IA9 | "New server" is the purge of the server management design (SD4). It makes no second deletion code. | One deletion path. The domain then starts as a new known server with new known keys. |
| IA10 | A moderation rule stays through a break and through each decision. | A rule is for the domain, and the domain did not change. |
| IA11 | This server pins no key for longer than its own knowledge: `superseded` and `unconfirmed` keys stay for the history, and a holder with no relation and no contact for 400 days is removed with its keys. | Bound of the table. The number of days is a proposal. |
| IA12 | The own side gets an orderly end of the server (Section 10.2) before a key rotation (Section 10.1). | The end of a server is the scenario of the owner. Nothing needs a rotation now. |

## 7. Terms

| Term | Meaning |
| :--- | :--- |
| Holder | An actor IRI whose keys this server remembers. Kinds: `server` (the actor of a server), `actor` (an account), `kb` (a knowledge base actor). |
| Server holder | For a Claire server, `{origin}/ap/actors/server`. For other software, the application actor of the server when one is found (Section 8.2). |
| Known key | A public key that this server saw in the actor document of a holder while the holder was continuous. |
| Observed key set | The keys in the actor document of a holder at the time of a request or a read: `publicKey` and `assertionMethod`. |
| Identity break | An observed key set of a holder that contains no known key of that holder. |
| Identity state | Of a known server: `unobserved`, `continuous`, `changed`. Of a holder: `continuous`, `changed`. |

The word "pin" is not used for a key: the admin pin of a theme membership has that word.

## 8. Known Keys

### 8.1 Data

`claire.db`, next free schema version. The migration only creates tables and columns. It sets `identity_state = 'unobserved'` for each known server.

| Table or column | Content |
| :--- | :--- |
| `federation_identity_holders` | `holder_iri` (primary key), `domain`, `kind`, `state`, `changed_at`, `first_seen_at`, `last_seen_at`. |
| `federation_identity_keys` | `holder_iri`, `thumbprint` (the two are the primary key), `key_id`, `algorithm`, `public_jwk`, `status` (`known`, `superseded`, `unconfirmed`), `first_seen_at`, `last_seen_at`. |
| `federation_identity_events` | `id`, `domain`, `holder_iri` (empty for an event of the server), `kind`, `detail` (JSON), `at`, `account_id`. Kinds: `first_seen`, `key_added`, `key_superseded`, `key_break`, `server_changed`, `server_actor_changed`, `software_changed`, `returned`, `confirmed_same`, `actor_confirmed_same`, `actor_removed`, `retired`. |
| `federation_known_servers` | New columns `identity_state`, `identity_changed_at`, `identity_change_reason` (`server_key_break`, `actor_key_breaks`, `return_without_known_key`), `identity_confirmed_at`, `identity_confirmed_by`. |

A purge of a server (SD4) deletes the holders, keys, and events of the domain with the row of the server.

### 8.2 Observation

1. **Inbound request.** The sidecar adds the key set of the actor to the actor object of each inbound event: `keys: [{id, algorithm, jwk}]`. The sidecar has the actor document at that time. Fedify exports each key as a JWK. The same field goes with the signer of a signed request to the knowledge inbox, where the signer can be the server actor of the origin.
2. **Read of a server.** The read of a known server adds the key set of the server actor to its result. For other software the read looks for the actor of the server: FEP-d556 first (WebFinger with the origin as `resource`), then the link of FEP-2677 in `/.well-known/nodeinfo`, which the read fetches already. A server with no such actor has no server holder. This server answers FEP-d556 for its own server actor.
3. **Comparison.** `inbound_peer_refusal` in `src/claire/api/federation_routes.py` is the common point of the account federation and the knowledge federation. The comparison runs there, after the check of the moderation rule and before each effect. `known_servers.record_read` runs the same comparison for the server holder.
4. **Writes.** A comparison that finds no difference writes only when `last_seen_at` is older than one day.
5. A request that a moderation rule refuses is not an observation.

### 8.3 Comparison

Let K be the known keys of the holder (status `known`) and O the observed key set, by thumbprint. An empty O (a document with no readable key) is not an observation.

| Case | Result |
| :--- | :--- |
| No holder row | A holder row with state `continuous`. Each key of O becomes `known`. Event `first_seen`. The identity state of the server goes from `unobserved` to `continuous`. |
| K and O share a key | Continuous. Each key of O that is not in K becomes `known` (event `key_added`). Each key of K that is not in O becomes `superseded` (event `key_superseded`). |
| K and O share no key | Identity break. The holder state becomes `changed`. K stays. Each key of O is stored as `unconfirmed`. Event `key_break`. Section 9 gives the effect. |
| Holder is `changed`, and O contains a key of K | The old party is there again. The holder state becomes `continuous` and the `unconfirmed` keys are removed. Event `returned`. |

A signed rotation (an `Update` of the actor that carries the new key and that the old key signs) can be a later evidence of continuity. It needs the key that verified the request from Fedify. Section 13 has the pin.

## 9. Break and Effect

### 9.1 Break of one actor

1. Inbound activities of the actor are refused with the reason `identity_changed`. The inbox journal and the diagnostics of the sidecar record the reason.
2. No delivery goes to the inboxes of the actor. No automatic offer goes to it.
3. An `Update` of a document from a knowledge base actor in this state revises nothing.
4. Each row of the actor stays.
5. The administrator sees the break in the detail of the known server and decides:
   - **Same actor**: the `unconfirmed` keys become `known`, the old keys become `superseded`, and the holder state becomes `continuous`.
   - **New actor**: this server removes the relations of the actor with the code that handles a `Delete` of an actor. That code must become complete first (Section 3.1, unit IC5). The holder row and its keys are removed. The next request of the IRI makes a new holder.

### 9.2 Break of the server

The identity state of the known server becomes `changed` (with the time and the reason) on one of the three triggers of IA7. Then, until a decision:

1. No delivery to the domain. The tasks that wait for it end, as for `unavailable`.
2. Each inbound request of the domain is refused with the reason `identity_changed`. The contact is recorded (SD2).
3. No read of the domain: no read of its knowledge bases, no request for its renditions, no entry in the knowledge federation connections of the root page.
4. Each row of the domain stays. Posts and documents that this server has already stay visible.
5. The administrators get a notification.

The administrator decides in the console:

- **Same server**: for each holder of the domain the `unconfirmed` keys become `known` and the old keys become `superseded`. The state becomes `continuous`, with the time and the account of the administrator. Event `confirmed_same`.
- **New server**: the purge of the server management design. The dialog of the purge shows the counts. After the purge the next contact of the domain makes a new known server with the state `unobserved`.

### 9.3 Signals that are not a break

A changed software name, a changed server actor IRI, and an inbound request after a long silence are events in the history (`software_changed`, `server_actor_changed`). They change no state. A server can change its software and keep its keys.

### 9.4 Return after `unavailable`

Today: the first verified inbound request ends `unavailable`. With this design:

1. A verified inbound request from a domain that is `unavailable` starts a continuity check before the deliveries restart: this server reads the server holder and a maximum of five actor holders of the domain that have a relation and the most recent contact.
2. One holder shows a known key: the deliveries restart as today. Event `returned`.
3. The domain has known keys and no holder shows one (new keys, 404, or 410): the identity state becomes `changed` with the reason `return_without_known_key`.
4. The domain has no known key: as today.
5. The request that started the check gets its answer after the check. A check that cannot finish (network error) keeps `unavailable`, and the next request starts it again.

## 10. The Own Side

### 10.1 Key rotation (later unit)

A Claire server that remembers keys reads a key change with no overlap of another Claire server as a break. Thus a rotation of this server must be: add the new key to the actor document next to the old key, send an `Update` of the actor, and remove the old key after an overlap that is longer than the key cache time of Fedify (30 days). No rotation function exists now and nothing needs one now.

### 10.2 Orderly end of a server

A command of the server administrator (the name is an implementation pin) ends the federation of a server for all time:

1. It sends a `Delete` of each actor (accounts, knowledge base actors, and the server actor last) to the shared inbox of each known server. Each activity has the object integrity proof and the Linked Data signature that the sidecar makes today for the account federation. The `Delete` of a knowledge base actor needs them too (Section 3.3).
2. After that, each ActivityPub address of the server answers 410 with a `Tombstone`.
3. The manual tells the administrator to keep the domain as long as possible and to not use it for a new server.

The side that receives: an origin that is gone cannot serve a key. Fedify then reports the request as not verified (`keyFetchError`). In that case, and only for a `Delete` of an actor by itself, the sidecar checks the proof or the Linked Data signature with Fedify against the **known keys** of the holder, which Claire gives to the sidecar. A good check handles the `Delete` and writes the event `retired`. This is the practice of Mastodon (Section 2.3) with a key memory that has no 30-day limit.

### 10.3 Change of the own domain

Not in this design (Section 12, OP6).

## 11. Console

The detail of a known server (`/admin/federation`, tab of the known servers) gets one subcard "Identity", made with the console components of `AGENTS.md`:

- the identity state with its time and reason;
- the holders with their known, superseded, and unconfirmed keys (algorithm, the first 16 characters of the thumbprint, first and last time);
- the event history;
- the actions "Same server" and "New server" while the state is `changed`, and "Same actor" and "New actor" for a holder in that state.

The list of the known servers gets a badge and a filter for `changed`. Each text is a catalog key in English and Korean from the start.

## 12. Open Points

| ID | Question | Proposal |
| :--- | :--- | :--- |
| OP1 | While a server is `changed`, is each inbound request refused, or only a request that uses an old relation? | Each request. The second choice needs a list of each code path that uses a relation, and one path that is not in the list is a hole. |
| OP2 | The thresholds of IA7: two actors in 30 days, five holders in the check of a return. | As written. The numbers are estimates with no data. The record of unit IC1 gives data before unit IC3 connects an effect. |
| OP3 | "New server" deletes the copies of documents that reviewers accepted from the old party (open point OP1 of the server management design). | The decision there applies here. |
| OP4 | Does the account that follows an actor get a notice of a break of that actor, as a messenger shows a changed safety number? | Later. The administrator view first. |
| OP5 | Are Section 10.1 and Section 10.2 built with this design or later? | Section 10.2 with this design (units IC6 and IC7). Section 10.1 when a need comes. |
| OP6 | Change of the own domain, and FEP-a427 when it gets implementations. | Wait. Read the status of the FEP again before a design. |
| OP7 | Identity proofs with DID keys between Claire servers (W2). | An idea. It goes to `docs/ideas/` only if the owner wants it kept. |
| OP8 | A server holder for software that is not Claire needs one more read (WebFinger of FEP-d556) for each read of a server (Section 8.2, item 2). | Build it in unit IC2 and measure which software gives an actor of the server. |
| OP9 | Handling of `Move` (FEP-7628). | A separate design, if the owner wants it (Section 5.1). |

## 13. Work Units

| Unit | Content | Effect on the exchange |
| :--- | :--- | :--- |
| IC1 | Tables, the field `keys` of the internal contract, comparison, events. | None. Record only. |
| IC2 | Server holder: keys in the read of a server, the actor of a server of other software (FEP-d556, then FEP-2677), the answer of this server to FEP-d556. | None. |
| IC3 | Identity state of a known server, triggers, console subcard, badge, filter, notification, the decisions "Same server" and "Same actor". | A break is visible. |
| IC4 | Effect of `changed` for an actor and for a server (Sections 9.1 and 9.2), the decision "New server". | The exchange stops on a break. |
| IC5 | Return after `unavailable` (Section 9.4). Complete handling of a `Delete` of an actor, and the decision "New actor". | A3 changes. |
| IC6 | Check of a `Delete` of an actor against known keys (Section 10.2, the side that receives). | |
| IC7 | Orderly end of a server (Section 10.2, the side that sends). The deliveries of the knowledge federation get the object integrity proof. | |
| IC8 | Key rotation (Section 10.1). Signed rotation as evidence (Section 8.3). | Later. |

Each unit that adds a feature has a minimum of one end-to-end test. IC4 and IC5 need a test with two real sidecars where the second server starts again with new keys at the same address.

## 14. Implementation Pins

| Subject | Pin |
| :--- | :--- |
| Schema | The next free version of `claire.db` (77 on 2026-12-08). The migration finishes by itself, keeps data that it does not expect, and does not stop the start. |
| Internal contract | The next version (`1.30` on 2026-12-08): `keys` in the actor object of an inbound event and in the result of a server read; the refusal reason `identity_changed`; a route that gives the known keys of a holder to the sidecar (IC6). |
| Thumbprint | RFC 7638 with SHA-256 over the public JWK that Fedify exports (`exportJwk`). The function is in one module of Claire. It is a hash and not a signature check. |
| Fedify functions to confirm at implementation (2.4.6) | `exportJwk`; the key that verified a request inside an inbox listener (needed only for a signed rotation, IC8); `verifyProof` and `verifyJsonLd` with a `KeyCache` that returns the known keys, called from `onUnverifiedActivity`, whose handler can return a `Response` (IC6). If one of them is not available, the unit that needs it waits. No own signature code replaces it. |
| Common point | `inbound_peer_refusal` and `known_servers.record_read`. No path of a local account goes around them (RD30: the same server is another server). |
| Development network | A scenario that starts a server again with an empty `auth.db` at the same address. |
