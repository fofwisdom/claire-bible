// Client for the Claire internal federation API (design Sections 6.1 and 6.2).
//
// Each request has a timestamp header, a nonce header, and a signature header. The signature is HMAC-SHA256 with the service key over:
//   {audience}\n{METHOD}\n{request target}\n{timestamp}\n{nonce}\n{SHA-256 of the body, lowercase hex}
// The audience is the label of the direction: AUDIENCE_FEDERATION_API for a request of the sidecar to Claire, AUDIENCE_SIDECAR for a request of Claire to the sidecar. A request that is signed for one direction is not valid in the other. The nonce is 16 random bytes as 32 lowercase hex digits; the verifier accepts each nonce one time while the timestamp is fresh (NonceCache).
// The Python side is src/claire/api/federation_internal.py. The contract fixtures are in tests/fixtures/federation_contract/.
//
// Each response is checked against a sealed shape: an absent field, an extra field, or a wrong type is an error.

export const CONTRACT_VERSION = "1.42";
export const INTERNAL_PREFIX = "/internal/federation/v1";
export const TIMESTAMP_HEADER = "x-claire-timestamp";
export const SIGNATURE_HEADER = "x-claire-signature";
export const NONCE_HEADER = "x-claire-nonce";
// The audience of a request of the sidecar to the Claire internal federation API.
export const AUDIENCE_FEDERATION_API = "claire-federation-api";
// The audience of a request of Claire to the /internal/* paths of the sidecar.
export const AUDIENCE_SIDECAR = "fedify-internal";
export const MAX_REQUEST_AGE_SECONDS = 60;
// The verifier keeps each accepted nonce until the timestamp of its request is stale. With this number of fresh nonces, it refuses new requests until some nonces are stale.
export const MAX_NONCE_CACHE_ENTRIES = 100_000;
export const SERVER_ACTOR_ID = "server";
export const SCRIPTORIUM_ACTOR_ID = "scriptorium";

// The host name is a placeholder. The transport sends the request to the Unix socket.
const BASE_URL = "http://claire.internal";

export type Transport = (request: Request) => Promise<Response>;

export interface ServerConfig {
  contract_version: string;
  canonical_origin: string;
  handle_host: string;
  mode: "single" | "network";
  software: { name: string; version: string };
  trusted_proxies: string[];
  federated_actors: number;
  local_posts: number;
  local_comments: number;
  limits: { inbox_body_bytes: number };
  // Entity tag of the server-rules response (contract 1.29). Read the lists again when this value changes.
  server_rules_etag: string;
  // Development only (contract 1.8): Fedify can read documents at private addresses. Claire gives true only in the development environment with CLAIRE_ALLOW_PRIVATE_NETWORKS on.
  allow_private_addresses: boolean;
}

export interface ActorMedia {
  url: string;
  media_type: string;
  width: number | null;
  height: number | null;
  blurhash: string | null;
  digest_multibase: string | null;
}

export interface ActorField {
  name: string;
  value: string;
}

export interface ActorRecord {
  public_id: string;
  username: string;
  display_name: string;
  activated_at: number | null;
  updated_at: number;
  profile_url: string;
  discoverable: boolean;
  indexable: boolean;
  summary: string | null;
  icon: ActorMedia | null;
  image: ActorMedia | null;
  fields: ActorField[];
  // Contract 1.36 (FNU3a): FEP-ef61 portable DID identity, preserved origin path, gateways, aliases, and migration target.
  portable_did: string | null;
  portable_actor_path: string | null;
  gateways: string[];
  aliases: string[];
  moved_to: string | null;
  // Contract 1.40: when true, public AP followers/following collections expose totalItems only.
  hide_collections: boolean;
}

export interface AgentActorRecord {
  public_id: string;
  handle_local: string;
  display_name: string;
  owner_public_id: string;
  owner_username: string;
  model_name: string;
  client_kind: string;
  persona_summary: string;
  status: "active" | "paused";
  created_at: number;
  updated_at: number;
  fields: ActorField[];
}

export interface ScribeDeliveryRecipient {
  actor_iri: string;
  inbox_iri: string;
  shared_inbox_iri: string | null;
}

export interface ScribeDeliveryResponse {
  kind: "scriptorium_post" | "scribe_entry" | "not_scribe";
  federation_scope: "local_only" | "external_allowed";
  scribe_state: "disabled" | "active" | "terminated" | "none";
  visibility: "public" | "unlisted" | "followers" | "kb";
  kb_number: string | null;
  kb_actor_iri: string | null;
  followers: ScribeDeliveryRecipient[];
}

export interface ScribeInboundCheckRequest {
  target_kind: "scriptorium" | "agent" | "kb" | "object";
  target_id: string;
  signer_actor_iri: string;
  activity_type?: string;
}

export interface ScribeInboundCheckResponse {
  allowed: boolean;
  reason: "scribe_external_disabled" | "scribe_terminated" | "scribe_disabled" | "not_found" | "blocked_domain" | null;
}

export interface ActorKey {
  alg: "rsa2048" | "ed25519" | "portable_ed25519";
  public_jwk: Record<string, string>;
  private_jwk: Record<string, string>;
}

export interface ActorKeys {
  public_id: string;
  keys: ActorKey[];
}

// The party that answered a self-check request (FEDERATION_GO_LIVE_DESIGN.md Section 5, contract 1.13).
export type AnswerParty = "sidecar" | "sidecar_other" | "claire" | "cdn_challenge" | "cdn_block" | "cdn_error" | "intermediary" | "none";
export type AnswerError = "dns" | "tls" | "connect" | "timeout" | "other";
// not_routed: the answer did not come from this sidecar. answer_not_live: the answer has the marker of this sidecar, but this sidecar did not get the request.
export type ProbeProblem = "not_routed" | "path_changed" | "host_changed" | "answer_not_live" | "signature_invalid";

// One failed self-check request.
export interface ProbeAnswer {
  path: string;
  problem: ProbeProblem;
  party: AnswerParty;
  status: number | null;
  error: AnswerError | null;
  via_cdn: "cloudflare" | null;
  server: string | null;
  media_type: string | null;
  mitigation: string | null;
  // The path and the query that this sidecar got (problem path_changed).
  received: string | null;
}

export interface SignedSelfCheck {
  result: "ok" | "failed" | null;
  answer: ProbeAnswer | null;
}

export interface KnowledgeSelfCheck {
  checked_at: number | null;
  failed_paths: string[] | null;
  // The records of the failed GET requests, 8 at most.
  answers: ProbeAnswer[];
  // One signed POST for each signature form that a delivery of Fedify uses.
  signed: { draft_cavage: SignedSelfCheck; rfc9421: SignedSelfCheck };
}

export interface PublicSelfCheck {
  ok: boolean | null;
  checked_at: number | null;
  answer: ProbeAnswer | null;
}

export interface PublicHostAddress {
  address: string;
  class: "loopback" | "private" | "global";
}

// The addresses that the host of the public origin has for this process.
export interface PublicHost {
  host: string;
  addresses: PublicHostAddress[];
  error: "dns" | null;
}

export type DeliveryFailureClass = "dns" | "tls" | "timeout" | "http_4xx" | "http_5xx" | "other";

// Requests of other servers and deliveries to them in the last `window_seconds` seconds, from the memory of this process.
export interface Traffic {
  window_seconds: number;
  inbound_verified: { count: number; hosts: number; last_at: number | null };
  inbound_rejected: { count: number; last_at: number | null };
  deliveries: { succeeded: number; failed: Record<DeliveryFailureClass, number>; last_success_at: number | null };
}

// The diagnostic records of the federation traffic (contract 1.26, diagnostics.ts), from the memory of this process, newest first.
export type InboxKind = "shared" | "personal" | "kb";
export type SignatureForm = "draft-cavage" | "rfc9421";
export type DeliveryError = "timeout" | "dns" | "tls" | "connect" | "not_permitted" | "other";

// One outbound inbox POST: one knock of one attempt. `status` is the HTTP status, or null with `error` when no answer came.
export interface DeliveryRecord {
  at: number;
  host: string | null;
  inbox: "shared" | "personal";
  kind: "account" | "knowledge";
  type: string | null;
  activity_id: string | null;
  actor: string | null;
  object_id: string | null;
  signature: SignatureForm | null;
  status: number | null;
  error: DeliveryError | null;
  knock: 1 | 2;
  attempt: number;
}

// One inbound request that failed the signature check.
export interface InboundRejection {
  at: number;
  host: string | null;
  inbox: InboxKind | null;
  type: string | null;
  reason: string;
  signature: SignatureForm | null;
}

export interface InboundRejectionCount {
  host: string | null;
  reason: string;
  type: string | null;
  count: number;
  last_at: number;
}

// One verified inbound activity that the sidecar dropped or blocked, or that Claire did not accept.
export interface InboundDecisionRecord {
  at: number;
  host: string | null;
  inbox: InboxKind | null;
  type: string | null;
  decision: "dropped" | "blocked" | "rejected" | "ignored" | "refused" | "failed";
  reason: string | null;
  recipient: string | null;
  object_id: string | null;
}

export interface Diagnostics {
  window_seconds: number;
  deliveries: DeliveryRecord[];
  inbound_rejections: InboundRejection[];
  inbound_rejected_by: InboundRejectionCount[];
  inbound_decisions: InboundDecisionRecord[];
}

export interface LoopState {
  running: boolean;
  progress_at: number | null;
  error: string | null;
  error_at: number | null;
}

export interface HeartbeatLoops {
  knowledge_reads: LoopState;
  knowledge_exchange: LoopState;
}

export interface Heartbeat {
  contract_version: string;
  sidecar_version: string;
  queue_depth: number;
  // The random value of this sidecar process (the header X-Claire-Fedify-Server of each answer).
  marker: string;
  public_host: PublicHost;
  self_check: PublicSelfCheck;
  knowledge_self_check: KnowledgeSelfCheck;
  loops: HeartbeatLoops;
  traffic: Traffic;
  diagnostics: Diagnostics;
}

export interface HeartbeatReply {
  contract_version: string;
}

// One inbound activity that Fedify verified (design Section 6.3).
// type is the type of the activity. object_iri is the ID of its object. For an Undo, object_type is the type of the activity that is undone and object_iri is the object of that activity.
// target_iri is the target collection ID for Add/Remove, poll IRI for votes, or target actor IRI for Move (null otherwise).
// object_iris and report_content hold Flag report targets and comment (contract 1.32), and are [] / null for other activities.
// recipient_public_id is the actor of the inbox that got the activity, or null for the shared inbox.
export interface ActorProfileSummary {
  handle?: string | null;
  name?: string | null;
  actor_type?: "Person" | "Group" | "Service" | "Application" | "Organization" | null;
  url?: string | null;
  icon?: string | null;
  image?: string | null;
  locked?: boolean;
  indexable?: boolean;
  gateways?: string[];
}

export interface InboxActor {
  iri: string;
  inbox: string;
  shared_inbox: string | null;
  profile?: ActorProfileSummary | null;
}

export interface InboxEvent {
  event_id: string;
  type: string;
  object_type: string | null;
  recipient_public_id: string | null;
  actor: InboxActor;
  object_iri: string | null;
  target_iri: string | null;
  object_iris: string[];
  report_content: string | null;
  vote_option: string | null;
  verified_by: "http-signature" | "ld-signature" | "object-integrity-proof";
}

// reply "accept": send Accept(Follow). "rejected": send Reject for a Follow and drop other types. "ignored": drop the activity and count it.
export interface InboxDecision {
  decision: "accepted" | "rejected" | "ignored";
  reply: "accept" | null;
  // reports_rejected (contract 1.29): a Flag of a domain with the option "reject reports".
  reason: "invalid_actor" | "blocked_domain" | "not_an_actor" | "recipient_mismatch" | "unsupported_type" | "no_object" | "reports_rejected" | "scribe_external_disabled" | "scribe_terminated" | null;
}

export interface FollowerItem {
  id: string;
  actor_iri: string;
  inbox_iri: string;
  shared_inbox_iri: string | null;
}

// items are newest first. next_max_id is the cursor of the next page, or null when this page is not full.
export interface FollowersPage {
  public_id: string;
  total: number;
  items: FollowerItem[];
  next_max_id: string | null;
}

export interface FollowingItem {
  id: string;
  actor_iri: string;
}

// items are newest first. next_max_id is the cursor of the next page, or null when this page is not full.
export interface FollowingPage {
  public_id: string;
  total: number;
  items: FollowingItem[];
  next_max_id: string | null;
}

export interface PrivateAllowlistRule {
  host: string;
  include_subdomains: boolean;
}

export type PrivateBlockedContext = "fetch" | "delivery" | "webfinger" | "key_fetch";

export interface PrivateBlockedItem {
  host: string;
  parent_host: string;
  context: PrivateBlockedContext;
  count: number;
  last_at: number;
}

export interface PrivateBlockedResult {
  stored: number;
  skipped: number;
}

// The largest number of blocked-subdomain items in one report (contract 1.39).
export const PRIVATE_BLOCKED_REPORT_MAX = 50;

// The rules for other servers (contract 1.29, extended in contract 1.39 with private_allowlist). Each domain is lowercase ASCII.
// suspended and reject_media: a rule of a domain also applies to its subdomains. unavailable and purged: exact hosts.
export interface ServerRules {
  suspended: string[];
  unavailable: string[];
  reject_media: string[];
  // The hosts that an administrator purged, with the time of the purge.
  purged: PurgedHost[];
  // The FQDNs permitted to resolve to RFC 1918, CGNAT, or IPv6 ULA addresses.
  private_allowlist: PrivateAllowlistRule[];
}

export interface PurgedHost {
  host: string;
  at: number;
}

// The sum of the inbound requests of one host that the sidecar refused for one reason (design Section 6.2). verified true: the signature was valid, and a rule refused the request. verified false: the signature check failed.
export interface ServerContact {
  host: string;
  reason: string;
  verified: boolean;
  count: number;
  last_at: number;
}

export interface ServerContactsResult {
  stored: number;
  skipped: number;
}

// The sum of the delivery attempts to one host since the last report (design Section 7.2). last_error is the HTTP status as text, or an error class.
export interface DeliveryResult {
  host: string;
  succeeded: number;
  failed: number;
  last_success_at: number | null;
  last_failure_at: number | null;
  last_error: string | null;
}

// unavailable: the hosts that this report made unavailable.
export interface DeliveryResultsRecorded {
  recorded: number;
  unavailable: string[];
}

// One inbox that Fedify gave up (design Section 7.4). status is the HTTP status, or null when no answer gave the failure.
export interface DeliveryGone {
  inbox: string;
  status: number | null;
  reason: "http" | "circuit-breaker-ttl";
  actor_ids: string[];
}

// The largest number of items in one report of contacts or of delivery results.
export const REPORT_ITEMS = 200;

// One outbound task with a lease (design Section 9.3). actor_public_id is the actor that sends the activity.
export interface OutboxTask {
  id: number;
  kind: "create" | "update" | "delete" | "update_actor" | "delete_actor" | "move";
  actor_public_id: string;
  object_public_id: string | null;
  created_at: number;
  lease_until: number;
}

// One task of the client outbox (contract 1.3, unit FP4-3; extended in contract 1.32 for block, unblock, and flag).
// follow: target is the handle or IRI that the owner gave, following_id is the number of the follow.
// undo_follow: target is the actor IRI. reject_follow: target is the actor IRI of a removed follower.
// block / unblock: target is the actor handle or IRI, following_id is the block record ID.
// flag: actor_public_id is SERVER_ACTOR_ID ("server") for minimal disclosure, target is the remote actor, object_iris are reported IRIs, content is the report comment.
export interface ClientTask {
  id: number;
  kind: "follow" | "undo_follow" | "reject_follow" | "block" | "unblock" | "flag" | "vote";
  actor_public_id: string;
  target: string;
  following_id: string | null;
  object_iris: string[];
  content: string | null;
  created_at: number;
  lease_until: number;
}

// The actor of a follow or block task that the sidecar resolved.
export interface ResolvedActor {
  iri: string;
  type: "Person" | "Group" | "Service" | "Application" | "Organization";
  inbox: string;
  shared_inbox: string | null;
  name: string | null;
  handle?: string | null;
  url?: string | null;
  icon?: string | null;
  image?: string | null;
  locked?: boolean;
  indexable?: boolean;
}

// The author or the announcer of a remote object. handle is @name@host from the actor document.
export interface TimelineActor {
  iri: string;
  name: string | null;
  handle: string | null;
  icon?: string | null;
  url?: string | null;
  type?: "Person" | "Group" | "Service" | "Application" | "Organization" | null;
  locked?: boolean;
  gateways: string[];
}

export type MediaKind = "image" | "video" | "audio";

export interface TimelineAttachment {
  kind: MediaKind | null;
  url: string;
  media_type: string | null;
  name: string | null;
  width: number | null;
  height: number | null;
  blurhash: string | null;
  poster_url: string | null;
  duration: number | null;
}

export interface PollOption {
  title: string;
  votes_count: number;
}

export interface PollData {
  multiple: boolean;
  options: PollOption[];
  voters_count: number | null;
  closed_at: number | null;
  closed: boolean;
}

export type Visibility = "public" | "unlisted" | "followers" | "direct" | "kb";

// True for visibilities whose ActivityPub objects and hashlinks are publicly fetchable without HTTP Signature authorization.
export function isPubliclyFetchableVisibility(visibility: Visibility): boolean {
  return visibility === "public" || visibility === "unlisted";
}

export interface PublishedTranslation {
  language: string;
  name: string | null;
  summary: string | null;
  content_html: string;
  poll_options: string[];
  attachment_names: (string | null)[];
  translator_iri: string;
  source_updated: string;
  url: string | null;
}

export interface ReceivedTranslation {
  language: string;
  origin: "fep22cd" | "langmap";
  translator_iri: string | null;
  source_updated: string | null;
  name: string | null;
  summary: string | null;
  content_html: string;
  poll_options: string[];
  attachment_names: (string | null)[];
}

export interface AuthorizeObjectResponse {
  allowed: boolean;
  public: boolean;
}

export interface KbInboxEventRequest {
  kb_number: string;
  activity_type: "Create" | "Update" | "Delete";
  activity_id: string;
  signer_actor_iri: string;
  object: TimelineObject | null;
  deleted_iri: string | null;
  verified_oip: boolean;
}

export interface KbInboxEventResponse {
  accepted: boolean;
  reason: string | null;
  relay_recipients: string[];
}

// The normal form of one remote object (FEDERATION_REMOTE_READING_DESIGN.md Section 6.3, unit FP4-4). The times are Unix seconds. content_html is the raw HTML of the remote server.
export interface TimelineObject {
  object_iri: string;
  url: string | null;
  type: "Note" | "Article" | "Page" | "Question";
  author: TimelineActor;
  name: string | null;
  summary: string | null;
  sensitive: boolean;
  content_html: string;
  language: string | null;
  published_at: number | null;
  updated_at: number | null;
  attachments: TimelineAttachment[];
  poll: PollData | null;
  context: string | null;
  in_reply_to: string | null;
  // Contract 1.7 (unit FP4-9Q): the object that this object quotes (FEP-044f quote, else quoteUrl with its other keys), or null.
  quote: string | null;
  // Contract 1.31 (FNU2a): true when remote QuoteAuthorization verifies, false when unverified or missing, null when quote is null.
  quote_authorized: boolean | null;
  visibility: Visibility;
  target_kb_iri: string | null;
  direct_recipients: string[];
  translations: ReceivedTranslation[];
}

// One inbound activity for the timelines of the accounts (unit FP4-4). Undo is an Undo(Announce): object_iri is the object of the Announce.
// public is true for publicly fetchable objects ("public" or "unlisted"), false for non-public objects ("followers", "direct", "kb"), and null for Delete and Undo. parents is the reply chain of object, nearest parent first.
// Contract 1.4 (unit FP4-8): actor_type is the type of the actor (null for a type outside the list). mentioned has the actors of this server that the object of a Create mentions (a Mention tag) or addresses (to, cc), MAX_MENTIONED at most. in_reply_to is the reply target of the object, also when object is null.
export interface TimelineEvent {
  event_id: string;
  type: "Create" | "Update" | "Delete" | "Announce" | "Undo";
  recipient_public_id: string | null;
  actor: InboxActor;
  announced_by: TimelineActor | null;
  object_iri: string;
  public: boolean | null;
  object: TimelineObject | null;
  parents: TimelineObject[];
  actor_type: "Person" | "Group" | "Service" | "Application" | "Organization" | null;
  mentioned: string[];
  in_reply_to: string | null;
  verified_by: "http-signature" | "ld-signature" | "object-integrity-proof";
  relayed_by_kb_iri: string | null;
}

// One automatic notice for a non-public message (unit FP4-8): the sidecar sends a Note of the actor actor_public_id to the sender of the event only. content is HTML that Claire made; language is the locale of the account.
export interface TimelineNotice {
  actor_public_id: string;
  content: string;
  language: "en" | "ko";
}

// items is the number of items that the event made, changed, or deleted. notices are the automatic notices to send now.
// forward_actor_public_ids lists the local actors whose followers should receive a forwarded reply Create (contract 1.31).
export interface TimelineDecision {
  decision: "accepted" | "rejected" | "ignored";
  reason: "invalid_actor" | "blocked_domain" | "invalid_object" | "too_large" | "not_public" | "not_followed" | "no_item" | "rate_limited" | string | null;
  items: number;
  notices: TimelineNotice[];
  forward_actor_public_ids: string[];
}

// followed: an account that is an actor follows the remote actor. The sidecar fetches the object of an Announce and the parents of a reply only then.
export interface TimelineInterest {
  followed: boolean;
  context_fetch: "on" | "off";
  context_depth: number;
}

// One thread fetch task (contract 1.5, unit FP4-6): the sidecar reads the thread of object_iri with requests that the actor actor_public_id signs. max_items and max_depth are the limits of the task.
// One fetch of the opinions of an object (contract 1.23, DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md Section 5.11 B). own: an object of this server; then start has the replies and the quoting objects that Claire knows.
// Contract 1.28 (USER_HOME_THREADS_DESIGN.md Section 3.3): ancestor_start is the parent IRI of an own note for ancestor fetch, or null.
export interface OpinionTask {
  id: number;
  object_iri: string;
  own: boolean;
  start: string[];
  quotes: string[];
  ancestor_start: string | null;
  max_items: number;
  max_depth: number;
  lease_until: number;
}

// One object that an opinion fetch gives to Claire (contract 1.28).
export interface OpinionObject extends TimelineObject {
  role: "opinion" | "ancestor";
}

// One fill of recent posts after a follow (contract 1.24, DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md Section 5.13). actor_public_id: the account (its key signs the reads); actor_iri: the followed actor.
export interface FillTask {
  id: number;
  actor_public_id: string;
  actor_iri: string;
  max_items: number;
  lease_until: number;
}

export interface ContextTask {
  id: number;
  actor_public_id: string;
  object_iri: string;
  max_items: number;
  max_depth: number;
  created_at: number;
  lease_until: number;
}

// The answer to the objects of a thread fetch. stored is the number of new items. refused is the number of objects that Claire did not take.
export interface ContextObjectsResult {
  decision: "accepted" | "rejected";
  reason: "not_an_actor" | "context_fetch_off" | null;
  stored: number;
  refused: number;
}

// The canonical form of one published object. content is HTML that Claire sanitized.
export interface ObjectRecord {
  public_id: string;
  actor_public_id: string;
  type: "Article";
  // Contract 1.25 (PUBLISH_VIEW_AND_PREVIEW_DESIGN.md PV5): the title of the rendition body, else the title of the document.
  name: string;
  // Contract 1.25 (PV2): the abstract as HTML paragraphs (<p>, <br>, escaped text), or null when the document has no summary.
  summary: string | null;
  content: string;
  // Contract 1.27 (FD8 keeps Articles without hashtags): the language of the title, and the language of the summary and the content.
  name_language: string | null;
  content_language: string | null;
  url: string | null;
  published_at: number;
  updated_at: number;
  // Contract 1.19 (phase E6): the numbers of Like and Announce that the object got.
  likes: number;
  shares: number;
  // Contract 1.20 (DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md Section 5.5, phase E4b). rendition_of: the document object of a rendition object; null for a document object, which is also its primary rendition.
  rendition_of: string | null;
  template: "standard" | "concise" | "academic" | null;
  template_version: string | null;
  body_hash: string | null;
  source_key: string | null;
  source_id_version: number | null;
  // Contract 1.22 (Section 5.12, phase E9a): the +1 counts of the rendition.
  plus_ones: number;
  plus_one_servers: number;
  plus_one_score: number;
  // Contract 1.36 (FNU3a): FEP-ef61 portable DID identity and path.
  portable_did: string | null;
  portable_path: string | null;
  translations: PublishedTranslation[];
}

// The quote policy of an own object (FEDERATION_REMOTE_READING_DESIGN.md Section 5.4 rule 6).
export type QuotePolicy = "public" | "followers" | "manual" | "nobody";

// The result of an object read: the record, the time of removal of a deleted object (410), or null (404).
export type ObjectResult = { state: "found"; record: ObjectRecord } | { state: "gone"; gone_at: number } | null;

export interface NoteAttachment {
  kind: MediaKind;
  url: string;
  media_type: string;
  name: string | null;
  width: number | null;
  height: number | null;
  blurhash: string | null;
  focal_point: [number, number] | null;
  poster_url: string | null;
  duration: number | null;
  digest_multibase: string | null;
  poster_digest_multibase: string | null;
}

// The canonical form of one own note (contract 1.6, unit FP4-9). content is HTML that Claire made from plain text and sanitized.
// A mention has the handle of the text (or null for the author of the parent of a reply without a handle) and the actor IRI (or null until the sidecar resolves the handle).
export interface NoteRecord {
  public_id: string;
  actor_public_id: string;
  type: "Note";
  content: string;
  summary: string | null;
  sensitive: boolean;
  language: string | null;
  in_reply_to: string | null;
  audience: string | null;
  mentions: { handle: string | null; iri: string | null }[];
  tags: { name: string; href: string }[];
  attachments: NoteAttachment[];
  published_at: number;
  updated_at: number;
  edited_at: number | null;
  // Contract 1.7 (unit FP4-9Q). quote: the quoted object while the quote waits or is approved, else null. quote_authorization: the QuoteAuthorization of an approved quote.
  quote_policy: QuotePolicy;
  quote: string | null;
  quote_authorization: string | null;
  // Contract 1.19 (phase E6): the numbers of Like and Announce that the note got.
  likes: number;
  shares: number;
  // Contract 1.17. The permalink of the note ({origin}/silvercord/{token}), or null: then url is the object ID.
  url: string | null;
  // Contract 1.35 (FNU2d): poll definition and counts when this note is an ActivityPub Question poll.
  poll: PollData | null;
  // Contract 1.36 (FNU3a): FEP-ef61 portable DID identity and path.
  portable_did: string | null;
  portable_path: string | null;
  // Contract 1.41 (FNU6): non-public audience and FEP-22cd published translations.
  visibility: Visibility;
  target_kb_iri: string | null;
  direct_recipients: string[];
  kb_recipients: string[];
  kb_relay_inbox: string | null;
  translations: PublishedTranslation[];
}

// The result of a note read: the record, the time of removal of a deleted note (410), or null (404).
export type NoteResult = { state: "found"; record: NoteRecord } | { state: "gone"; gone_at: number } | null;

// The result of resolving a portable DID and path at /.well-known/apgateway/{did}{path} (contract 1.36).
export type PortableResult = { state: "found"; kind: "actor" | "note" | "object"; public_id: string; actor_public_id: string } | { state: "gone"; gone_at: number } | null;

// One task of the outbound interactions (contract 1.6, unit FP4-9).
// note, update_note: ref_id is the number of the note; for a reply, recipients has the author of the parent, who gets the activity also without a mention (owner decision 2026-12-02), else recipients is empty. delete_note: ref_id is the number of the deleted note, recipients are the actors that got the note in addition to the followers.
// like, announce: object_iri is the remote object, recipients has its author, ref_id is the number in the activity ID. undo_like, undo_announce: ref_id is the number of the activity that is undone.
// Quotes (contract 1.7, unit FP4-9Q). quote_request: ref_id is the number of the quoting note, object_iri is the quoted object (null: send the Create only), recipients has its author first, then the author of the parent of a reply. quote_authorize, quote_reject, quote_revoke: ref_id is the number of the authorization, object_iri is the own object that is quoted, recipients has the quoting actor, and quote has the request and the quoting object.
export interface InteractionTask {
  id: number;
  kind: "note" | "update_note" | "delete_note" | "like" | "undo_like" | "announce" | "undo_announce" | "quote_request" | "quote_authorize" | "quote_reject" | "quote_revoke";
  actor_public_id: string;
  ref_id: string;
  object_iri: string | null;
  recipients: string[];
  quote: { request_iri: string; quoting_object_iri: string } | null;
  created_at: number;
  lease_until: number;
}

// One verified inbound activity of the quote protocol (contract 1.7, unit FP4-9Q).
// QuoteRequest: object_iri is the quoted object of this server, instrument_iri is the quoting object. Accept, Reject: object_iri is the ID of the quote request (objectId of the activity, RT9), and authorization is the QuoteAuthorization in result of an Accept.
export interface QuoteEvent {
  event_id: string;
  type: "QuoteRequest" | "Accept" | "Reject";
  recipient_public_id: string | null;
  actor: InboxActor;
  object_iri: string;
  instrument_iri: string | null;
  authorization: { iri: string; interacting_object: string | null; interaction_target: string | null; attributed_to: string | null } | null;
  verified_by: "http-signature" | "ld-signature" | "object-integrity-proof";
}

export interface QuoteDecision {
  decision: "accepted" | "rejected" | "ignored";
  reason: "invalid_actor" | "blocked_domain" | "no_object" | "invalid_object" | "recipient_mismatch" | "rate_limited" | "quote_refused" | "no_quote" | "not_the_author" | "invalid_authorization" | "unsupported_type" | null;
  state: "pending" | "approved" | "refused" | "revoked" | null;
}

// The canonical form of one approved quote request (contract 1.7). The QuoteAuthorization of the public path comes from it.
export interface QuoteAuthorizationRecord {
  id: string;
  actor_public_id: string;
  object_public_id: string;
  quoting_object_iri: string;
}

// The result of a read of an authorization: the record, the time of the revoke (410), or null (404).
export type QuoteAuthorizationResult = { state: "found"; record: QuoteAuthorizationRecord } | { state: "gone"; gone_at: number } | null;

// A handle of a note that the sidecar resolved to an actor.
export interface ResolvedMention {
  handle: string;
  iri: string;
}

// items are newest first.
export interface ActorOutboxPage {
  public_id: string;
  total: number;
  items: { id: string; published_at: number; updated_at: number }[];
  next_max_id: string | null;
}

export interface StructuredObjectCollection {
  items: string[];
  total: number;
  prev_cursor: string | null;
  next_cursor: string | null;
}

export interface ActorFeaturedItem {
  kind: "object" | "note";
  id: string;
}

export interface ActorFeaturedPage {
  public_id: string;
  total: number;
  items: ActorFeaturedItem[];
}

export interface ActorFeaturedTagItem {
  name: string;
  href: string;
}

export interface ActorFeaturedTagsPage {
  public_id: string;
  total: number;
  items: ActorFeaturedTagItem[];
}

// The result of an actor read: the record, the time of removal of a purged actor (410), or null (404).
export type ActorResult = { state: "found"; record: ActorRecord } | { state: "gone"; gone_at: number } | null;

// One verified inbound activity of the knowledge federation (KNOWLEDGE_FEDERATION_DESIGN.md Section 13, unit KF1). activity is the JSON as it came. signer is the actor whose signature is valid. recipient is the actor of the inbox that got the activity, or null for the shared inbox.
export interface KnowledgeActivity {
  activity: Record<string, unknown>;
  signer: string;
  verified_by: "http-signature" | "ld-signature" | "object-integrity-proof";
  recipient: string | null;
}

// rejected: Claire stored no journal row. duplicate: the row exists, and reason is its state. In each other case the decision is the state of the row, and reason is the error code.
export interface KnowledgeActivityResult {
  decision: "processed" | "failed" | "refused" | "duplicate" | "rejected";
  reason: string | null;
  journal_id: number | null;
}

// A collection of shared knowledge for another server (unit KF2). document is the ActivityStreams document that the sidecar gives without a change.
export interface KnowledgeCollection {
  collection: "kb" | "themes";
  server: string;
  document: Record<string, unknown>;
}

// The result of one read of NodeInfo, and of the server actor of a Claire server, of a known server (unit KF1, contract 1.29). ok true: software_name and software_version are texts, and error is null. server_actor is a text for a Claire server and null for a server of other software. user_count is the number of users in NodeInfo, or null when NodeInfo does not give it. ok false: error is a code, and the other fields are null.
export interface ServerReadResult {
  domain: string;
  ok: boolean;
  server_actor: string | null;
  software_name: string | null;
  software_version: string | null;
  shared_kb_count: number | null;
  user_count: number | null;
  error: string | null;
}

// One read of a /kb collection that is due (unit KF2). url is the address of the collection.
export interface KbRead {
  domain: string;
  url: string;
}

// One step of the read of a /kb collection: a batch of items, the end of the read (complete), or its error (then items is empty and complete is false).
export interface KbReadBatch {
  domain: string;
  items: Record<string, unknown>[];
  complete: boolean;
  error: string | null;
}

// One outbound activity of the knowledge federation (unit KF3). activity is the JSON that must go out without a change. signer is "server" (the server actor), the number of a knowledge base actor of this server, or "account:" and the public ID of an account actor of this server (unit KF4). recipient is the actor that gets the activity.
export interface KnowledgeOutboxTask {
  id: number;
  kind: string;
  signer: string;
  recipient: string;
  activity: Record<string, unknown>;
}

// One read of a document of another server for a curation (unit KF3): a GET of url that the server actor signs.
export interface RemoteRead {
  id: number;
  url: string;
}

// The answer of one read: the JSON as it came and no error, or no document and an error code.
export interface RemoteReadResult {
  id: number;
  document: Record<string, unknown> | null;
  error: string | null;
}

export interface RemoteReadRecorded {
  id: number;
  status: "pending" | "done" | "failed";
  error_code: string | null;
}

export interface KbReadBatchResult {
  domain: string;
  stored: number;
  refused: number;
  refused_code: string | null;
  removed: number | null;
}

export class InternalApiError extends Error {
  // The parsed body of the error answer, when it is JSON.
  detail: unknown = undefined;

  constructor(readonly status: number, readonly code: string) {
    super(`internal federation API error: ${status} ${code}`);
    this.name = "InternalApiError";
  }
}

export class ContractError extends Error {
  constructor(message: string) {
    super(`internal federation API contract error: ${message}`);
    this.name = "ContractError";
  }
}

function hex(bytes: ArrayBuffer): string {
  return [...new Uint8Array(bytes)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

export function newNonce(): string {
  return hex(crypto.getRandomValues(new Uint8Array(16)).buffer);
}

export async function signRequest(key: Uint8Array<ArrayBuffer>, audience: string, method: string, target: string, timestamp: string, nonce: string, body: Uint8Array<ArrayBuffer>): Promise<string> {
  const bodyHash = hex(await crypto.subtle.digest("SHA-256", body));
  const message = new TextEncoder().encode([audience, method.toUpperCase(), target, timestamp, nonce, bodyHash].join("\n"));
  const hmacKey = await crypto.subtle.importKey("raw", key, { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  return hex(await crypto.subtle.sign("HMAC", hmacKey, message));
}

// The timestamp, nonce, and signature headers of one request to `audience`. Each call makes a new nonce.
export async function signedHeaders(key: Uint8Array<ArrayBuffer>, audience: string, method: string, target: string, body: Uint8Array<ArrayBuffer>, nowSeconds: number): Promise<Record<string, string>> {
  const timestamp = String(Math.floor(nowSeconds));
  const nonce = newNonce();
  return { [TIMESTAMP_HEADER]: timestamp, [NONCE_HEADER]: nonce, [SIGNATURE_HEADER]: await signRequest(key, audience, method, target, timestamp, nonce, body) };
}

// The nonces of the accepted requests of one verifier, each until the timestamp of its request is stale (a request with timestamp t is fresh while now <= t + maxAge; after that the timestamp check refuses a replay).
export class NonceCache {
  readonly #maxAge: number;
  readonly #capacity: number;
  readonly #expiry = new Map<string, number>();

  constructor(maxAgeSeconds = MAX_REQUEST_AGE_SECONDS, capacity = MAX_NONCE_CACHE_ENTRIES) {
    this.#maxAge = maxAgeSeconds;
    this.#capacity = capacity;
  }

  get size(): number {
    return this.#expiry.size;
  }

  // "replayed": the cache has the nonce. "full": the cache has no space (the caller refuses the request).
  accept(nonce: string, timestamp: number, nowSeconds: number): "accepted" | "replayed" | "full" {
    // A Map keeps the order of insertion. The expiry of an entry is not always later than the expiry of the entries before it, so the scan stops at the first fresh entry: a stale entry after it stays longer, which is safe.
    for (const [old, expiry] of this.#expiry) {
      if (expiry >= nowSeconds) break;
      this.#expiry.delete(old);
    }
    if (this.#expiry.has(nonce)) return "replayed";
    if (this.#expiry.size >= this.#capacity) {
      for (const [old, expiry] of this.#expiry) if (expiry < nowSeconds) this.#expiry.delete(old);
      if (this.#expiry.size >= this.#capacity) return "full";
    }
    this.#expiry.set(nonce, timestamp + this.#maxAge);
    return "accepted";
  }
}

// Verify a request of Claire to the sidecar: a fresh timestamp, a signature for AUDIENCE_SIDECAR, and a nonce that `nonces` did not accept before.
export async function verifyInternalRequest(request: Request, key: Uint8Array<ArrayBuffer>, nowSeconds: number, nonces: NonceCache, maxAgeSeconds = MAX_REQUEST_AGE_SECONDS): Promise<boolean> {
  const ts = request.headers.get(TIMESTAMP_HEADER);
  const nonce = request.headers.get(NONCE_HEADER);
  const sig = request.headers.get(SIGNATURE_HEADER);
  if (ts === null || nonce === null || sig === null || !/^[0-9]{1,12}$/.test(ts) || !/^[0-9a-f]{32}$/.test(nonce) || !/^[0-9a-f]{64}$/.test(sig)) return false;
  const age = Math.abs(nowSeconds - Number(ts));
  if (!Number.isFinite(age) || age > maxAgeSeconds) return false;
  const url = new URL(request.url);
  const target = `${url.pathname}${url.search}`;
  const body = new Uint8Array(await request.clone().arrayBuffer());
  const expected = await signRequest(key, AUDIENCE_SIDECAR, request.method, target, ts, nonce, body);
  if (expected.length !== sig.length) return false;
  let diff = 0;
  for (let i = 0; i < expected.length; i += 1) diff |= expected.charCodeAt(i) ^ sig.charCodeAt(i);
  if (diff !== 0) return false;
  // The nonce is recorded only after the signature is valid: only a holder of the key can fill the cache. A full cache refuses the request (fail closed).
  return nonces.accept(nonce, Number(ts), nowSeconds) === "accepted";
}

// --- Sealed shapes ---

type Check = (value: unknown, path: string) => void;

function fail(path: string, expected: string): never {
  throw new ContractError(`${path} is not ${expected}`);
}

const str: Check = (v, p) => {
  if (typeof v !== "string") fail(p, "a string");
};
const num: Check = (v, p) => {
  if (typeof v !== "number" || !Number.isFinite(v)) fail(p, "a number");
};
const int: Check = (v, p) => {
  if (typeof v !== "number" || !Number.isInteger(v) || v < 0) fail(p, "an integer that is 0 or more");
};
const bool: Check = (v, p) => {
  if (typeof v !== "boolean") fail(p, "a boolean");
};
const nullable = (check: Check): Check => (v, p) => {
  if (v !== null) check(v, p);
};
const oneOf = (...values: string[]): Check => (v, p) => {
  if (typeof v !== "string" || !values.includes(v)) fail(p, `one of ${values.join(", ")}`);
};
const list = (check: Check): Check => (v, p) => {
  if (!Array.isArray(v)) fail(p, "a list");
  (v as unknown[]).forEach((item, i) => check(item, `${p}[${i}]`));
};
const stringMap: Check = (v, p) => {
  if (typeof v !== "object" || v === null || Array.isArray(v)) fail(p, "an object");
  for (const [key, value] of Object.entries(v as object)) str(value, `${p}.${key}`);
};
// A JSON object with keys that this contract does not list: an ActivityStreams document.
const jsonObject: Check = (v, p) => {
  if (typeof v !== "object" || v === null || Array.isArray(v)) fail(p, "an object");
};
const focalPoint: Check = (v, p) => {
  if (!Array.isArray(v) || v.length !== 2) fail(p, "a pair of numbers");
  num(v[0], `${p}[0]`);
  num(v[1], `${p}[1]`);
};
const sealed = (fields: Record<string, Check>): Check => (v, p) => {
  if (typeof v !== "object" || v === null || Array.isArray(v)) fail(p, "an object");
  const object = v as Record<string, unknown>;
  for (const key of Object.keys(object)) {
    if (!(key in fields)) throw new ContractError(`${p}.${key} is not in the contract`);
  }
  for (const [key, check] of Object.entries(fields)) {
    if (!(key in object)) throw new ContractError(`${p}.${key} is absent`);
    check(object[key], `${p}.${key}`);
  }
};

const configShape = sealed({
  contract_version: str,
  canonical_origin: str,
  handle_host: str,
  mode: oneOf("single", "network"),
  software: sealed({ name: str, version: str }),
  trusted_proxies: list(str),
  federated_actors: int,
  local_posts: int,
  local_comments: int,
  limits: sealed({ inbox_body_bytes: int }),
  server_rules_etag: str,
  allow_private_addresses: bool,
});
const actorMediaShape = sealed({ url: str, media_type: str, width: nullable(int), height: nullable(int), blurhash: nullable(str), digest_multibase: nullable(str) });
const actorShape = sealed({ public_id: str, username: str, display_name: str, activated_at: nullable(num), updated_at: num, profile_url: str, discoverable: bool, indexable: bool, summary: nullable(str), icon: nullable(actorMediaShape), image: nullable(actorMediaShape), fields: list(sealed({ name: str, value: str })), portable_did: nullable(str), portable_actor_path: nullable(str), gateways: list(str), aliases: list(str), moved_to: nullable(str), hide_collections: bool });
const keysShape = sealed({ public_id: str, keys: list(sealed({ alg: oneOf("rsa2048", "ed25519", "portable_ed25519"), public_jwk: stringMap, private_jwk: stringMap })) });
const decisionShape = sealed({
  decision: oneOf("accepted", "rejected", "ignored"),
  reply: nullable(oneOf("accept")),
  reason: nullable(oneOf("invalid_actor", "blocked_domain", "not_an_actor", "recipient_mismatch", "unsupported_type", "no_object", "reports_rejected", "scribe_external_disabled", "scribe_terminated")),
});
const agentActorShape = sealed({
  public_id: str,
  handle_local: str,
  display_name: str,
  owner_public_id: str,
  owner_username: str,
  model_name: str,
  client_kind: str,
  persona_summary: str,
  status: oneOf("active", "paused"),
  created_at: num,
  updated_at: num,
  fields: list(sealed({ name: str, value: str })),
});
const scribeDeliveryShape = sealed({
  kind: oneOf("scriptorium_post", "scribe_entry", "not_scribe"),
  federation_scope: oneOf("local_only", "external_allowed"),
  scribe_state: oneOf("disabled", "active", "terminated", "none"),
  visibility: oneOf("public", "unlisted", "followers", "kb"),
  kb_number: nullable(str),
  kb_actor_iri: nullable(str),
  followers: list(sealed({ actor_iri: str, inbox_iri: str, shared_inbox_iri: nullable(str) })),
});
const scribeInboundCheckShape = sealed({
  allowed: bool,
  reason: nullable(oneOf("scribe_external_disabled", "scribe_terminated", "scribe_disabled", "not_found", "blocked_domain")),
});
const followersShape = sealed({ public_id: str, total: int, items: list(sealed({ id: str, actor_iri: str, inbox_iri: str, shared_inbox_iri: nullable(str) })), next_max_id: nullable(str) });
const serverRulesShape = sealed({
  suspended: list(str),
  unavailable: list(str),
  reject_media: list(str),
  purged: list(sealed({ host: str, at: num })),
  private_allowlist: list(sealed({ host: str, include_subdomains: bool })),
});
const privateBlockedShape = sealed({ stored: int, skipped: int });
const serverContactsShape = sealed({ stored: int, skipped: int });
const deliveryResultsShape = sealed({ recorded: int, unavailable: list(str) });
const deliveryGoneShape = sealed({ removed_followers: int });
const outboxTasksShape = sealed({
  tasks: list(sealed({ id: int, kind: oneOf("create", "update", "delete", "update_actor", "delete_actor", "move"), actor_public_id: str, object_public_id: nullable(str), created_at: num, lease_until: num })),
});
const ackShape = sealed({ id: int, status: oneOf("pending", "handed_off", "rejected") });
const quotePolicy = oneOf("public", "followers", "manual", "nobody");
const visibilityCheck = oneOf("public", "unlisted", "followers", "direct", "kb");
const publishedTranslationShape = sealed({
  language: str,
  name: nullable(str),
  summary: nullable(str),
  content_html: str,
  poll_options: list(str),
  attachment_names: list(nullable(str)),
  translator_iri: str,
  source_updated: str,
  url: nullable(str),
});
const authorizeObjectShape = sealed({ allowed: bool, public: bool });
const kbInboxEventShape = sealed({ accepted: bool, reason: nullable(str), relay_recipients: list(str) });
const objectShape = sealed({ public_id: str, actor_public_id: str, type: oneOf("Article"), name: str, summary: nullable(str), content: str, name_language: nullable(str), content_language: nullable(str), url: nullable(str), published_at: num, updated_at: num, likes: int, shares: int, rendition_of: nullable(str), template: nullable(oneOf("standard", "concise", "academic")), template_version: nullable(str), body_hash: nullable(str), source_key: nullable(str), source_id_version: nullable(int), plus_ones: int, plus_one_servers: int, plus_one_score: int, portable_did: nullable(str), portable_path: nullable(str), translations: list(publishedTranslationShape) });
const portableFoundShape = sealed({ kind: oneOf("actor", "note", "object"), public_id: str, actor_public_id: str });
const objectCollectionShape = sealed({ document: jsonObject });
const structuredObjectCollectionShape = sealed({ items: list(str), total: int, prev_cursor: nullable(str), next_cursor: nullable(str) });
const actorFeaturedShape = sealed({ public_id: str, total: int, items: list(sealed({ kind: oneOf("object", "note"), id: str })) });
const actorFeaturedTagsShape = sealed({ public_id: str, total: int, items: list(sealed({ name: str, href: str })) });
const goneShape = sealed({ error: oneOf("gone"), gone_at: num });
const actorOutboxShape = sealed({ public_id: str, total: int, items: list(sealed({ id: str, published_at: num, updated_at: num })), next_max_id: nullable(str) });
const clientTasksShape = sealed({
  tasks: list(sealed({ id: int, kind: oneOf("follow", "undo_follow", "reject_follow", "block", "unblock", "flag", "vote"), actor_public_id: str, target: str, following_id: nullable(str), object_iris: list(str), content: nullable(str), created_at: num, lease_until: num })),
});
const pollShape = sealed({
  multiple: bool,
  options: list(sealed({ title: str, votes_count: int })),
  voters_count: nullable(int),
  closed_at: nullable(num),
  closed: bool,
});
const noteShape = sealed({
  public_id: str,
  actor_public_id: str,
  type: oneOf("Note"),
  content: str,
  summary: nullable(str),
  sensitive: bool,
  language: nullable(str),
  in_reply_to: nullable(str),
  audience: nullable(str),
  mentions: list(sealed({ handle: nullable(str), iri: nullable(str) })),
  tags: list(sealed({ name: str, href: str })),
  attachments: list(sealed({ kind: oneOf("image", "video", "audio"), url: str, media_type: str, name: nullable(str), width: nullable(int), height: nullable(int), blurhash: nullable(str), focal_point: nullable(focalPoint), poster_url: nullable(str), duration: nullable(num), digest_multibase: nullable(str), poster_digest_multibase: nullable(str) })),
  published_at: num,
  updated_at: num,
  edited_at: nullable(num),
  quote_policy: quotePolicy,
  quote: nullable(str),
  quote_authorization: nullable(str),
  likes: int,
  shares: int,
  url: nullable(str),
  poll: nullable(pollShape),
  portable_did: nullable(str),
  portable_path: nullable(str),
  visibility: visibilityCheck,
  target_kb_iri: nullable(str),
  direct_recipients: list(str),
  kb_recipients: list(str),
  kb_relay_inbox: nullable(str),
  translations: list(publishedTranslationShape),
});
const interactionTasksShape = sealed({
  tasks: list(sealed({
    id: int,
    kind: oneOf("note", "update_note", "delete_note", "like", "undo_like", "announce", "undo_announce", "quote_request", "quote_authorize", "quote_reject", "quote_revoke"),
    actor_public_id: str,
    ref_id: str,
    object_iri: nullable(str),
    recipients: list(str),
    quote: nullable(sealed({ request_iri: str, quoting_object_iri: str })),
    created_at: num,
    lease_until: num,
  })),
});
const quoteDecisionShape = sealed({
  decision: oneOf("accepted", "rejected", "ignored"),
  reason: nullable(oneOf("invalid_actor", "blocked_domain", "no_object", "invalid_object", "recipient_mismatch", "rate_limited", "quote_refused", "no_quote", "not_the_author", "invalid_authorization", "unsupported_type")),
  state: nullable(oneOf("pending", "approved", "refused", "revoked")),
});
const quoteAuthorizationShape = sealed({ id: str, actor_public_id: str, object_public_id: str, quoting_object_iri: str });
const followingShape = sealed({ public_id: str, total: int, items: list(sealed({ id: str, actor_iri: str })), next_max_id: nullable(str) });
const timelineDecisionShape = sealed({
  decision: oneOf("accepted", "rejected", "ignored"),
  reason: nullable(str),
  items: int,
  notices: list(sealed({ actor_public_id: str, content: str, language: oneOf("en", "ko") })),
  forward_actor_public_ids: list(str),
});
const timelineInterestShape = sealed({ followed: bool, context_fetch: oneOf("on", "off"), context_depth: int });
const contextTasksShape = sealed({ tasks: list(sealed({ id: int, actor_public_id: str, object_iri: str, max_items: int, max_depth: int, created_at: num, lease_until: num })) });
const opinionTasksShape = sealed({ tasks: list(sealed({ id: int, object_iri: str, own: bool, start: list(str), quotes: list(str), ancestor_start: nullable(str), max_items: int, max_depth: int, lease_until: num })) });
const opinionObjectsShape = sealed({ decision: oneOf("accepted"), stored: int });
const fillTasksShape = sealed({ tasks: list(sealed({ id: int, actor_public_id: str, actor_iri: str, max_items: int, lease_until: num })) });
const fillObjectsShape = sealed({ decision: oneOf("accepted"), stored: int });
const contextObjectsShape = sealed({ decision: oneOf("accepted", "rejected"), reason: nullable(oneOf("not_an_actor", "context_fetch_off")), stored: int, refused: int });
const knowledgeActivityShape = sealed({ decision: oneOf("processed", "failed", "refused", "duplicate", "rejected"), reason: nullable(str), journal_id: nullable(int) });
const knowledgeCollectionShape = sealed({ collection: oneOf("kb", "themes"), server: str, document: jsonObject });
const serverReadsShape = sealed({ servers: list(sealed({ domain: str })) });
const serverReadRecordedShape = sealed({ domain: str, recorded: bool });
const kbReadsShape = sealed({ reads: list(sealed({ domain: str, url: str })) });
const kbReadBatchShape = sealed({ domain: str, stored: int, refused: int, refused_code: nullable(str), removed: nullable(int) });
const kbActorDocumentShape = sealed({ document: jsonObject });
const knowledgeOutboxTasksShape = sealed({ tasks: list(sealed({ id: int, kind: str, signer: str, recipient: str, activity: jsonObject })) });
const knowledgeOutboxAckShape = sealed({ id: int, status: oneOf("pending", "delivered", "failed", "refused") });
const remoteReadsShape = sealed({ reads: list(sealed({ id: int, url: str })) });
const remoteReadRecordedShape = sealed({ id: int, status: oneOf("pending", "done", "failed"), error_code: nullable(str) });
const heartbeatReplyShape = sealed({ contract_version: str });

function sameMajor(version: string): boolean {
  return version.split(".")[0] === CONTRACT_VERSION.split(".")[0];
}

export interface InternalApiOptions {
  key: Uint8Array<ArrayBuffer>;
  transport: Transport;
  // Unix time in seconds.
  now?: () => number;
}

export class InternalApi {
  readonly #key: Uint8Array<ArrayBuffer>;
  readonly #transport: Transport;
  readonly #now: () => number;

  constructor(options: InternalApiOptions) {
    if (options.key.byteLength !== 32) throw new Error("the service key must contain 32 bytes");
    this.#key = options.key;
    this.#transport = options.transport;
    this.#now = options.now ?? (() => Date.now() / 1000);
  }

  // Returns null for 404. Throws InternalApiError for all other statuses that are not 200.
  async #call(method: "GET" | "POST", path: string, body?: unknown): Promise<unknown | null> {
    const target = `${INTERNAL_PREFIX}${path}`;
    const bytes = body === undefined ? new Uint8Array(0) : new TextEncoder().encode(JSON.stringify(body));
    const headers = new Headers(await signedHeaders(this.#key, AUDIENCE_FEDERATION_API, method, target, bytes, this.#now()));
    if (body !== undefined) headers.set("content-type", "application/json");
    const response = await this.#transport(new Request(`${BASE_URL}${target}`, { method, headers, body: body === undefined ? undefined : bytes }));
    const text = await response.text();
    if (response.status === 404) return null;
    let parsed: unknown;
    try {
      parsed = JSON.parse(text);
    } catch {
      throw new InternalApiError(response.status, "invalid_json");
    }
    if (response.status !== 200) {
      const code = typeof parsed === "object" && parsed !== null && typeof (parsed as { error?: unknown }).error === "string" ? (parsed as { error: string }).error : "error";
      const error = new InternalApiError(response.status, code);
      error.detail = parsed;
      throw error;
    }
    return parsed;
  }

  // Streams immutable hashlink media bytes (or HEAD headers) for a canonical SHA-256 multibase digest, returning null on 404.
  async hashlinkMedia(digest: string, method: "GET" | "HEAD" = "GET", range: string | null = null): Promise<Response | null> {
    const target = `${INTERNAL_PREFIX}/hashlink/${encodeURIComponent(digest)}`;
    const bytes = new Uint8Array(0);
    const headers = new Headers(await signedHeaders(this.#key, AUDIENCE_FEDERATION_API, method, target, bytes, this.#now()));
    if (range !== null && range !== "") headers.set("range", range);
    const response = await this.#transport(new Request(`${BASE_URL}${target}`, { method, headers }));
    if (response.status === 404) {
      await response.body?.cancel();
      return null;
    }
    if (response.status === 200 || response.status === 206) return response;
    const text = await response.text().catch(() => "");
    let parsed: unknown;
    try {
      parsed = JSON.parse(text);
    } catch {
      throw new InternalApiError(response.status, "invalid_json");
    }
    const code = typeof parsed === "object" && parsed !== null && typeof (parsed as { error?: unknown }).error === "string" ? (parsed as { error: string }).error : "error";
    const error = new InternalApiError(response.status, code);
    error.detail = parsed;
    throw error;
  }

  async config(): Promise<ServerConfig> {
    const value = await this.#call("GET", "/config");
    if (value === null) throw new InternalApiError(404, "not_found");
    configShape(value, "config");
    const config = value as ServerConfig;
    if (!sameMajor(config.contract_version)) throw new ContractError(`Claire has contract version ${config.contract_version}, the sidecar has ${CONTRACT_VERSION}`);
    return config;
  }

  async heartbeat(heartbeat: Heartbeat): Promise<HeartbeatReply> {
    const value = await this.#call("POST", "/heartbeat", heartbeat);
    if (value === null) throw new InternalApiError(404, "not_found");
    heartbeatReplyShape(value, "heartbeat");
    return value as HeartbeatReply;
  }

  async actorByUsername(username: string): Promise<ActorRecord | null> {
    const value = await this.#call("GET", `/actors/by-username/${encodeURIComponent(username)}`);
    if (value !== null) actorShape(value, "actor");
    return value as ActorRecord | null;
  }

  // The record of an actor, or null when the account is not an actor now. A purged actor is null here: use actorResult to see it.
  async actor(publicId: string): Promise<ActorRecord | null> {
    const result = await this.actorResult(publicId);
    return result?.state === "found" ? result.record : null;
  }

  async agentActor(publicId: string): Promise<AgentActorRecord | null> {
    const value = await this.#call("GET", `/agents/${encodeURIComponent(publicId)}`);
    if (value !== null) agentActorShape(value, "agent");
    return value as AgentActorRecord | null;
  }

  async agentActorByHandle(handle: string): Promise<AgentActorRecord | null> {
    const value = await this.#call("GET", `/agents/by-handle/${encodeURIComponent(handle)}`);
    if (value !== null) agentActorShape(value, "agent");
    return value as AgentActorRecord | null;
  }

  async scribeDelivery(targetId: string): Promise<ScribeDeliveryResponse | null> {
    const value = await this.#call("GET", `/scribe-delivery/${encodeURIComponent(targetId)}`);
    if (value !== null) scribeDeliveryShape(value, "scribe_delivery");
    return value as ScribeDeliveryResponse | null;
  }

  async scribeInboundCheck(check: ScribeInboundCheckRequest): Promise<ScribeInboundCheckResponse | null> {
    const value = await this.#call("POST", "/scribe-inbound-check", check);
    if (value !== null) scribeInboundCheckShape(value, "scribe_inbound_check");
    return value as ScribeInboundCheckResponse | null;
  }

  // Resolves a portable DID and path (contract 1.36) to the owning actor, note, or object, or its gone timestamp (410), or null (404).
  async portable(did: string, path: string): Promise<PortableResult> {
    let value: unknown | null;
    try {
      value = await this.#call("GET", `/portable?${new URLSearchParams({ did, path })}`);
    } catch (error) {
      if (!(error instanceof InternalApiError) || error.status !== 410) throw error;
      goneShape(error.detail, "gone");
      return { state: "gone", gone_at: (error.detail as { gone_at: number }).gone_at };
    }
    if (value === null) return null;
    portableFoundShape(value, "portable");
    return { state: "found", ...(value as { kind: "actor" | "note" | "object"; public_id: string; actor_public_id: string }) };
  }

  async actorResult(publicId: string): Promise<ActorResult> {
    let value: unknown | null;
    try {
      value = await this.#call("GET", `/actors/${encodeURIComponent(publicId)}`);
    } catch (error) {
      if (!(error instanceof InternalApiError) || error.status !== 410) throw error;
      goneShape(error.detail, "gone");
      return { state: "gone", gone_at: (error.detail as { gone_at: number }).gone_at };
    }
    if (value === null) return null;
    actorShape(value, "actor");
    return { state: "found", record: value as ActorRecord };
  }

  // publicId is an account public ID or SERVER_ACTOR_ID. The result contains private keys: do not write it to a log.
  async actorKeys(publicId: string): Promise<ActorKeys | null> {
    const value = await this.#call("GET", `/actors/${encodeURIComponent(publicId)}/keys`);
    if (value !== null) keysShape(value, "keys");
    return value as ActorKeys | null;
  }

  // Sends one verified inbound activity. The result is the decision of Claire. An error means no decision: the caller must fail, and the Fedify inbox queue tries again.
  async inboxEvent(event: InboxEvent): Promise<InboxDecision> {
    const value = await this.#call("POST", "/inbox-events", event);
    if (value === null) throw new InternalApiError(404, "not_found");
    decisionShape(value, "decision");
    return value as InboxDecision;
  }

  // Sends one verified inbound activity for the timelines (unit FP4-4). An error means no decision: the caller must fail, and the Fedify inbox queue tries again.
  async timelineEvent(event: TimelineEvent): Promise<TimelineDecision> {
    const value = await this.#call("POST", "/timeline-events", event);
    if (value === null) throw new InternalApiError(404, "not_found");
    timelineDecisionShape(value, "timeline_decision");
    return value as TimelineDecision;
  }

  // Asks if an account that is an actor follows the remote actor, and gets the limits of the parent chain.
  async timelineInterest(actorIri: string): Promise<TimelineInterest> {
    const value = await this.#call("GET", `/timeline-interest?${new URLSearchParams({ actor: actorIri })}`);
    if (value === null) throw new InternalApiError(404, "not_found");
    timelineInterestShape(value, "timeline_interest");
    return value as TimelineInterest;
  }

  // One cursor page of the followers of an actor, or null when the account is not an actor.
  async followers(publicId: string, page: { limit?: number; maxId?: string } = {}): Promise<FollowersPage | null> {
    const query = new URLSearchParams();
    if (page.limit !== undefined) query.set("limit", String(page.limit));
    if (page.maxId !== undefined) query.set("max_id", page.maxId);
    const value = await this.#call("GET", `/actors/${encodeURIComponent(publicId)}/followers${query.size > 0 ? `?${query}` : ""}`);
    if (value !== null) followersShape(value, "followers");
    return value as FollowersPage | null;
  }

  // The rules for other servers (contract 1.29). The entity tag of this answer is server_rules_etag in the config.
  async serverRules(): Promise<ServerRules> {
    const value = await this.#call("GET", "/server-rules");
    if (value === null) throw new InternalApiError(404, "not_found");
    serverRulesShape(value, "server_rules");
    return value as ServerRules;
  }

  // Gives deduplicated blocked-subdomain events to Claire (contract 1.39): 1 to PRIVATE_BLOCKED_REPORT_MAX items.
  async privateBlocked(events: PrivateBlockedItem[]): Promise<PrivateBlockedResult> {
    const value = await this.#call("POST", "/private-blocked", { events });
    if (value === null) throw new InternalApiError(404, "not_found");
    privateBlockedShape(value, "private_blocked");
    return value as PrivateBlockedResult;
  }

  // Gives the sums of the refused inbound requests (design Section 6.2): 1 to REPORT_ITEMS items.
  async serverContacts(contacts: ServerContact[]): Promise<ServerContactsResult> {
    const value = await this.#call("POST", "/server-contacts", { contacts });
    if (value === null) throw new InternalApiError(404, "not_found");
    serverContactsShape(value, "server_contacts");
    return value as ServerContactsResult;
  }

  // Gives the sums of the delivery attempts for each host (design Section 7.2): 1 to REPORT_ITEMS items.
  async deliveryResults(results: DeliveryResult[]): Promise<DeliveryResultsRecorded> {
    const value = await this.#call("POST", "/delivery-results", { results });
    if (value === null) throw new InternalApiError(404, "not_found");
    deliveryResultsShape(value, "delivery_results");
    return value as DeliveryResultsRecorded;
  }

  // Tells Claire that Fedify gave up an inbox (design Section 7.4). The result is the number of followers that Claire removed.
  async deliveryGone(gone: DeliveryGone): Promise<number> {
    const value = await this.#call("POST", "/delivery-gone", gone);
    if (value === null) throw new InternalApiError(404, "not_found");
    deliveryGoneShape(value, "delivery_gone");
    return (value as { removed_followers: number }).removed_followers;
  }

  // Takes the oldest ready tasks. Each task has a lease: if it is not acknowledged before lease_until, Claire gives it again.
  async outboxTasks(limit?: number): Promise<OutboxTask[]> {
    const value = await this.#call("GET", `/outbox-tasks${limit === undefined ? "" : `?limit=${limit}`}`);
    if (value === null) throw new InternalApiError(404, "not_found");
    outboxTasksShape(value, "outbox_tasks");
    return (value as { tasks: OutboxTask[] }).tasks;
  }

  // Records the result of the handoff to the Fedify queue. Returns the status of the task, or null when there is no such task.
  // A second acknowledgement returns the first result.
  async ackOutboxTask(id: number, result: "handed_off" | "rejected", errorCode: string | null = null): Promise<"pending" | "handed_off" | "rejected" | null> {
    const value = await this.#call("POST", `/outbox-tasks/${id}/ack`, { result, error_code: errorCode });
    if (value === null) return null;
    ackShape(value, "ack");
    return (value as { status: "pending" | "handed_off" | "rejected" }).status;
  }

  // Takes the oldest ready tasks of the client outbox (contract 1.3).
  async clientTasks(limit?: number): Promise<ClientTask[]> {
    const value = await this.#call("GET", `/client-tasks${limit === undefined ? "" : `?limit=${limit}`}`);
    if (value === null) throw new InternalApiError(404, "not_found");
    clientTasksShape(value, "client_tasks");
    return (value as { tasks: ClientTask[] }).tasks;
  }

  // Records the result of a client task. actor is the resolved actor of a follow task that was handed off.
  async ackClientTask(id: number, result: "handed_off" | "rejected", errorCode: string | null = null, actor: ResolvedActor | null = null): Promise<"pending" | "handed_off" | "rejected" | null> {
    const value = await this.#call("POST", `/client-tasks/${id}/ack`, { result, error_code: errorCode, actor });
    if (value === null) return null;
    ackShape(value, "ack");
    return (value as { status: "pending" | "handed_off" | "rejected" }).status;
  }

  // One cursor page of the accepted follows of an actor, or null when the account is not an actor.
  async following(publicId: string, page: { limit?: number; maxId?: string } = {}): Promise<FollowingPage | null> {
    const query = new URLSearchParams();
    if (page.limit !== undefined) query.set("limit", String(page.limit));
    if (page.maxId !== undefined) query.set("max_id", page.maxId);
    const value = await this.#call("GET", `/actors/${encodeURIComponent(publicId)}/following${query.size > 0 ? `?${query}` : ""}`);
    if (value !== null) followingShape(value, "following");
    return value as FollowingPage | null;
  }

  // Takes the oldest ready thread fetch tasks of the client outbox (contract 1.5). The acknowledgement is ackClientTask.
  async contextTasks(limit?: number): Promise<ContextTask[]> {
    const value = await this.#call("GET", `/context-tasks${limit === undefined ? "" : `?limit=${limit}`}`);
    if (value === null) throw new InternalApiError(404, "not_found");
    contextTasksShape(value, "context_tasks");
    return (value as { tasks: ContextTask[] }).tasks;
  }

  // The fetches of opinions that wait, each with a lease (contract 1.23).
  async opinionTasks(limit?: number): Promise<OpinionTask[]> {
    const value = await this.#call("GET", `/opinion-tasks${limit === undefined ? "" : `?limit=${limit}`}`);
    if (value === null) throw new InternalApiError(404, "not_found");
    opinionTasksShape(value, "opinion_tasks");
    return (value as { tasks: OpinionTask[] }).tasks;
  }

  // The fills of recent posts after a follow that wait, each with a lease (contract 1.24).
  async fillTasks(limit?: number): Promise<FillTask[]> {
    const value = await this.#call("GET", `/fill-tasks${limit === undefined ? "" : `?limit=${limit}`}`);
    if (value === null) throw new InternalApiError(404, "not_found");
    fillTasksShape(value, "fill_tasks");
    return (value as { tasks: FillTask[] }).tasks;
  }

  // Gives posts of one fill to Claire, and done with the last call. null: Claire has no such fill that waits.
  async fillObjects(taskId: number, objects: TimelineObject[], done: boolean): Promise<{ decision: "accepted"; stored: number } | null> {
    const value = await this.#call("POST", "/fill-objects", { task_id: taskId, objects, done });
    if (value === null) return null;
    fillObjectsShape(value, "fill_objects");
    return value as { decision: "accepted"; stored: number };
  }

  // Gives posts of one fetch of opinions to Claire, the start addresses that are gone, and done with the last call. null: Claire has no such fetch that waits.
  async opinionObjects(taskId: number, objects: OpinionObject[], gone: string[], done: boolean): Promise<{ decision: "accepted"; stored: number } | null> {
    const value = await this.#call("POST", "/opinion-objects", { task_id: taskId, objects, gone, done });
    if (value === null) return null;
    opinionObjectsShape(value, "opinion_objects");
    return value as { decision: "accepted"; stored: number };
  }

  // Gives fetched objects of a thread fetch task to Claire. Returns null when Claire has no such task that waits.
  async contextObjects(taskId: number, objects: TimelineObject[]): Promise<ContextObjectsResult | null> {
    const value = await this.#call("POST", "/context-objects", { task_id: taskId, objects });
    if (value === null) return null;
    contextObjectsShape(value, "context_objects");
    return value as ContextObjectsResult;
  }

  async object(publicId: string): Promise<ObjectResult> {
    let value: unknown | null;
    try {
      value = await this.#call("GET", `/objects/${encodeURIComponent(publicId)}`);
    } catch (error) {
      if (!(error instanceof InternalApiError) || error.status !== 410) throw error;
      goneShape(error.detail, "gone");
      return { state: "gone", gone_at: (error.detail as { gone_at: number }).gone_at };
    }
    if (value === null) return null;
    objectShape(value, "object");
    return { state: "found", record: value as ObjectRecord };
  }

  // Structured collection metadata for Fedify setOrderedCollectionDispatcher (replies, likes, shares, contract 1.30). null: the object has no collection (404).
  async structuredObjectCollection(publicId: string, name: "replies" | "likes" | "shares", cursor?: string | null): Promise<StructuredObjectCollection | null> {
    const query = cursor !== undefined && cursor !== null && cursor !== "" && cursor !== "0" ? `?${new URLSearchParams({ cursor })}` : "";
    const value = await this.#call("GET", `/objects/${encodeURIComponent(publicId)}/collections/${name}${query}`);
    if (value === null) return null;
    structuredObjectCollectionShape(value, "structured_object_collection");
    return value as StructuredObjectCollection;
  }

  // Lane B collection document of an own object (`renditions`, `plus-ones`). null: the object has no collection now (404).
  async objectCollection(publicId: string, name: "renditions" | "plus-ones", query: { page?: string; cursor?: string } = {}): Promise<Record<string, unknown> | null> {
    const params = new URLSearchParams();
    if (query.page !== undefined) params.set("page", query.page);
    if (query.cursor !== undefined) params.set("cursor", query.cursor);
    const value = await this.#call("GET", `/objects/${encodeURIComponent(publicId)}/collections/${name}${params.size > 0 ? `?${params}` : ""}`);
    if (value === null) return null;
    objectCollectionShape(value, "object_collection");
    return (value as { document: Record<string, unknown> }).document;
  }

  // The body of a rendition for another server (contract 1.20, phase E4b). signer: the actor whose HTTP signature the sidecar verified, or undefined for a request without a valid signature. null: no answer for this reader (404).
  async renditionBody(publicId: string, signer: string | undefined): Promise<Record<string, unknown> | null> {
    const query = signer === undefined ? "" : `?${new URLSearchParams({ signer })}`;
    const value = await this.#call("GET", `/objects/${encodeURIComponent(publicId)}/body${query}`);
    if (value === null) return null;
    objectCollectionShape(value, "rendition_body");
    return (value as { document: Record<string, unknown> }).document;
  }

  // A translated rendition body for another server (contract 1.41, FNU6).
  async renditionBodyTranslation(publicId: string, lang: string, signer: string | undefined): Promise<Record<string, unknown> | null> {
    const query = signer === undefined ? "" : `?${new URLSearchParams({ signer })}`;
    const value = await this.#call("GET", `/objects/${encodeURIComponent(publicId)}/body/translations/${encodeURIComponent(lang)}${query}`);
    if (value === null) return null;
    objectCollectionShape(value, "rendition_body_translation");
    return (value as { document: Record<string, unknown> }).document;
  }

  // Verifies whether a signed remote actor may fetch a non-public object (contract 1.41, FNU6).
  async authorizeObject(objectPublicId: string, signerActorIri: string): Promise<AuthorizeObjectResponse> {
    const value = await this.#call("POST", "/authorize-object", { object_public_id: objectPublicId, signer_actor_iri: signerActorIri });
    if (value === null) return { allowed: false, public: false };
    authorizeObjectShape(value, "authorize_object");
    return value as AuthorizeObjectResponse;
  }

  // Submits a verified KB-actor inbox activity for local delivery and remote collaborator relay fanout (contract 1.41, Decision 2B).
  async kbInboxEvents(event: KbInboxEventRequest): Promise<KbInboxEventResponse> {
    const value = await this.#call("POST", "/kb-inbox-events", event);
    if (value === null) return { accepted: false, reason: "kb_not_found", relay_recipients: [] };
    kbInboxEventShape(value, "kb_inbox_event");
    return value as KbInboxEventResponse;
  }

  // The source index of this server for another server (contract 1.21, phase E5a). signer as for renditionBody. null: no answer for this reader (404).
  async sourceIndex(sourceKey: string, signer: string | undefined): Promise<Record<string, unknown> | null> {
    const query = signer === undefined ? "" : `?${new URLSearchParams({ signer })}`;
    const value = await this.#call("GET", `/sources/${encodeURIComponent(sourceKey)}${query}`);
    if (value === null) return null;
    objectCollectionShape(value, "source_index");
    return (value as { document: Record<string, unknown> }).document;
  }

  // An own note (contract 1.6): the record, the time of removal (410), or null (404).
  async note(publicId: string): Promise<NoteResult> {
    let value: unknown | null;
    try {
      value = await this.#call("GET", `/notes/${encodeURIComponent(publicId)}`);
    } catch (error) {
      if (!(error instanceof InternalApiError) || error.status !== 410) throw error;
      goneShape(error.detail, "gone");
      return { state: "gone", gone_at: (error.detail as { gone_at: number }).gone_at };
    }
    if (value === null) return null;
    noteShape(value, "note");
    return { state: "found", record: value as NoteRecord };
  }

  // Takes the oldest ready tasks of the outbound interactions (contract 1.6). Each task has a lease.
  async interactionTasks(limit?: number): Promise<InteractionTask[]> {
    const value = await this.#call("GET", `/interaction-tasks${limit === undefined ? "" : `?limit=${limit}`}`);
    if (value === null) throw new InternalApiError(404, "not_found");
    interactionTasksShape(value, "interaction_tasks");
    return (value as { tasks: InteractionTask[] }).tasks;
  }

  // Records the result of an interaction task. mentions are the handles of a note that the sidecar resolved.
  async ackInteractionTask(id: number, result: "handed_off" | "rejected", errorCode: string | null = null, mentions: ResolvedMention[] = []): Promise<"pending" | "handed_off" | "rejected" | null> {
    const value = await this.#call("POST", `/interaction-tasks/${id}/ack`, { result, error_code: errorCode, mentions });
    if (value === null) return null;
    ackShape(value, "ack");
    return (value as { status: "pending" | "handed_off" | "rejected" }).status;
  }

  // Sends one verified inbound activity of the quote protocol (contract 1.7). An error means no decision: the caller must fail, and the Fedify inbox queue tries again.
  async quoteEvent(event: QuoteEvent): Promise<QuoteDecision> {
    const value = await this.#call("POST", "/quote-events", event);
    if (value === null) throw new InternalApiError(404, "not_found");
    quoteDecisionShape(value, "quote_decision");
    return value as QuoteDecision;
  }

  // An approved quote request (contract 1.7): the record, the time of the revoke (410), or null (404).
  async quoteAuthorization(id: string): Promise<QuoteAuthorizationResult> {
    let value: unknown | null;
    try {
      value = await this.#call("GET", `/quote-authorizations/${encodeURIComponent(id)}`);
    } catch (error) {
      if (!(error instanceof InternalApiError) || error.status !== 410) throw error;
      goneShape(error.detail, "gone");
      return { state: "gone", gone_at: (error.detail as { gone_at: number }).gone_at };
    }
    if (value === null) return null;
    quoteAuthorizationShape(value, "quote_authorization");
    return { state: "found", record: value as QuoteAuthorizationRecord };
  }

  // Sends one verified inbound activity of the knowledge federation (unit KF1). Claire writes it to its inbox journal and processes it. An error means no answer: the caller must fail, and the Fedify inbox queue tries again. A second delivery of the same activity gets the answer `duplicate`.
  async knowledgeActivity(activity: KnowledgeActivity): Promise<KnowledgeActivityResult> {
    const value = await this.#call("POST", "/knowledge-activities", activity);
    if (value === null) throw new InternalApiError(404, "not_found");
    knowledgeActivityShape(value, "knowledge_activity");
    return value as KnowledgeActivityResult;
  }

  // One read of a collection of shared knowledge by another server (units KF1 and KF2). signer is the actor whose signature is valid, or null for a request without a valid signature. null: Claire refused the read, and the caller answers 404.
  async knowledgeCollection(name: "kb" | "themes", query: { signer: string | null; page?: string; maxId?: string }): Promise<KnowledgeCollection | null> {
    const params = new URLSearchParams();
    if (query.signer !== null) params.set("signer", query.signer);
    if (query.page !== undefined) params.set("page", query.page);
    if (query.maxId !== undefined) params.set("max_id", query.maxId);
    const value = await this.#call("GET", `/knowledge-collections/${name}${params.size > 0 ? `?${params}` : ""}`);
    if (value !== null) knowledgeCollectionShape(value, "knowledge_collection");
    return value as KnowledgeCollection | null;
  }

  // Takes the domains of the known servers that are due for a read of NodeInfo and of the server actor. Each one has a lease.
  async knowledgeServerReads(limit?: number): Promise<string[]> {
    const value = await this.#call("GET", `/knowledge-server-reads${limit === undefined ? "" : `?limit=${limit}`}`);
    if (value === null) throw new InternalApiError(404, "not_found");
    serverReadsShape(value, "knowledge_server_reads");
    return (value as { servers: { domain: string }[] }).servers.map((server) => server.domain);
  }

  // Gives the result of one read of a known server. Returns false when the domain is not a known server.
  async recordServerRead(result: ServerReadResult): Promise<boolean> {
    const value = await this.#call("POST", "/knowledge-server-reads", result);
    if (value === null) return false;
    serverReadRecordedShape(value, "knowledge_server_read");
    return true;
  }

  // Takes the reads of /kb collections that are due (unit KF2). Each one has a lease.
  async knowledgeKbReads(limit?: number): Promise<KbRead[]> {
    const value = await this.#call("GET", `/knowledge-kb-reads${limit === undefined ? "" : `?limit=${limit}`}`);
    if (value === null) throw new InternalApiError(404, "not_found");
    kbReadsShape(value, "knowledge_kb_reads");
    return (value as { reads: KbRead[] }).reads;
  }

  // Gives one batch of a read of a /kb collection, its end, or its error. null: Claire has no read for the domain.
  async recordKbRead(batch: KbReadBatch): Promise<KbReadBatchResult | null> {
    const value = await this.#call("POST", "/knowledge-kb-reads", batch);
    if (value !== null) kbReadBatchShape(value, "knowledge_kb_read");
    return value as KbReadBatchResult | null;
  }

  // The actor document of a shared knowledge base of this server (unit KF3), with its public key, or null when the number is not a knowledge base actor. The sidecar gives the document without a change.
  async kbActor(number: string): Promise<Record<string, unknown> | null> {
    const value = await this.#call("GET", `/knowledge-kb-actors/${encodeURIComponent(number)}`);
    if (value !== null) kbActorDocumentShape(value, "knowledge_kb_actor");
    return value === null ? null : (value as { document: Record<string, unknown> }).document;
  }

  // The key pairs of a knowledge base actor of this server, or null.
  async kbActorKeys(number: string): Promise<ActorKeys | null> {
    const value = await this.#call("GET", `/knowledge-kb-actors/${encodeURIComponent(number)}/keys`);
    if (value !== null) keysShape(value, "knowledge_kb_actor_keys");
    return value as ActorKeys | null;
  }

  // A collection of a knowledge base actor (followers, outbox, documents), or one document (`document` is its ID), for another server. signer is the actor whose signature is valid, or null. null: Claire refused the read, and the caller answers 404.
  async kbActorPart(number: string, part: { collection: "followers" | "outbox" | "documents"; document?: string }, query: { signer: string | null; page?: string; maxId?: string }): Promise<Record<string, unknown> | null> {
    const params = new URLSearchParams();
    if (query.signer !== null) params.set("signer", query.signer);
    if (query.page !== undefined) params.set("page", query.page);
    if (query.maxId !== undefined) params.set("max_id", query.maxId);
    const path = part.document === undefined ? part.collection : `${part.collection}/${encodeURIComponent(part.document)}`;
    const value = await this.#call("GET", `/knowledge-kb-actors/${encodeURIComponent(number)}/${path}${params.size > 0 ? `?${params}` : ""}`);
    if (value !== null) kbActorDocumentShape(value, "knowledge_kb_actor_part");
    return value === null ? null : (value as { document: Record<string, unknown> }).document;
  }

  // Takes the outbound activities of the knowledge federation that are ready. Each one has a lease.
  async knowledgeOutboxTasks(limit?: number): Promise<KnowledgeOutboxTask[]> {
    const value = await this.#call("GET", `/knowledge-outbox-tasks${limit === undefined ? "" : `?limit=${limit}`}`);
    if (value === null) throw new InternalApiError(404, "not_found");
    knowledgeOutboxTasksShape(value, "knowledge_outbox_tasks");
    return (value as { tasks: KnowledgeOutboxTask[] }).tasks;
  }

  // Gives the result of one delivery: "delivered", "retry" (Claire gives the task again later), or "rejected" (the delivery is not possible). Returns the state of the task, or null when there is no such task.
  async ackKnowledgeOutboxTask(id: number, result: "delivered" | "retry" | "rejected", errorCode: string | null): Promise<string | null> {
    const value = await this.#call("POST", `/knowledge-outbox-tasks/${id}/ack`, { result, error_code: errorCode });
    if (value === null) return null;
    knowledgeOutboxAckShape(value, "knowledge_outbox_ack");
    return (value as { status: string }).status;
  }

  // Takes the reads of documents of other servers that wait. Each one has a lease.
  async knowledgeRemoteReads(limit?: number): Promise<RemoteRead[]> {
    const value = await this.#call("GET", `/knowledge-remote-reads${limit === undefined ? "" : `?limit=${limit}`}`);
    if (value === null) throw new InternalApiError(404, "not_found");
    remoteReadsShape(value, "knowledge_remote_reads");
    return (value as { reads: RemoteRead[] }).reads;
  }

  // Gives the answer of one read. null: Claire has no read that waits with that ID.
  async recordRemoteRead(result: RemoteReadResult): Promise<RemoteReadRecorded | null> {
    const value = await this.#call("POST", "/knowledge-remote-reads", result);
    if (value !== null) remoteReadRecordedShape(value, "knowledge_remote_read");
    return value as RemoteReadRecorded | null;
  }

  // One cursor page of the published objects of an actor, or null when the account is not an actor.
  async actorOutbox(publicId: string, page: { limit?: number; maxId?: string; minId?: string } = {}): Promise<ActorOutboxPage | null> {
    const query = new URLSearchParams();
    if (page.limit !== undefined) query.set("limit", String(page.limit));
    if (page.maxId !== undefined) query.set("max_id", page.maxId);
    if (page.minId !== undefined) query.set("min_id", page.minId);
    const value = await this.#call("GET", `/actors/${encodeURIComponent(publicId)}/outbox${query.size > 0 ? `?${query}` : ""}`);
    if (value !== null) actorOutboxShape(value, "outbox");
    return value as ActorOutboxPage | null;
  }

  async actorFeatured(publicId: string): Promise<ActorFeaturedPage | null> {
    const value = await this.#call("GET", `/actors/${encodeURIComponent(publicId)}/featured`);
    if (value !== null) actorFeaturedShape(value, "actor_featured");
    return value as ActorFeaturedPage | null;
  }

  async actorFeaturedTags(publicId: string): Promise<ActorFeaturedTagsPage | null> {
    const value = await this.#call("GET", `/actors/${encodeURIComponent(publicId)}/featured-tags`);
    if (value !== null) actorFeaturedTagsShape(value, "actor_featured_tags");
    return value as ActorFeaturedTagsPage | null;
  }
}
