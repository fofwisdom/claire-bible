// Public federation surface of the sidecar: WebFinger, NodeInfo, actor documents, the server actor (phase FP1), inboxes, the followers collection (unit FP2-3), published objects, the outbox collection, and the handoff of outbox tasks (unit FP3-3) (design Sections 5 and 9).
//
// Rules of this module:
// - Claire is canonical. Each request reads account data through the internal API. The sidecar stores no account data.
// - All URLs come from the canonical origin that Claire supplies. The request Host header and the X-Forwarded-* headers do not change a URL in an answer.
// - The inbox paths accept POST. On all other paths a method that is not GET or HEAD gets 405.
// - Fedify verifies each inbox activity. Claire makes the decision for each verified activity (design Section 6.3). The sidecar does not accept an activity on behalf of Claire: if the internal API is not available, the listener fails and the Fedify inbox queue tries again.
// - The sidecar keeps the rules for other servers in memory (contract 1.29: the suspended domains, the unavailable hosts, and the purged hosts) and reads them again when the entity tag in the config changes. A suspended domain is a blocked domain: an activity from it gets 403 after the signature check, goes to no listener work, and gets no reply.
// - A host that is unavailable gets no delivery (FEDERATED_SERVER_MANAGEMENT_DESIGN.md Section 7.3): its followers are not recipients, and a client task for it is rejected with `server_unavailable`. An inbound request of such a host is processed as each other request, and a reply to a verified inbound activity is sent.
// - Reports about other servers (design Sections 6.2, 7.2, 7.4, and 9; server_reports.ts, purge.ts): one time each 60 seconds and at the stop, the sidecar gives Claire the sums of the delivery attempts and of the refused inbox requests for each host, gives again each inbox that Fedify gave up and Claire did not get, and deletes the Fedify data of the hosts that an administrator purged.
// - The followers collection shows the total to the public and no follower.
// - Each answer has the header SIDECAR_HEADER with a random value of this process. The public self-check uses it to see that a request through the public origin gets to this sidecar. The value shows no server data.
// - Cookie and Authorization headers are removed before a request gets to Fedify. A response never sets a cookie.
// - Federation has no switch (FEDERATION_GO_LIVE_DESIGN.md decision GD4). The mode is not a condition: the server actor, the knowledge federation, and the account actors work in single mode too (KNOWLEDGE_FEDERATION_DESIGN.md Section 15 rule 5, KD2); Claire decides which account is an actor.
// - The option that permits private network addresses is never set (design Section 13, FS1). A test reads this directory to make sure.
// - A published object is an Article. Claire supplies its canonical form and decides if it is public. A deleted object gets 410 with a Tombstone.
// - The outbox collection has one Create for each public object. The item refers to the object by its ID.
// - An actor task becomes Update(Person) or Delete(Person) (unit FP3-4). A purged actor gets 410 with a Tombstone.
// - An outbox task becomes one activity with a stable ID: a second handoff of the same task makes the same activity, and a remote server makes no second object (design Section 9.3). The sidecar acknowledges a task only after Fedify took the activity.
// - A delivery does not go to a follower on a blocked domain.
// - A Create, an Update, or an Announce of a post, a Delete of an object, and an Undo(Announce) go to Claire as a timeline event with the normal form of the object (unit FP4-4). The sidecar fetches the object of an Announce and the parents of a reply only when Claire says that an account follows the actor. All other activities go to Claire as an inbox event.
// - Inbound interactions with an account (contract 1.4, unit FP4-8): a Create from an actor that no account follows is a timeline event only when its object, as it is in the activity, mentions an actor of this server or is a reply to an object of this server; nothing is fetched for it. A Like or an Announce of an object of this server, and the Undo of one, stay inbox events: Claire counts them. For a non-public message, Claire can answer with automatic notices; the sidecar sends each one as a Note to the sender only, with the ID {actor}#auto-replies/{digest of the object ID}.
// - A thread fetch task (contract 1.5, unit FP4-6) has no activity: the sidecar fetches the objects of a thread and gives them to Claire (context.ts).
// - An own note (contract 1.6, unit FP4-9) has the object path of the published documents: one dispatcher for the two (RT7). A deleted note gets 410 with a Tombstone whose formerType is Note. The outbox collection has the notes too. An interaction task becomes Create, Update, or Delete of a Note, or Like, Announce, and their Undo (notes.ts).
// - Quotes (contract 1.7, unit FP4-9Q, quotes.ts): an Article and a Note have canQuote from the quote policy that Claire gives. A QuoteRequest for an object of this server, and an Accept or a Reject of the quote request of an own note, go to Claire as quote events. An approved request is a QuoteAuthorization at /ap/quote-authorizations/{id}; a revoked one gets 410 with a Tombstone.
// - Federation of shared knowledge (KNOWLEDGE_FEDERATION_DESIGN.md, units KF1 and KF2, knowledge.ts): an inbound activity whose @context has the Claire context goes to Claire as a knowledge activity, with its JSON as it came; it is not an inbox event and not a timeline event. Such an activity does not go through the inbox listener of Fedify: Fedify reads an activity into its own vocabulary, which has no Grant and no Revoke, and it does not keep the JSON of each type as it came. The sidecar verifies the HTTP signature of the request and gives Claire the body and the actor of the key; Claire keeps the activity in its inbox journal and makes each other check. The collections /ap/kb and /ap/themes answer a signed GET: the sidecar verifies the signature, and Claire decides and gives the document. A job reads the known servers and their /kb collections with the key of the server actor.
// - A client task (contract 1.3, unit FP4-3) becomes Follow, Undo(Follow), or Reject(Follow). A Follow has the ID {actor}#follows/{following_id}; an Accept or a Reject of it is matched by that ID, and its object is never fetched (RT1). A follow of an actor on a blocked domain is not sent.

import { type Context, type DocumentLoader, type Federation, type FederationOptions, type FederationQueueOptions, generateCryptoKeyPair, type HttpMessageSignaturesSpec, type InboxContext, type InboxRequestReport, importJwk, type KvStore, type MessageQueue, signRequest, verifyRequest, verifyRequestDetailed } from "@fedify/fedify";
import { createFederationDebugger } from "@fedify/debugger";
import { FedifySpanExporter } from "@fedify/fedify/otel";
import { AlwaysOnSampler, BasicTracerProvider, SimpleSpanProcessor } from "@opentelemetry/sdk-trace-base";
import { Accept, Activity, Add, type Actor, Announce, Application, Article, Block, Create, CryptographicKey, Delete, Flag, Follow, getTypeId, isActor, LanguageString, Mention, Move, Note, PUBLIC_COLLECTION, type Recipient, Reject, Remove, Tombstone, Undo, Update } from "@fedify/fedify/vocab";
import { getUserAgent, preloadedContexts } from "@fedify/vocab-runtime";
import "./claire_contexts.ts";
import { type ActorProfileSummary, type ClientTask, type HeartbeatLoops, type InboxActor, type InboxDecision, type InboxEvent, InternalApiError, isPubliclyFetchableVisibility, type KnowledgeActivityResult, type KnowledgeSelfCheck, type ProbeAnswer, type PublicSelfCheck, SCRIPTORIUM_ACTOR_ID, SERVER_ACTOR_ID, type ServerConfig, type InternalApi, type OutboxTask, type ResolvedActor, type Traffic, type TimelineActor, type TimelineEvent, type TimelineNotice, type TimelineObject, NonceCache, verifyInternalRequest } from "./internal_api.ts";
import { buildPerson, instant, PUBLIC_ID, SERVER_ACTOR_USERNAME } from "./actors.ts";
import { articleUri, authorizeRequestObject, buildArticle, type RequestAuthState } from "./objects.ts";
import { OUTBOX_PAGE_SIZE } from "./collections.ts";
import { assembleFederationBuilder, federationRuntimeOptions } from "./federation.ts";
import { CONTEXT_TASK_BATCH, processContextTasks } from "./context.ts";
// Answer attribution and traffic counters of the readiness checks (contract 1.13).
import { classifyAnswer, deliveryFailureClass, federationMeterProvider, noAnswer, probeAnswer, SELF_CHECK_HEADER, SIDECAR_HEADER, TrafficCounters } from "./probes.ts";
// Federation of shared knowledge (units KF1 to KF3).
import { pinnedFetch, PrivateAddressError } from "./pinned_fetch.ts";
import { createKeyAddressCheck, KeyAddressNotice } from "./key_address.ts";
import { ACCOUNT_SIGNER_PREFIX, KB_ACTOR_PATH, KNOWLEDGE_COLLECTION_PATHS, type KnowledgeDeliveryCounters, type KnowledgeDeliveryDeps, knowledgeDocumentOf, KNOWLEDGE_OUTBOX_BATCH, KNOWLEDGE_READ_BATCH, type KnowledgeReadCounters, privateNetworkAddressCheck, processKnowledgeOutbox, processKnowledgeReads, processRemoteReads, SERVER_SIGNER } from "./knowledge.ts";
import { discoverHosts, parseDiscoverTarget } from "./discover.ts";
import { type DnsResolver, PRIVATE_BLOCKED_FLUSH_MS, PrivateBlockedCollector, type PrivateNetworkPolicy } from "./private_network.ts";
import { actorProfile, actorSummary, actorType, captureFetchedDocuments, classifyVisibility, isKbActorIri, isPost, isPublic, type LoadOptions, localMentions, noFetch, normalObject, type Post, timelineActorProfile } from "./timeline.ts";
// Outbound interactions (contract 1.6, unit FP4-9).
import { Object as ASObject } from "@fedify/fedify/vocab";
import { actorAddressHost, buildNote, handOffInteraction, knownMentions, SERVER_UNAVAILABLE, withNoteAttachmentMetadata } from "./notes.ts";
import { compatibleActorId, compatibleActorSubId, compatibleObjectId, type DidKeyMaterial, didKeyMaterialFromPair, haveSameAuthority, httpHostOf, isSupportedApUrl, parseApUrl, parseGatewayPath, portableDidOf, samePortableOrHttpId, signIfPortable, signJsonLdMap, signWithExtensionJsonLd } from "./portable.ts";
// Quotes (contract 1.7, unit FP4-9Q).
import { quoteEventOf } from "./quotes.ts";
import { renditionFields, withRenditionFields } from "./renditions.ts";
import { type LaneBObjectCollectionName, OBJECT_COLLECTION_PATH, RENDITION_BODY_PATH, RENDITION_BODY_TRANSLATION_PATH, SOURCE_INDEX_PATH } from "./object_collections.ts";
import { OPINION_TASK_BATCH, processOpinionTasks } from "./opinions.ts";
import { FILL_TASK_BATCH, processFillTasks } from "./fills.ts";
// Fediverse lookup for Claire (FEDERATION.md Section 30).
import { fediverseLookup, lookupTarget } from "./lookup.ts";
import { logError, logInfo, logWarn } from "./log.ts";
// Diagnostic records of the federation traffic (contract 1.26).
import { FederationDiagnostics, type FedifyFailure, fedifyReason, keyFetchReason, keyIdHost, signatureForm, signatureHint } from "./diagnostics.ts";
import type { InboundDecisionRecord, InboxKind } from "./internal_api.ts";
// Reports about other servers and the purge of a server (contract 1.29, extended in contract 1.39).
import { ContractError, type DeliveryGone, PRIVATE_BLOCKED_REPORT_MAX, type PrivateAllowlistRule, type PrivateBlockedContext, type PurgedHost, REPORT_ITEMS } from "./internal_api.ts";
import { HOST_KV_PREFIXES, purgeHosts } from "./purge.ts";

// The USERNAME of the server actor. Claire reserves this word, so no account can have it.
export { OUTBOX_PAGE_SIZE, SERVER_ACTOR_USERNAME };
export const KEY_CACHE_SECONDS = 60;
export const CONFIG_CACHE_SECONDS = 5;
export { SIDECAR_HEADER };
export const SELF_CHECK_PATH = "/ap/self-check";
export const SELF_CHECK_TTL_SECONDS = 60;
export const SELF_CHECK_REQUEST_TIMEOUT_MS = 10_000;
export const SELF_CHECK_DEADLINE_MS = 20_000;
export const KNOWLEDGE_SELF_CHECK_PATHS = ["/.well-known/nodeinfo", "/nodeinfo/2.1", "/ap/actors/server", "/ap/kb", "/ap/themes", "/ap/kb/0", "/ap/inbox"] as const;
export const AS2_CONTEXT = "https://www.w3.org/ns/activitystreams";
// The Accept header of a read of an ActivityPub document, in the two forms that other servers send.
export const ACTIVITY_ACCEPT = 'application/activity+json, application/ld+json; profile="https://www.w3.org/ns/activitystreams"';
// The two signature forms of a delivery of Fedify (the "double knock").
export const SIGNATURE_FORMS = { draft_cavage: "draft-cavage-http-signatures-12", rfc9421: "rfc9421" } as const;

const FEDERATION_PATHS = /^\/(?:\.well-known\/(?:webfinger|nodeinfo|apgateway\/.+)|nodeinfo\/2\.1|ap\/.+)$/;
// The inbox of a knowledge base actor (/ap/kb/{number}/inbox) gets only activities of the knowledge federation. Personal portable actors may receive inbox deliveries under /.well-known/apgateway/{did}.../inbox.
const INBOX_PATHS = /^\/(?:ap\/(?:inbox|actors\/[^/]+\/inbox|kb\/[1-9][0-9]{0,18}\/inbox)|\.well-known\/apgateway\/[^/]+\/(?:.+\/)?inbox)$/;
const KB_ACTOR_INBOX_RE = /^\/ap\/kb\/([1-9][0-9]{0,18})\/inbox$/;
const KB_RELAY_DEDUP_TTL = Temporal.Duration.from({ hours: 24 });
const LANG_TAG_RE = /^[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8}){0,3}$/;
const OBJECT_PATH = /^\/ap\/objects\/([1-9][0-9]{0,18})$/;
const IPV4 = /^[0-9]{1,3}(?:\.[0-9]{1,3}){3}$/;
// The largest page of the internal followers endpoint.
const FOLLOWERS_PAGE_SIZE = 80;
// The number of outbox tasks that one poll takes.
export const OUTBOX_TASK_BATCH = 10;
// The part of the body of a knowledge activity request to Claire that is not the activity: the keys, the signer, and the recipient.
const KNOWLEDGE_ENVELOPE_BYTES = 8192;
// The largest number of inboxes that Fedify gave up and that wait for Claire. An entry over the limit removes the oldest one.
export const GONE_BACKLOG_MAX = 500;
const REMOVED_REQUEST_HEADERS = ["cookie", "authorization", "forwarded", "x-forwarded-for", "x-forwarded-host", "x-forwarded-proto", "x-forwarded-port"];

const DEBUG_PATH_PREFIX = "/__debug__";

// Checks CLAIRE_FEDIFY_DEBUG=1 safely so restricted production --allow-env flags never throw NotCapable.
export function isFedifyDebugEnabled(override?: boolean): boolean {
  if (override !== undefined) return override;
  try {
    if (Deno.permissions.querySync({ name: "env", variable: "CLAIRE_FEDIFY_DEBUG" }).state !== "granted") return false;
    return Deno.env.get("CLAIRE_FEDIFY_DEBUG") === "1";
  } catch {
    return false;
  }
}

export interface SidecarOptions {
  api: InternalApi;
  kv: KvStore;
  queue?: MessageQueue | FederationQueueOptions;
  serviceKey?: Uint8Array<ArrayBuffer> | null;
  debug?: boolean;
  // Set true by main.ts after ssrfGuardFetch wraps realFetch on globalThis.fetch (Section 7.2).
  ssrfGuardInstalled?: boolean;
  // Outbound fetch used by Related Host Discovery (realFetch in main.ts, bypassing persistent-only ssrfGuardFetch).
  discoveryFetch?: typeof fetch;
  discoveryResolve?: DnsResolver;
  discoveryScheme?: "https" | "http";
  // Optional callback that triggers an immediate task poll when Claire sends POST /internal/wake.
  onWake?: () => void;
  // Unix time in seconds.
  now?: () => number;
}

// Numbers of inbox activities since the start of this process, by result.
export interface InboxCounters {
  accepted: number;
  rejected: number;
  ignored: number;
  blocked: number;
  dropped: number;
}

// Numbers of outbox tasks since the start of this process, by result. failed: an error occurred, there was no acknowledgement, and Claire gives the task again after the lease.
export interface OutboxCounters {
  handed_off: number;
  rejected: number;
  failed: number;
}

function text(status: number, body: string, headers: Record<string, string> = {}): Response {
  return new Response(body, { status, headers: { "content-type": "text/plain; charset=utf-8", ...headers } });
}

// The host of the actor of an activity document, or null. This reads the body before the signature check, only to select the 403 answer after the check.
function actorHost(body: Uint8Array): string | null {
  try {
    const document = JSON.parse(new TextDecoder().decode(body));
    let actor = document?.actor;
    if (Array.isArray(actor)) actor = actor[0];
    if (typeof actor === "object" && actor !== null) actor = actor.id;
    return typeof actor === "string" ? new URL(actor).hostname : null;
  } catch {
    return null;
  }
}

// The type and the ID of an activity document, or nulls. Only for the diagnostic records (contract 1.26): the values are not verified.
function activityFields(body: Uint8Array | null): { type: string | null; id: string | null } {
  try {
    const document = body === null ? null : JSON.parse(new TextDecoder().decode(body));
    return { type: typeof document?.type === "string" ? document.type.slice(0, 64) : null, id: typeof document?.id === "string" ? document.id.slice(0, 512) : null };
  } catch {
    return { type: null, id: null };
  }
}

// The kind of an inbox path for the diagnostic records, or null for a path that is not an inbox.
function inboxKindOf(path: string): InboxKind | null {
  if (path === "/ap/inbox") return "shared";
  if (!INBOX_PATHS.test(path)) return null;
  return path.startsWith("/ap/kb/") ? "kb" : "personal";
}

// Fedify 2.4.7 rejects RFC 9421 POST requests without `content-digest` (GHSA-hf54-gfqq-c65c); keep this pre-check so diagnostics record the specific `digest_not_signed` reason instead of `invalid_signature`.
function hasUnsignedRfc9421Digest(method: string, headers: Headers): boolean {
  if (method === "GET" || method === "HEAD") return false;
  const signatureInput = headers.get("signature-input");
  return signatureInput !== null && signatureInput.split("=(").length !== signatureInput.split('"content-digest"').length;
}

// Reads a request body of `limit` bytes at most. Returns null for a larger body.
async function readLimited(request: Request, limit: number): Promise<Uint8Array<ArrayBuffer> | null> {
  const declared = Number(request.headers.get("content-length") ?? "0");
  if (Number.isFinite(declared) && declared > limit) return null;
  const chunks: Uint8Array[] = [];
  let size = 0;
  if (request.body !== null) {
    for await (const chunk of request.body) {
      size += chunk.byteLength;
      if (size > limit) return null;
      chunks.push(chunk);
    }
  }
  const body = new Uint8Array(size);
  let offset = 0;
  for (const chunk of chunks) {
    body.set(chunk, offset);
    offset += chunk.byteLength;
  }
  return body;
}

function notFound(): Response {
  return new Response("Not Found", { status: 404, headers: { "content-type": "text/plain; charset=utf-8" } });
}

function loopErrorCode(error: unknown): string {
  const raw = error instanceof InternalApiError ? error.code : (error as { name?: string })?.name ?? "error";
  const normalized = raw.toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, "").slice(0, 64);
  return normalized || "error";
}

// One self-check request that this process sent (GF6, GF8, GF9). The nonce of the request is the key of the entry.
type ProbeEntry = {
  origin: string;
  host: string;
  createdAt: number;
  expiresAt: number;
  // The path with the query and the Host that this process got for the nonce. null: the request did not come.
  received: { target: string; host: string } | null;
  // The signed POST of GF9 only.
  signed: boolean;
  signedSeen: boolean;
  signedResult: "ok" | "signature_invalid" | null;
};

// The path and the query parameters of two request targets are the same. The percent-encoding of the query can be different.
function sameTarget(sent: string, received: string): boolean {
  const a = new URL(sent, "http://probe.invalid");
  const b = new URL(received, "http://probe.invalid");
  return a.pathname === b.pathname && JSON.stringify([...a.searchParams]) === JSON.stringify([...b.searchParams]);
}

// TLS terminates at the external reverse proxy and the edge forwards plain HTTP without X-Forwarded-Proto.
// Restore the canonical scheme from Claire's origin so RFC 9421 @target-uri verification sees https:// while keeping the received host, path, and query intact.
function withCanonicalScheme(requestUrl: string, canonicalOrigin: string): string {
  const url = new URL(requestUrl);
  url.protocol = new URL(canonicalOrigin).protocol;
  return url.href;
}

const MAX_INBOUND_RAW_CACHE = 512;

function extractEmbeddedBlurhashObject(body: Uint8Array): { key: string; rawObject: Record<string, unknown> } | null {
  const text = new TextDecoder().decode(body);
  if (!text.includes("blurhash")) return null;
  try {
    const parsed = JSON.parse(text);
    if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed)) return null;
    const activity = parsed as Record<string, unknown>;
    const activityId = typeof activity.id === "string" ? activity.id : null;
    const obj = activity.object;
    if (activityId === null || typeof obj !== "object" || obj === null || Array.isArray(obj)) return null;
    const rawObject = obj as Record<string, unknown>;
    const objectId = typeof rawObject.id === "string" ? rawObject.id : null;
    return objectId === null ? null : { key: `${activityId}\0${objectId}`, rawObject };
  } catch {
    return null;
  }
}

interface PortableObjectReplyTarget {
  type: "Accept" | "Reject";
  document: Record<string, unknown>;
  idUrl: URL;
  actorUrl: URL;
  objUrl: URL;
  recipient: string | null;
  gatewayDid: string | null;
}

function parseNonPortableHttpUrl(raw: unknown): URL | null {
  if (typeof raw !== "string" || !URL.canParse(raw)) return null;
  const url = new URL(raw);
  if (url.protocol !== "https:" && url.protocol !== "http:") return null;
  return portableDidOf(url) === null ? url : null;
}

export class Sidecar {
  readonly #api: InternalApi;
  readonly #kv: KvStore;
  readonly #queue: MessageQueue | FederationQueueOptions | undefined;
  readonly #serviceKey: Uint8Array<ArrayBuffer> | null;
  // The nonces of the accepted requests of Claire to /internal/* (replay protection).
  readonly #internalNonces = new NonceCache();
  readonly #debug: boolean;
  readonly #ssrfGuardInstalled: boolean;
  readonly #discoveryFetch: typeof fetch | undefined;
  readonly #discoveryResolve: DnsResolver | undefined;
  readonly #discoveryScheme: "https" | "http" | undefined;
  readonly #onWake: (() => void) | null;
  readonly #now: () => number;
  #config: { value: ServerConfig; expires: number } | null = null;
  #federation: { origin: string; handleHost: string; allowPrivate: boolean; version: string; value: Federation<void> } | null = null;
  #tracerProvider: BasicTracerProvider | null = null;
  #queueAbort: AbortController | null = null;
  readonly #inboxBodies = new WeakMap<Request, Uint8Array>();
  readonly #authState = new WeakMap<Request, RequestAuthState>();
  readonly #relayedKbByCtx = new WeakMap<object, string>();
  readonly #scribeDeniedByEventId = new Map<string, string>();
  readonly #inboundObjects = new Map<string, { rawObject: Record<string, unknown>; token: symbol }>();
  readonly #keys = new Map<string, { pairs: CryptoKeyPair[]; didKey: DidKeyMaterial | null; expires: number }>();
  // The rules for other servers (contract 1.29, extended in contract 1.39), with the entity tag of the config that they came with.
  #rules: { etag: string; suspended: Set<string>; unavailable: Set<string>; purged: PurgedHost[]; privateAllowlist: PrivateAllowlistRule[] } | null = null;
  readonly #privateBlocked = new PrivateBlockedCollector();
  #privateBlockedFlushTimer: ReturnType<typeof setTimeout> | null = null;
  // The time of the last purge of each host that this process handled.
  readonly #purged = new Map<string, number>();
  // The inboxes that Fedify gave up and that Claire did not get: the next report gives them again.
  readonly #goneBacklog: DeliveryGone[] = [];
  #reportRun: Promise<void> | null = null;
  readonly counters: InboxCounters = { accepted: 0, rejected: 0, ignored: 0, blocked: 0, dropped: 0 };
  readonly outboxCounters: OutboxCounters = { handed_off: 0, rejected: 0, failed: 0 };
  // Numbers of inbound activities of the knowledge federation since the start of this process, by the decision of Claire.
  readonly knowledgeCounters: Record<KnowledgeActivityResult["decision"], number> = { processed: 0, failed: 0, refused: 0, duplicate: 0, rejected: 0 };
  readonly knowledgeReadCounters: KnowledgeReadCounters = { servers_ok: 0, servers_failed: 0, collections_ok: 0, collections_failed: 0 };
  // Numbers of outbound activities of the knowledge federation and of reads for a curation (unit KF3).
  readonly knowledgeDeliveryCounters: KnowledgeDeliveryCounters = { delivered: 0, retry: 0, rejected: 0, held: 0, reads_ok: 0, reads_failed: 0 };
  #selfCheckKey: Promise<CryptoKeyPair> | null = null;
  readonly #probes = new Map<string, ProbeEntry>();
  // The warning for a signed inbox request whose key host the address check refuses (key_address.ts).
  readonly #keyAddressNotice = new KeyAddressNotice(
    () => this.#now(),
    createKeyAddressCheck(() => this.privateNetworkPolicy(), {
      onBlockedSubdomain: (host, parentHost, context) => this.recordBlockedSubdomain(host, parentHost, context),
    }),
  );
  readonly #traffic = new TrafficCounters(() => this.#now());
  // The delivery journal and the inbound records of the heartbeat (contract 1.26).
  readonly diagnostics = new FederationDiagnostics(() => this.#now());
  readonly #loops: HeartbeatLoops = {
    knowledge_reads: { running: false, progress_at: null, error: null, error_at: null },
    knowledge_exchange: { running: false, progress_at: null, error: null, error_at: null },
  };

  constructor(options: SidecarOptions) {
    this.#api = options.api;
    this.#kv = options.kv;
    this.#queue = options.queue;
    this.#serviceKey = options.serviceKey ?? null;
    this.#debug = isFedifyDebugEnabled(options.debug);
    this.#ssrfGuardInstalled = options.ssrfGuardInstalled ?? false;
    this.#discoveryFetch = options.discoveryFetch;
    this.#discoveryResolve = options.discoveryResolve;
    this.#discoveryScheme = options.discoveryScheme;
    this.#onWake = options.onWake ?? null;
    this.#now = options.now ?? (() => Date.now() / 1000);
  }

  get allowPrivateEnabled(): boolean {
    return this.#federation?.allowPrivate ?? false;
  }

  close(): void {
    this.#queueAbort?.abort();
    this.#queueAbort = null;
    if (this.#privateBlockedFlushTimer !== null) {
      clearTimeout(this.#privateBlockedFlushTimer);
      this.#privateBlockedFlushTimer = null;
    }
    void this.#tracerProvider?.shutdown();
    this.#tracerProvider = null;
  }

  // Returns the current private network policy for ssrfGuardFetch, pinnedFetch, and key address checks.
  async privateNetworkPolicy(): Promise<PrivateNetworkPolicy> {
    const config = await this.config();
    if (config.allow_private_addresses) return { allowAllPrivate: true, allowlist: [] };
    const rules = await this.#serverRules();
    return { allowAllPrivate: false, allowlist: rules.privateAllowlist };
  }

  // Buffers a blocked-subdomain event and schedules a debounced flush to Claire (Section 7.4).
  recordBlockedSubdomain(host: string, parentHost: string, context: PrivateBlockedContext): void {
    this.#privateBlocked.record(host, parentHost, context, this.#now());
    if (this.#privateBlockedFlushTimer === null) {
      this.#privateBlockedFlushTimer = setTimeout(() => {
        this.#privateBlockedFlushTimer = null;
        void this.#reportPrivateBlocked().catch((error) => {
          logError(`private-blocked debounced flush failed: ${(error as Error).name}: ${(error as Error).message}`);
        });
      }, PRIVATE_BLOCKED_FLUSH_MS);
    }
  }

  async config(): Promise<ServerConfig> {
    const now = this.#now();
    if (this.#config === null || this.#config.expires <= now) {
      this.#config = { value: await this.#api.config(), expires: now + CONFIG_CACHE_SECONDS };
      // The reports about other servers do not contain this server (server_reports.ts).
      this.diagnostics.reports.setOwnHost(new URL(this.#config.value.canonical_origin).hostname);
    }
    return this.#config.value;
  }

  serverActorUrl(config: ServerConfig): string {
    return `${config.canonical_origin}/ap/actors/${SERVER_ACTOR_ID}`;
  }

  // A random value of this process. It is in the header SIDECAR_HEADER of each answer.
  readonly marker: string = crypto.randomUUID();

  async handle(request: Request): Promise<Response> {
    this.#recordProbe(request);
    const response = await this.#respond(request);
    if (response.status === 401 && request.method === "POST" && INBOX_PATHS.test(new URL(request.url).pathname)) await this.#noticeKeyAddress(request.headers);
    const headers = new Headers(response.headers);
    headers.set(SIDECAR_HEADER, this.marker);
    headers.delete("set-cookie");
    if (request.method === "HEAD") {
      await response.body?.cancel();
      return new Response(null, { status: response.status, statusText: response.statusText, headers });
    }
    return new Response(response.body, { status: response.status, statusText: response.statusText, headers });
  }

  // For a refused key address, Fedify writes only `Disallowed private URL: {key URL}` (fedify.utils.docloader). The warning adds the address that the DNS of this server gave and the repair: the operator must repair the DNS of the server (FEDERATION.md Section 4.3).
  async #noticeKeyAddress(requestHeaders: Headers): Promise<void> {
    try {
      if ((await this.config()).allow_private_addresses) return;
      const notice = await this.#keyAddressNotice.notice(requestHeaders);
      if (notice !== null) logWarn(notice);
    } catch {
      // Without the config there is no notice. The answer does not change.
    }
  }

  async #handleInternalWebFinger(request: Request): Promise<Response> {
    if (request.method !== "GET") return text(405, "Method Not Allowed", { allow: "GET" });
    if (this.#serviceKey === null || !(await verifyInternalRequest(request, this.#serviceKey, this.#now(), this.#internalNonces))) {
      return text(401, "Unauthorized");
    }
    const resource = new URL(request.url).searchParams.get("resource")?.trim() ?? "";
    if (!resource) return text(400, "Missing resource parameter");
    let config: ServerConfig;
    try {
      config = await this.config();
    } catch (error) {
      logError(`internal federation API is not available: ${(error as Error).name}: ${(error as Error).message}`);
      return text(503, "Service Unavailable", { "retry-after": "5" });
    }
    const ctx = (await this.#federationFor(config)).createContext(new URL(config.canonical_origin), undefined);
    const jrd = await ctx.lookupWebFinger(resource);
    if (jrd === null) return notFound();
    return new Response(JSON.stringify(jrd), { status: 200, headers: { "content-type": "application/jrd+json; charset=utf-8", "cache-control": "no-store" } });
  }

  // Fediverse lookup for Claire (FEDERATION.md Section 30): `target` is a handle or an address, `actor` is the public ID of the account whose key signs the reads. The work is in lookup.ts.
  async #handleInternalLookup(request: Request): Promise<Response> {
    if (request.method !== "GET") return text(405, "Method Not Allowed", { allow: "GET" });
    if (this.#serviceKey === null || !(await verifyInternalRequest(request, this.#serviceKey, this.#now(), this.#internalNonces))) {
      return text(401, "Unauthorized");
    }
    const params = new URL(request.url).searchParams;
    const actor = params.get("actor") ?? "";
    if (actor !== SERVER_ACTOR_ID && !PUBLIC_ID.test(actor)) return text(400, "Missing or bad actor parameter");
    const skipCountsParam = params.get("skip_counts");
    if (skipCountsParam !== null && skipCountsParam !== "0" && skipCountsParam !== "1") return text(400, "Missing or bad skip_counts parameter");
    const skipCounts = skipCountsParam === "1";
    try {
      const config = await this.config();
      const target = lookupTarget(params.get("target") ?? "", config.canonical_origin);
      if (target === null) return text(400, "Missing or bad target parameter");
      const ctx = (await this.#federationFor(config)).createContext(new URL(config.canonical_origin), undefined);
      // An account without a key is not an actor. Fedify gives a loader without a signature for it (`getDocumentLoader` does not throw), so the keys are checked here.
      if ((await ctx.getActorKeyPairs(actor)).length === 0) return notFound();
      const deps = { ctx, documentLoader: await ctx.getDocumentLoader({ identifier: actor }), contextLoader: ctx.contextLoader, isBlocked: (host: string) => this.isBlocked(host), isUnavailable: (host: string) => this.isUnavailable(host) };
      return new Response(JSON.stringify(await fediverseLookup(deps, target, { skipCounts })), { status: 200, headers: { "content-type": "application/json; charset=utf-8", "cache-control": "no-store" } });
    } catch (error) {
      // The config, the keys, or the rules for other servers did not come from Claire.
      logError(`internal federation API is not available: ${(error as Error).name}: ${(error as Error).message}`);
      return text(503, "Service Unavailable", { "retry-after": "5" });
    }
  }

  // Bounded Related Host Discovery for Claire (PRIVATE_NETWORK_FEDERATION_DESIGN.md Section 5.3).
  async #handleInternalDiscoverHosts(request: Request): Promise<Response> {
    if (request.method !== "GET") return text(405, "Method Not Allowed", { allow: "GET" });
    if (this.#serviceKey === null || !(await verifyInternalRequest(request, this.#serviceKey, this.#now(), this.#internalNonces))) {
      return text(401, "Unauthorized");
    }
    let config: ServerConfig;
    try {
      config = await this.config();
    } catch (error) {
      logError(`internal federation API is not available: ${(error as Error).name}: ${(error as Error).message}`);
      return text(503, "Service Unavailable", { "retry-after": "5" });
    }
    const rawTarget = new URL(request.url).searchParams.get("target") ?? "";
    const parsed = parseDiscoverTarget(rawTarget, { canonicalOrigin: config.canonical_origin, handleHost: config.handle_host });
    if (!parsed.ok) {
      return new Response(JSON.stringify({ error: parsed.error }), { status: 400, headers: { "content-type": "application/json; charset=utf-8", "cache-control": "no-store" } });
    }
    let rules: { privateAllowlist: PrivateAllowlistRule[] };
    try {
      rules = await this.#serverRules();
    } catch (error) {
      logError(`internal federation API is not available: ${(error as Error).name}: ${(error as Error).message}`);
      return text(503, "Service Unavailable", { "retry-after": "5" });
    }
    const result = await discoverHosts(parsed.value, {
      allowlist: rules.privateAllowlist,
      fetch: this.#discoveryFetch,
      resolve: this.#discoveryResolve,
      scheme: this.#discoveryScheme,
      nowMs: () => this.#now() * 1000,
      signRequest: async (req: Request): Promise<Request | null> => {
        const pairs = await this.#keyPairs(SERVER_ACTOR_ID);
        if (pairs.length === 0) return null;
        return await signRequest(req, pairs[0].privateKey, new URL("#main-key", this.serverActorUrl(config)), { currentTime: instant(this.#now()) });
      },
    });
    return new Response(JSON.stringify(result), { status: 200, headers: { "content-type": "application/json; charset=utf-8", "cache-control": "no-store" } });
  }

  // Signed GET as SERVER_ACTOR_ID to a remote rendition body translation endpoint (FNU6 Lane B, contract 1.41).
  async #handleInternalRemoteBodyTranslation(request: Request): Promise<Response> {
    if (request.method !== "GET") return text(405, "Method Not Allowed", { allow: "GET" });
    if (this.#serviceKey === null || !(await verifyInternalRequest(request, this.#serviceKey, this.#now(), this.#internalNonces))) {
      return text(401, "Unauthorized");
    }
    const params = new URL(request.url).searchParams;
    const rawBodyIri = params.get("body_iri")?.trim() ?? "";
    const lang = params.get("lang")?.trim() ?? "";
    if (!rawBodyIri || !LANG_TAG_RE.test(lang)) return text(400, "Missing or bad parameters");
    let config: ServerConfig;
    try {
      config = await this.config();
    } catch (error) {
      logError(`internal federation API is not available: ${(error as Error).name}: ${(error as Error).message}`);
      return text(503, "Service Unavailable", { "retry-after": "5" });
    }
    let bodyUrl: URL;
    try {
      bodyUrl = new URL(rawBodyIri);
    } catch {
      return text(400, "Missing or bad body_iri parameter");
    }
    const allowHttp = new URL(config.canonical_origin).protocol === "http:";
    if ((bodyUrl.protocol !== "https:" && !(bodyUrl.protocol === "http:" && allowHttp)) || bodyUrl.href.length > 2048 || bodyUrl.search !== "" || bodyUrl.hash !== "") {
      return text(400, "Missing or bad body_iri parameter");
    }
    const targetUrl = new URL(`${bodyUrl.origin}${bodyUrl.pathname.replace(/\/$/, "")}/translations/${encodeURIComponent(lang)}`);
    const jsonReply = (status: "found" | "not_found" | "unavailable", translation: Record<string, unknown> | null) =>
      new Response(JSON.stringify({ status, translation }), { status: 200, headers: { "content-type": "application/json; charset=utf-8", "cache-control": "no-store" } });
    try {
      if (await this.isBlocked(targetUrl.hostname)) return jsonReply("unavailable", null);
      const checkAddress = privateNetworkAddressCheck(() => this.privateNetworkPolicy(), {
        onBlockedSubdomain: (host, parentHost, context) => this.recordBlockedSubdomain(host, parentHost, context),
      });
      try {
        await checkAddress(targetUrl);
      } catch {
        return jsonReply("unavailable", null);
      }
      const ctx = (await this.#federationFor(config)).createContext(new URL(config.canonical_origin), undefined);
      if ((await ctx.getActorKeyPairs(SERVER_ACTOR_ID)).length === 0) return jsonReply("unavailable", null);
      const documentLoader = await ctx.getDocumentLoader({ identifier: SERVER_ACTOR_ID });
      let remote: { document: unknown; documentUrl: string };
      try {
        remote = await documentLoader(targetUrl.href, { signal: AbortSignal.timeout(10_000) });
      } catch (error) {
        const status = (error as { response?: unknown } | null)?.response instanceof Response ? (error as { response: Response }).response.status : null;
        return jsonReply(status === 404 || status === 410 ? "not_found" : "unavailable", null);
      }
      if (new URL(remote.documentUrl).origin !== targetUrl.origin) return jsonReply("unavailable", null);
      if (typeof remote.document !== "object" || remote.document === null || Array.isArray(remote.document)) {
        return jsonReply("not_found", null);
      }
      const doc = remote.document as Record<string, unknown>;
      const resolvedLang = typeof doc.inLanguage === "string" ? doc.inLanguage : typeof doc.language === "string" ? doc.language : lang;
      const mapValue = (map: unknown): string | null => {
        if (typeof map !== "object" || map === null || Array.isArray(map)) return null;
        const entry = (map as Record<string, unknown>)[resolvedLang] ?? (map as Record<string, unknown>)[lang];
        return typeof entry === "string" ? entry : null;
      };
      const extractTranslator = (value: unknown): string | null => {
        if (typeof value === "string") return value;
        if (Array.isArray(value)) {
          for (const item of value) {
            const found = extractTranslator(item);
            if (found !== null) return found;
          }
          return null;
        }
        if (typeof value === "object" && value !== null) {
          const obj = value as Record<string, unknown>;
          if (typeof obj.id === "string") return obj.id;
          if (typeof obj["@id"] === "string") return obj["@id"];
        }
        return null;
      };
      const contentHtml = typeof doc.content === "string" ? doc.content : typeof doc.content_html === "string" ? doc.content_html : mapValue(doc.contentMap);
      if (contentHtml === null) return jsonReply("not_found", null);
      return jsonReply("found", {
        language: resolvedLang,
        body_hash: typeof doc["claire:bodyHash"] === "string" ? doc["claire:bodyHash"] : typeof doc.bodyHash === "string" ? doc.bodyHash : typeof doc.body_hash === "string" ? doc.body_hash : null,
        source_updated: typeof doc.sourceUpdated === "string" ? doc.sourceUpdated : typeof doc.source_updated === "string" ? doc.source_updated : null,
        translator_iri: extractTranslator(doc.translator) ?? (typeof doc.translator_iri === "string" ? doc.translator_iri : extractTranslator(doc.attributedTo)),
        name: typeof doc.name === "string" ? doc.name : mapValue(doc.nameMap),
        summary: typeof doc.summary === "string" ? doc.summary : mapValue(doc.summaryMap),
        content_html: contentHtml,
      });
    } catch (error) {
      logError(`remote body translation fetch failed: ${(error as Error).name}: ${(error as Error).message}`);
      return jsonReply("unavailable", null);
    }
  }

  // Immediate poll trigger from Claire after it commits an outbound task.
  async #handleInternalWake(request: Request): Promise<Response> {
    if (request.method !== "POST") return text(405, "Method Not Allowed", { allow: "POST" });
    if (this.#serviceKey === null || !(await verifyInternalRequest(request, this.#serviceKey, this.#now(), this.#internalNonces))) {
      return text(401, "Unauthorized");
    }
    this.#onWake?.();
    return new Response(JSON.stringify({ woke: true }), { status: 202, headers: { "content-type": "application/json; charset=utf-8", "cache-control": "no-store" } });
  }

  async #respond(request: Request): Promise<Response> {
    const path = new URL(request.url).pathname;
    if (path === SELF_CHECK_PATH) return await this.#handleSelfCheck(request);
    if (path === "/internal/webfinger") return await this.#handleInternalWebFinger(request);
    if (path === "/internal/lookup") return await this.#handleInternalLookup(request);
    if (path === "/internal/discover-hosts") return await this.#handleInternalDiscoverHosts(request);
    if (path === "/internal/remote-body-translation") return await this.#handleInternalRemoteBodyTranslation(request);
    if (path === "/internal/wake") return await this.#handleInternalWake(request);
    const isDebugRequest = this.#debug && (path === DEBUG_PATH_PREFIX || path.startsWith(`${DEBUG_PATH_PREFIX}/`));
    if (!isDebugRequest && !FEDERATION_PATHS.test(path)) return notFound();
    const inbox = !isDebugRequest && INBOX_PATHS.test(path);
    if (!isDebugRequest && (inbox ? request.method !== "POST" : request.method !== "GET" && request.method !== "HEAD")) {
      return text(405, "Method Not Allowed", { allow: inbox ? "POST" : "GET, HEAD" });
    }
    let config: ServerConfig;
    try {
      config = await this.config();
    } catch (error) {
      logError(`internal federation API is not available: ${(error as Error).name}: ${(error as Error).message}`);
      return new Response("Service Unavailable", { status: 503, headers: { "content-type": "text/plain; charset=utf-8", "retry-after": "5" } });
    }

    const headers = new Headers(request.headers);
    for (const name of REMOVED_REQUEST_HEADERS) headers.delete(name);
    let body: Uint8Array<ArrayBuffer> | null = null;
    let blocked = false;
    if (inbox) {
      body = await readLimited(request, config.limits.inbox_body_bytes);
      if (body === null) return text(413, "Content Too Large");
      const host = actorHost(body);
      try {
        blocked = host !== null && await this.isBlocked(host);
      } catch (error) {
        logError(`internal federation API is not available: ${(error as Error).name}: ${(error as Error).message}`);
        return text(503, "Service Unavailable", { "retry-after": "5" });
      }
    }
    let fetchUrl = withCanonicalScheme(request.url, config.canonical_origin);
    const gatewayInbox = inbox ? parseGatewayPath(path) : null;
    if (gatewayInbox !== null && !gatewayInbox.path.startsWith("/ap/actors/") && gatewayInbox.path.endsWith("/inbox")) {
      const actorPath = gatewayInbox.path.slice(0, -"/inbox".length) || "/";
      try {
        const resolved = await this.#api.portable(gatewayInbox.did, actorPath);
        if (resolved?.state === "found" && resolved.kind === "actor") {
          const rewritten = new URL(fetchUrl);
          rewritten.pathname = `/.well-known/apgateway/${encodeURIComponent(gatewayInbox.did)}/ap/actors/${resolved.public_id}/inbox`;
          fetchUrl = rewritten.href;
        }
      } catch (error) {
        logError(`internal federation API is not available: ${(error as Error).name}: ${(error as Error).message}`);
        return text(503, "Service Unavailable", { "retry-after": "5" });
      }
    }
    const clean = new Request(fetchUrl, { method: request.method, headers, body: inbox ? body : request.body, redirect: "manual" });
    if (isDebugRequest) {
      try {
        return await (await this.#federationFor(config)).fetch(clean, { contextData: undefined, onNotFound: notFound });
      } catch (error) {
        logError(`debug request failed: ${(error as Error).name}: ${(error as Error).message}`);
        return text(503, "Service Unavailable", { "retry-after": "5" });
      }
    }
    const collection = KNOWLEDGE_COLLECTION_PATHS.get(path);
    if (collection !== undefined) return await this.#knowledgeCollection(clean, config, collection);
    const gateway = inbox ? null : parseGatewayPath(path);
    const subPath = gateway !== null ? gateway.path : path;
    const objectCollection = inbox ? null : OBJECT_COLLECTION_PATH.exec(subPath);
    if (objectCollection !== null) return await this.#objectCollection(clean, config, objectCollection[1], objectCollection[2] as LaneBObjectCollectionName, gateway?.did ?? null);
    const renditionBodyTranslation = inbox ? null : RENDITION_BODY_TRANSLATION_PATH.exec(subPath);
    if (renditionBodyTranslation !== null) return await this.#renditionBodyTranslation(clean, config, renditionBodyTranslation[1], renditionBodyTranslation[2]);
    const renditionBody = inbox ? null : RENDITION_BODY_PATH.exec(subPath);
    if (renditionBody !== null) return await this.#renditionBody(clean, config, renditionBody[1]);
    const sourceIndex = inbox ? null : SOURCE_INDEX_PATH.exec(path);
    if (sourceIndex !== null) return await this.#signedDocument(clean, config, (signer) => this.#api.sourceIndex(sourceIndex[1], signer));
    const kbActor = inbox ? null : KB_ACTOR_PATH.exec(path);
    if (kbActor !== null) return await this.#knowledgeBaseActor(clean, config, kbActor);
    let inboundEntry: { key: string; token: symbol } | null = null;
    let parsedInboxDoc: Record<string, unknown> | null = null;
    let inboxActivityId: string | null = null;
    if (inbox && body !== null) {
      try {
        const val = JSON.parse(new TextDecoder().decode(body));
        if (typeof val === "object" && val !== null && !Array.isArray(val)) {
          parsedInboxDoc = val as Record<string, unknown>;
          if (typeof parsedInboxDoc.id === "string") inboxActivityId = parsedInboxDoc.id;
        }
      } catch {
        parsedInboxDoc = null;
      }
      const activity = knowledgeDocumentOf(body);
      if (activity !== null) return await this.#knowledgeInbox(clean, config, path, activity, blocked, body);
      const kbInbox = KB_ACTOR_INBOX_RE.exec(path);
      if (kbInbox !== null) return await this.#kbActorInbox(clean, config, path, kbInbox[1], blocked, body);
      if (this.#looksLikeKbSignedInboxRequest(headers)) {
        return await this.#kbRelayedInbox(clean, config, path, blocked, body);
      }
      let portableReply: PortableObjectReplyTarget | null = null;
      try {
        portableReply = await this.#portableObjectReplyTarget(clean, config, body);
      } catch (error) {
        logError(`internal federation API is not available: ${(error as Error).name}: ${(error as Error).message}`);
        return text(503, "Service Unavailable", { "retry-after": "5" });
      }
      if (portableReply !== null) return await this.#portableObjectReplyInbox(clean, config, path, portableReply, blocked, body);
      if (hasUnsignedRfc9421Digest(request.method, headers)) {
        this.#traffic.inboundRejected();
        const fields = activityFields(body);
        this.diagnostics.inboundRejected({ host: keyIdHost(headers) ?? actorHost(body), inbox: inboxKindOf(path), type: fields.type, reason: "digest_not_signed", signature: "rfc9421" }, fields.id);
        return text(401, "Failed to verify the request signature.");
      }
      this.#inboxBodies.set(clean, body);
      const embedded = blocked ? null : extractEmbeddedBlurhashObject(body);
      if (embedded !== null) {
        if (this.#inboundObjects.size >= MAX_INBOUND_RAW_CACHE) {
          const oldest = this.#inboundObjects.keys().next().value;
          if (oldest !== undefined) this.#inboundObjects.delete(oldest);
        }
        const token = Symbol();
        this.#inboundObjects.set(embedded.key, { rawObject: embedded.rawObject, token });
        inboundEntry = { key: embedded.key, token };
      }
    }
    const clearInbound = () => {
      if (inboundEntry !== null && this.#inboundObjects.get(inboundEntry.key)?.token === inboundEntry.token) {
        this.#inboundObjects.delete(inboundEntry.key);
      }
    };
    let response: Response;
    try {
      response = await (await this.#federationFor(config)).fetch(clean, {
        contextData: undefined,
        onNotFound: notFound,
        onUnauthorized: (req) => {
          const state = this.#authState.get(req);
          if (state?.deny === "forbidden") {
            return new Response("Not Found", {
              status: 404,
              headers: { "content-type": "text/plain; charset=utf-8", "cache-control": "private, no-store", vary: "Accept, Signature" },
            });
          }
          return text(401, "Unauthorized", { "cache-control": "private, no-store", vary: "Accept, Signature" });
        },
        // A request for an object ID that does not accept ActivityPub (a browser) goes to the permalink of the object, with 303: the object ID did not move, the server only selects a representation (PERMALINK_UNIFICATION_DESIGN.md U11).
        onNotAcceptable: async () => {
          const gateway = parseGatewayPath(path);
          const innerPath = gateway !== null ? gateway.path : path;
          const objectPath = OBJECT_PATH.exec(innerPath);
          let publicId: string | null = objectPath === null ? null : objectPath[1];
          if (publicId === null && gateway !== null) {
            const resolved = await this.#api.portable(gateway.did, gateway.path);
            if (resolved?.state === "found" && resolved.kind !== "actor") publicId = resolved.public_id;
          }
          const permalink = publicId === null ? null : await this.#permalinkOf(publicId);
          if (permalink !== null) return new Response(null, { status: 303, headers: { location: permalink, vary: "Accept", "cache-control": "no-store" } });
          return text(406, "Not Acceptable", { vary: "Accept" });
        },
      });
      const gateway = !inbox ? parseGatewayPath(path) : null;
      if (gateway !== null && response.status === 404 && !this.#authState.has(clean)) {
        response = await this.#customPortableGateway(clean, config, gateway, response);
      }
      if (gateway !== null && response.status === 200 && clean.method === "GET") {
        response = await this.#signGatewayCollection(gateway, response);
      }
      const authState = this.#authState.get(clean);
      if (authState?.isPrivate) {
        const privateHeaders = new Headers(response.headers);
        privateHeaders.set("cache-control", response.ok ? "private, no-store, max-age=0" : "private, no-store");
        privateHeaders.set("vary", "Accept, Signature");
        response = new Response(response.body, { status: response.status, statusText: response.statusText, headers: privateHeaders });
      }
    } catch (error) {
      clearInbound();
      // For example: Claire stopped after the config was read. The sender tries again.
      logError(`request failed: ${(error as Error).name}: ${(error as Error).message}`);
      return text(503, "Service Unavailable", { "retry-after": "5" });
    }
    if (!response.ok || blocked) clearInbound();
    // The 403 comes after the signature check of Fedify: a request without a valid signature gets 401 and learns nothing about the blocks (design Section 5.3).
    if (blocked && response.ok) {
      if (inboxActivityId !== null) this.#scribeDeniedByEventId.delete(inboxActivityId);
      await response.body?.cancel();
      return text(403, "Forbidden");
    }
    if (response.ok && inbox) {
      if (inboxActivityId !== null) {
        const deniedReason = this.#scribeDeniedByEventId.get(inboxActivityId);
        this.#scribeDeniedByEventId.delete(inboxActivityId);
        if (deniedReason !== undefined) {
          await response.body?.cancel();
          return new Response(JSON.stringify({ error: deniedReason }), { status: 403, headers: { "content-type": "application/json; charset=utf-8", "cache-control": "no-store" } });
        }
      }
      if (this.#queue !== undefined && parsedInboxDoc !== null && !blocked) {
        const queuedDenied = await this.#checkQueuedScribeInbound(config, path, parsedInboxDoc);
        if (queuedDenied !== null) {
          await response.body?.cancel();
          return new Response(JSON.stringify({ error: queuedDenied }), { status: 403, headers: { "content-type": "application/json; charset=utf-8", "cache-control": "no-store" } });
        }
      }
    }
    return response;
  }

  async #checkQueuedScribeInbound(config: ServerConfig, path: string, doc: Record<string, unknown>): Promise<string | null> {
    const rawActor = doc.actor;
    const signerActorIri = typeof rawActor === "string"
      ? rawActor
      : typeof rawActor === "object" && rawActor !== null && typeof (rawActor as Record<string, unknown>).id === "string"
      ? (rawActor as Record<string, unknown>).id as string
      : null;
    if (signerActorIri === null || !URL.canParse(signerActorIri)) return null;
    if (new URL(signerActorIri).origin === new URL(config.canonical_origin).origin) return null;
    const activityType = typeof doc.type === "string" ? doc.type : "Create";
    const checks: { target_kind: "scriptorium" | "agent" | "kb" | "object"; target_id: string }[] = [];
    const actorInboxMatch = /^\/ap\/actors\/([^/]+)\/inbox$/.exec(path);
    if (actorInboxMatch !== null) {
      const id = decodeURIComponent(actorInboxMatch[1]);
      if (id === SCRIPTORIUM_ACTOR_ID) checks.push({ target_kind: "scriptorium", target_id: SCRIPTORIUM_ACTOR_ID });
      else if (PUBLIC_ID.test(id)) checks.push({ target_kind: "agent", target_id: id });
    }
    const rawObj = doc.object;
    const objIri = typeof rawObj === "string"
      ? rawObj
      : typeof rawObj === "object" && rawObj !== null && typeof (rawObj as Record<string, unknown>).id === "string"
      ? (rawObj as Record<string, unknown>).id as string
      : null;
    const inReplyTo = typeof doc.inReplyTo === "string"
      ? doc.inReplyTo
      : typeof rawObj === "object" && rawObj !== null && typeof (rawObj as Record<string, unknown>).inReplyTo === "string"
      ? (rawObj as Record<string, unknown>).inReplyTo as string
      : null;
    const origin = config.canonical_origin.replace(/\/$/, "");
    for (const iri of [objIri, inReplyTo]) {
      if (iri === null || !iri.startsWith(`${origin}/`)) continue;
      const objMatch = /^\/ap\/objects\/([1-9][0-9]{0,18})$/.exec(iri.slice(origin.length));
      if (objMatch !== null) checks.push({ target_kind: "object", target_id: objMatch[1] });
      const kbMatch = KB_ACTOR_PATH.exec(iri.slice(origin.length));
      if (kbMatch !== null) checks.push({ target_kind: "kb", target_id: kbMatch[1] });
    }
    for (const target of checks) {
      const res = await this.#api.scribeInboundCheck({ ...target, signer_actor_iri: signerActorIri, activity_type: activityType });
      if (res !== null && !res.allowed) return res.reason ?? "scribe_external_disabled";
    }
    return null;
  }

  async #customPortableGateway(request: Request, config: ServerConfig, gateway: { did: string; path: string }, notFoundResponse: Response): Promise<Response> {
    const actorSuffixes = ["/outbox", "/followers", "/following", "/featured", "/tags"] as const;
    const objectSuffixes = ["/replies", "/likes", "/shares"] as const;
    for (const suffix of actorSuffixes) {
      if (!gateway.path.startsWith("/ap/actors/") && gateway.path.endsWith(suffix)) {
        const basePath = gateway.path.slice(0, -suffix.length) || "/";
        const resolved = await this.#api.portable(gateway.did, basePath);
        if (resolved === null || resolved.state !== "found" || resolved.kind !== "actor") return notFoundResponse;
        const mapped = new URL(request.url);
        mapped.pathname = `/.well-known/apgateway/${encodeURIComponent(gateway.did)}/ap/actors/${resolved.public_id}${suffix}`;
        return await (await this.#federationFor(config)).fetch(new Request(mapped.href, request), { contextData: undefined, onNotFound: notFound, onNotAcceptable: () => text(406, "Not Acceptable", { vary: "Accept" }) });
      }
    }
    for (const suffix of objectSuffixes) {
      if (!gateway.path.startsWith("/ap/objects/") && gateway.path.endsWith(suffix)) {
        const basePath = gateway.path.slice(0, -suffix.length) || "/";
        const resolved = await this.#api.portable(gateway.did, basePath);
        if (resolved === null || resolved.state !== "found" || resolved.kind === "actor") return notFoundResponse;
        const mapped = new URL(request.url);
        mapped.pathname = `/.well-known/apgateway/${encodeURIComponent(gateway.did)}/ap/objects/${resolved.public_id}${suffix}`;
        return await (await this.#federationFor(config)).fetch(new Request(mapped.href, request), { contextData: undefined, onNotFound: notFound, onNotAcceptable: () => text(406, "Not Acceptable", { vary: "Accept" }) });
      }
    }
    const resolved = await this.#api.portable(gateway.did, gateway.path);
    if (resolved === null) return notFoundResponse;
    const accept = request.headers.get("accept")?.toLowerCase() ?? "*/*";
    const acceptsAp = accept.includes("application/activity+json") || accept.includes("application/ld+json") || accept.includes("application/json") || accept.includes("*/*");
    if (!acceptsAp) {
      const permalink = resolved.state === "found" && resolved.kind !== "actor" ? await this.#permalinkOf(resolved.public_id) : null;
      if (permalink !== null) return new Response(null, { status: 303, headers: { location: permalink, vary: "Accept", "cache-control": "no-store" } });
      return text(406, "Not Acceptable", { vary: "Accept" });
    }
    const fed = await this.#federationFor(config);
    const ctx = fed.createContext(new URL(config.canonical_origin), undefined);
    let docObject: ASObject | null = null;
    let isPrivate = false;
    if (resolved.state === "gone") {
      docObject = new Tombstone({ id: new URL(request.url), deleted: instant(resolved.gone_at) });
    } else if (resolved.kind === "actor") {
      const actor = await this.#api.actor(resolved.public_id);
      if (actor === null) return notFoundResponse;
      docObject = await buildPerson(ctx, actor, await this.#didKey(resolved.actor_public_id));
    } else if (resolved.kind === "note") {
      const [note, actor, didKey] = await Promise.all([this.#api.note(resolved.public_id), this.#api.actor(resolved.actor_public_id), this.#didKey(resolved.actor_public_id)]);
      if (note === null || note.state !== "found") return notFoundResponse;
      const rawBuilt = buildNote(ctx, note.record, knownMentions(note.record), actor);
      if (!isPubliclyFetchableVisibility(note.record.visibility)) {
        isPrivate = true;
        const reqCtx = fed.createContext(request, undefined);
        const state: RequestAuthState = {
          isPublic: false,
          isPrivate: true,
          objectId: resolved.public_id,
          builtObject: rawBuilt,
          attributionId: rawBuilt.attributionId,
        };
        const allowed = await authorizeRequestObject(reqCtx, this.#api, state);
        if (!allowed) {
          if (state.deny === "unsigned") return text(401, "Unauthorized", { "cache-control": "private, no-store", vary: "Accept, Signature" });
          return new Response("Not Found", { status: 404, headers: { "content-type": "text/plain; charset=utf-8", "cache-control": "private, no-store", vary: "Accept, Signature" } });
        }
      }
      const built = await withNoteAttachmentMetadata(rawBuilt, note.record.attachments, { contextLoader: ctx.contextLoader });
      docObject = built instanceof Note ? await signWithExtensionJsonLd(built, Note, didKey, ctx.contextLoader) : await signIfPortable(built, didKey, ctx.contextLoader);
    } else {
      const [obj, actor, didKey] = await Promise.all([this.#api.object(resolved.public_id), this.#api.actor(resolved.actor_public_id), this.#didKey(resolved.actor_public_id)]);
      if (obj === null || obj.state !== "found") return notFoundResponse;
      const id = articleUri(ctx, obj.record, actor);
      const renditionUrl = (publicId: string) => compatibleObjectId(obj.record.portable_did, null, publicId, actor?.gateways ?? [], () => ctx.getObjectUri(ASObject, { id: publicId }));
      const built = await withRenditionFields(buildArticle(ctx, obj.record, actor), renditionFields(id, obj.record, renditionUrl), { contextLoader: ctx.contextLoader });
      docObject = await signWithExtensionJsonLd(built, Article, didKey, ctx.contextLoader);
    }
    const jsonLd = await docObject.toJsonLd({ format: "compact", contextLoader: ctx.contextLoader });
    const responseHeaders: Record<string, string> = isPrivate
      ? { "content-type": "application/activity+json; charset=utf-8", "cache-control": "private, no-store, max-age=0", vary: "Accept, Signature" }
      : { "content-type": "application/activity+json; charset=utf-8", vary: "Accept" };
    return new Response(request.method === "HEAD" ? null : JSON.stringify(jsonLd), {
      status: resolved.state === "gone" ? 410 : 200,
      headers: responseHeaders,
    });
  }

  async #signGatewayCollection(gateway: { did: string; path: string }, response: Response): Promise<Response> {
    const contentType = response.headers.get("content-type")?.toLowerCase() ?? "";
    if (!contentType.includes("json")) return response;
    const parsed = await response.clone().json().catch(() => null);
    if (parsed === null || typeof parsed !== "object" || Array.isArray(parsed)) return response;
    const doc = parsed as Record<string, unknown>;
    if ("proof" in doc && doc.proof !== undefined) return response;
    const rawTypes = Array.isArray(doc.type) ? doc.type : [doc.type];
    const collectionTypes = new Set(["OrderedCollection", "OrderedCollectionPage", "Collection", "CollectionPage"]);
    if (!rawTypes.some((entry) => typeof entry === "string" && collectionTypes.has(entry))) return response;
    const actorPublicId = await this.#actorPublicIdForGatewayCollection(gateway, doc);
    if (actorPublicId === null) return response;
    const didKey = await this.#didKey(actorPublicId);
    if (didKey === null || didKey.did !== gateway.did) return response;
    const signed = await signJsonLdMap(doc, didKey);
    const headers = new Headers(response.headers);
    headers.delete("content-length");
    return new Response(JSON.stringify(signed), { status: response.status, headers });
  }

  async #actorPublicIdForGatewayCollection(gateway: { did: string; path: string }, doc: Record<string, unknown>): Promise<string | null> {
    for (const entry of Array.isArray(doc.attributedTo) ? doc.attributedTo : [doc.attributedTo]) {
      const ref = typeof entry === "string" ? entry : entry !== null && typeof entry === "object" && typeof (entry as Record<string, unknown>).id === "string" ? (entry as Record<string, unknown>).id as string : null;
      if (ref === null) continue;
      try {
        const inner = parseGatewayPath(new URL(ref).pathname)?.path ?? new URL(ref).pathname;
        const match = /^\/ap\/actors\/([^/?#]+)$/.exec(inner);
        if (match !== null) return decodeURIComponent(match[1]);
      } catch {
        // Ignore invalid attributedTo URL.
      }
    }
    for (const candidate of [gateway.path, typeof doc.id === "string" ? (() => { try { const p = new URL(doc.id).pathname; return parseGatewayPath(p)?.path ?? p; } catch { return null; } })() : null]) {
      if (candidate === null) continue;
      const actorMatch = /^\/ap\/actors\/([^/?#]+)(?:\/|$)/.exec(candidate);
      if (actorMatch !== null) return decodeURIComponent(actorMatch[1]);
    }
    for (const suffix of ["/replies", "/likes", "/shares", "/renditions", "/plus-ones"]) {
      if (gateway.path.endsWith(suffix)) {
        const basePath = gateway.path.slice(0, -suffix.length) || "/";
        const resolved = await this.#api.portable(gateway.did, basePath);
        if (resolved?.state === "found") return resolved.actor_public_id;
      }
    }
    return null;
  }

  async #recordInboxReportRejection(ctx: { request: Request }, report: InboxRequestReport): Promise<void> {
    if (report.outcome.type !== "response" || report.outcome.status !== 401) return;
    const headers = ctx.request.headers;
    if (headers.has("signature") || headers.has("signature-input")) this.#traffic.inboundRejected();
    try {
      const rawBody = this.#inboxBodies.get(ctx.request) ?? null;
      const payloadValue = report.payload.status === "parsed" && report.payload.value !== null && typeof report.payload.value === "object" && !Array.isArray(report.payload.value) ? report.payload.value as Record<string, unknown> : null;
      const fields = rawBody !== null ? activityFields(rawBody) : { type: typeof payloadValue?.type === "string" ? payloadValue.type.slice(0, 64) : null, id: typeof payloadValue?.id === "string" ? payloadValue.id.slice(0, 512) : null };
      const reason = await this.#rejectionReason(report, headers, rawBody);
      const actor = payloadValue?.actor;
      const payloadActorHost = typeof actor === "string" ? (() => { try { return new URL(actor).hostname; } catch { return null; } })() : null;
      this.diagnostics.inboundRejected({ host: keyIdHost(headers) ?? (rawBody !== null ? actorHost(rawBody) : payloadActorHost), inbox: report.inbox.kind === "shared" ? "shared" : "personal", type: fields.type, reason, signature: signatureForm(headers) }, fields.id);
    } catch (error) {
      logWarn(`inbound rejection record failed: ${(error as Error).name}`);
    }
  }

  async #rejectionReason(report: InboxRequestReport, headers: Headers, rawBody: Uint8Array | null): Promise<string> {
    if (report.authentication.status === "rejected") {
      const authReason = report.authentication.reason.type;
      if (authReason === "actorKeyMismatch") return "signer_actor_mismatch";
      if (authReason === "proofPolicy") return "proof_invalid";
      if (authReason === "invalidNonce") return "invalid_nonce";
    }
    const httpAttempt = report.attempts.find((attempt) => attempt.mechanism === "http" && attempt.status === "rejected");
    if (httpAttempt !== undefined && httpAttempt.status === "rejected") {
      const checkFailure = httpAttempt.checks.find((check) => check.status === "rejected");
      const failure = (checkFailure?.status === "rejected" ? checkFailure.reason : httpAttempt.reason) as FedifyFailure | { type: string };
      if (failure.type === "noSignature" || failure.type === "invalidSignature" || failure.type === "keyFetchError") {
        const typed = failure as FedifyFailure;
        return fedifyReason(typed, typed.type === "invalidSignature" ? await signatureHint(headers, rawBody, this.#now()) : null);
      }
    }
    return "unauthorized";
  }

  // Records a verified inbound activity that the sidecar dropped or blocked, or that Claire did not accept (contract 1.26). An object address is kept only when it is on this server.
  #recordDecision(entry: Omit<InboundDecisionRecord, "at" | "object_id">, objectIri: string | null): void {
    const origin = this.#config?.value.canonical_origin ?? null;
    this.diagnostics.inboundDecision({ ...entry, object_id: origin !== null && objectIri !== null && objectIri.length <= 512 && objectIri.startsWith(`${origin}/`) ? objectIri : null });
  }

  async #getSelfCheckKey(): Promise<CryptoKeyPair> {
    if (this.#selfCheckKey === null) {
      this.#selfCheckKey = generateCryptoKeyPair("RSASSA-PKCS1-v1_5");
    }
    return await this.#selfCheckKey;
  }

  #pruneProbes(now: number): void {
    for (const [nonce, entry] of this.#probes) {
      if (entry.expiresAt <= now) this.#probes.delete(nonce);
    }
  }

  // Records what this process got for a self-check request, before the routing. Thus the record exists also for a path that is not a federation path.
  #recordProbe(request: Request): void {
    const nonce = request.headers.get(SELF_CHECK_HEADER);
    if (nonce === null) return;
    const entry = this.#probes.get(nonce);
    const now = this.#now();
    if (entry === undefined || entry.received !== null || now < entry.createdAt || now - entry.createdAt > SELF_CHECK_TTL_SECONDS) return;
    const url = new URL(request.url);
    entry.received = { target: `${url.pathname}${url.search}`, host: (request.headers.get("host") ?? url.host).toLowerCase() };
  }

  // Self-check path POST /ap/self-check (KNOWLEDGE_FEDERATION_DESIGN.md Section 14.1.4 item 2, GF9).
  async #handleSelfCheck(request: Request): Promise<Response> {
    const now = this.#now();
    this.#pruneProbes(now);
    if (request.method !== "POST") return notFound();
    const body = await readLimited(request, 4096);
    if (body === null) return notFound();
    let nonce: unknown = null;
    try {
      const parsed = JSON.parse(new TextDecoder().decode(body)) as { nonce?: unknown } | null;
      nonce = parsed !== null && typeof parsed === "object" && !Array.isArray(parsed) ? parsed.nonce : null;
    } catch {
      return notFound();
    }
    if (typeof nonce !== "string" || !nonce) return notFound();
    const entry = this.#probes.get(nonce);
    if (entry === undefined || !entry.signed || entry.signedSeen || now < entry.createdAt || now - entry.createdAt > SELF_CHECK_TTL_SECONDS) return notFound();
    entry.signedSeen = true;

    const url = new URL(request.url);
    const requestHost = (request.headers.get("host") ?? url.host).toLowerCase();
    // An intermediary can remove the self-check header. The body has the nonce too.
    entry.received ??= { target: `${url.pathname}${url.search}`, host: requestHost };
    // The sender of the self-check compares the Host and reports host_changed.
    if (requestHost !== entry.host) return notFound();

    const signatureInput = request.headers.get("signature-input");
    if (signatureInput !== null && signatureInput.split("=(").length !== signatureInput.split('"content-digest"').length) {
      entry.signedResult = "signature_invalid";
      return notFound();
    }

    const headers = new Headers(request.headers);
    for (const name of REMOVED_REQUEST_HEADERS) headers.delete(name);
    const clean = new Request(withCanonicalScheme(request.url, entry.origin), { method: "POST", headers, body });

    try {
      const pair = await this.#getSelfCheckKey();
      const actorUri = new URL(`${entry.origin}${SELF_CHECK_PATH}`);
      const keyId = new URL(`${entry.origin}${SELF_CHECK_PATH}#main-key`);
      const contextLoader = (url: string) => {
        if (url in preloadedContexts) {
          return Promise.resolve({ contextUrl: null, documentUrl: url, document: (preloadedContexts as Record<string, unknown>)[url] });
        }
        return Promise.reject(new Error(`unexpected context fetch: ${url}`));
      };
      const actorDocument = await new Application({ id: actorUri, preferredUsername: "self-check", publicKey: new CryptographicKey({ id: keyId, owner: actorUri, publicKey: pair.publicKey }) }).toJsonLd({ contextLoader });
      const keyDocument = await new CryptographicKey({ id: keyId, owner: actorUri, publicKey: pair.publicKey }).toJsonLd({ contextLoader });
      const documentLoader = (url: string) => {
        if (url === keyId.href) return Promise.resolve({ contextUrl: null, documentUrl: url, document: keyDocument });
        if (url === actorUri.href) return Promise.resolve({ contextUrl: null, documentUrl: url, document: actorDocument });
        return Promise.reject(new Error(`unexpected document fetch: ${url}`));
      };
      const key = await verifyRequest(clean, { documentLoader, contextLoader, currentTime: instant(now) });
      if (key !== null && key.id?.href === keyId.href && key.ownerId?.href === actorUri.href) {
        entry.signedResult = "ok";
        return new Response(null, { status: 202 });
      }
    } catch {
      // Verification failed; the result stays signature_invalid.
    }
    entry.signedResult = "signature_invalid";
    return notFound();
  }

  // Sends one self-check request to the public origin and tells what went wrong, or null (FEDERATION_GO_LIVE_DESIGN.md Sections 5.1 to 5.4).
  // The request has the headers of a request of another server (Section 6): the agent of the deliveries of this process and the header of the nonce.
  // The permalink (url) of a published document or a note of this server, or null: the object does not exist, it is gone, or it has no permalink.
  async #permalinkOf(publicId: string): Promise<string | null> {
    try {
      const result = await this.#api.object(publicId);
      if (result !== null) return result.state === "found" ? result.record.url : null;
      const note = await this.#api.note(publicId);
      return note !== null && note.state === "found" && isPubliclyFetchableVisibility(note.record.visibility) ? note.record.url : null;
    } catch (error) {
      logError(`permalink of object ${publicId} is not available: ${(error as Error).name}: ${(error as Error).message}`);
      return null;
    }
  }

  async #sendProbe(config: ServerConfig, fetcher: typeof fetch, signal: () => AbortSignal, path: string, signed: boolean, make: (url: string, nonce: string, headers: Record<string, string>) => Request | Promise<Request>): Promise<ProbeAnswer | null> {
    let host: string;
    try {
      host = new URL(config.canonical_origin).host.toLowerCase();
    } catch (error) {
      return probeAnswer(path, "not_routed", noAnswer(error));
    }
    const nonce = crypto.randomUUID();
    const started = this.#now();
    this.#probes.set(nonce, { origin: config.canonical_origin, host, createdAt: started, expiresAt: started + SELF_CHECK_TTL_SECONDS, received: null, signed, signedSeen: false, signedResult: null });
    let response: Response;
    try {
      const request = await make(`${config.canonical_origin}${path}`, nonce, { "user-agent": getUserAgent(), [SELF_CHECK_HEADER]: nonce });
      response = await fetcher(request, { redirect: "manual", signal: signal() });
      await response.body?.cancel();
    } catch (error) {
      return probeAnswer(path, "not_routed", noAnswer(error));
    }
    const answer = classifyAnswer(response, this.marker);
    if (answer.party !== "sidecar") return probeAnswer(path, "not_routed", answer);
    const entry = this.#probes.get(nonce);
    const received = entry?.received ?? null;
    if (received === null) return probeAnswer(path, "answer_not_live", answer);
    if (!sameTarget(path, received.target)) return probeAnswer(path, "path_changed", answer, received.target);
    if (received.host !== host) return probeAnswer(path, "host_changed", answer, received.host);
    if (signed && !(response.status === 202 && entry?.signedResult === "ok")) return probeAnswer(path, "signature_invalid", answer);
    return null;
  }

  // Public self-check (design Section 12, GF6): a request through the public origin must get to this sidecar process, with its path and its Host.
  // The status of the answer is not important: the server actor has the USERNAME of the request only when Claire gives the actor.
  async publicSelfCheck(config: ServerConfig, fetcher: typeof fetch = fetch): Promise<PublicSelfCheck> {
    this.#pruneProbes(this.#now());
    const path = `/.well-known/webfinger?resource=${encodeURIComponent(`acct:${SERVER_ACTOR_USERNAME}@${config.handle_host}`)}`;
    const answer = await this.#sendProbe(config, fetcher, () => AbortSignal.timeout(SELF_CHECK_REQUEST_TIMEOUT_MS), path, false, (url, _nonce, headers) => new Request(url, { headers: { ...headers, accept: "application/jrd+json" } }));
    return { ok: answer === null, checked_at: this.#now(), answer };
  }

  async knowledgeSelfCheck(config: ServerConfig, fetcher: typeof fetch = fetch): Promise<KnowledgeSelfCheck> {
    const started = this.#now();
    this.#pruneProbes(started);
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(new DOMException("self-check deadline", "TimeoutError")), SELF_CHECK_DEADLINE_MS);
    const requestSignal = (): AbortSignal => AbortSignal.any([controller.signal, AbortSignal.timeout(SELF_CHECK_REQUEST_TIMEOUT_MS)]);

    const checkPath = (path: string): Promise<ProbeAnswer | null> =>
      this.#sendProbe(config, fetcher, requestSignal, path, false, (url, _nonce, headers) => new Request(url, { headers: { ...headers, accept: path.startsWith("/ap/") ? ACTIVITY_ACCEPT : "application/json" } }));

    // The signed POST has the media type and the form of a delivery. Only the key is the self-check key.
    const checkSigned = (spec: (typeof SIGNATURE_FORMS)[keyof typeof SIGNATURE_FORMS]): Promise<ProbeAnswer | null> =>
      this.#sendProbe(config, fetcher, requestSignal, SELF_CHECK_PATH, true, async (url, nonce, headers) => {
        const pair = await this.#getSelfCheckKey();
        const body = JSON.stringify({ "@context": AS2_CONTEXT, id: `${url}#${nonce}`, type: "Create", actor: url, nonce });
        return await signRequest(new Request(url, { method: "POST", headers: { ...headers, "content-type": "application/activity+json" }, body }), pair.privateKey, new URL(`${url}#main-key`), { currentTime: instant(started), spec });
      });

    try {
      const [pathResults, draftCavage, rfc9421] = await Promise.all([
        Promise.all(KNOWLEDGE_SELF_CHECK_PATHS.map((path) => checkPath(path))),
        checkSigned(SIGNATURE_FORMS.draft_cavage),
        checkSigned(SIGNATURE_FORMS.rfc9421),
      ]);
      const failures = pathResults.filter((answer): answer is ProbeAnswer => answer !== null);
      return {
        checked_at: this.#now(),
        failed_paths: failures.map((answer) => answer.path),
        answers: failures.slice(0, 8),
        signed: {
          draft_cavage: { result: draftCavage === null ? "ok" : "failed", answer: draftCavage },
          rfc9421: { result: rfc9421 === null ? "ok" : "failed", answer: rfc9421 },
        },
      };
    } finally {
      clearTimeout(timer);
    }
  }

  // The requests of other servers and the deliveries to them in the last 24 hours (GF19, GF20).
  traffic(): Traffic {
    return this.#traffic.snapshot();
  }

  loops(): HeartbeatLoops {
    return {
      knowledge_reads: { ...this.#loops.knowledge_reads },
      knowledge_exchange: { ...this.#loops.knowledge_exchange },
    };
  }

  async runKnowledgeReads(): Promise<void> {
    const state = this.#loops.knowledge_reads;
    if (state.running) return;
    state.running = true;
    try {
      while ((await this.processKnowledgeReads()) >= KNOWLEDGE_READ_BATCH) {
        state.progress_at = this.#now();
        state.error = null;
        state.error_at = null;
      }
      state.progress_at = this.#now();
      state.error = null;
      state.error_at = null;
    } catch (error) {
      state.error = loopErrorCode(error);
      state.error_at = this.#now();
      throw error;
    } finally {
      state.running = false;
    }
  }

  async runKnowledgeExchange(): Promise<void> {
    const state = this.#loops.knowledge_exchange;
    if (state.running) return;
    state.running = true;
    try {
      while ((await this.processKnowledgeRemoteReads()) >= KNOWLEDGE_READ_BATCH) {
        state.progress_at = this.#now();
        state.error = null;
        state.error_at = null;
      }
      state.progress_at = this.#now();
      while ((await this.processKnowledgeOutbox()) >= KNOWLEDGE_OUTBOX_BATCH) {
        state.progress_at = this.#now();
        state.error = null;
        state.error_at = null;
      }
      state.progress_at = this.#now();
      state.error = null;
      state.error_at = null;
    } catch (error) {
      state.error = loopErrorCode(error);
      state.error_at = this.#now();
      throw error;
    } finally {
      state.running = false;
    }
  }

  // Gives Claire one inbox that Fedify gave up. An inbox that Claire did not get is kept for the next report. Never throws.
  async #deliveryGone(gone: DeliveryGone): Promise<void> {
    try {
      const removed = await this.#api.deliveryGone(gone);
      logWarn(`delivery gave up for an inbox of ${new URL(gone.inbox).hostname} (${gone.reason}, status ${gone.status ?? "none"}): Claire removed ${removed} followers`);
    } catch (error) {
      if (this.#reportIsFinal(error)) {
        logError(`delivery-gone report refused (${(error as Error).message}): the entry is not sent again`);
        return;
      }
      logError(`delivery-gone report failed: ${(error as Error).name}: ${(error as Error).message}`);
      if (this.#goneBacklog.length >= GONE_BACKLOG_MAX) this.#goneBacklog.shift();
      this.#goneBacklog.push(gone);
    }
  }

  // True when a second report with the same body cannot succeed: Claire refused the body, or Claire recorded the report and its answer is not in the contract.
  #reportIsFinal(error: unknown): boolean {
    return error instanceof ContractError || (error instanceof InternalApiError && [400, 413, 422].includes(error.status));
  }

  // Sends the reports about other servers to Claire and handles the purged hosts (design Sections 6.2, 7.2, 7.4, and 9). main.ts calls this one time each 60 seconds and at the stop of the sidecar. One run at a time: a call while a run is active waits for it and then makes its own run.
  // A part that fails does not stop the other parts; the error of the first failed part goes to the caller after all parts. A report that Claire did not get keeps its sums for the next run.
  async runServerReports(): Promise<void> {
    while (this.#reportRun !== null) await this.#reportRun.catch(() => undefined);
    const run = this.#serverReports();
    this.#reportRun = run;
    try {
      await run;
    } finally {
      this.#reportRun = null;
    }
  }

  async #serverReports(): Promise<void> {
    const errors: unknown[] = [];
    // The purge is first: the sums of a purged host must not go to Claire after its purge.
    for (const part of [() => this.#purgeServers(), () => this.#reportDeliveryResults(), () => this.#reportContacts(), () => this.#reportPrivateBlocked(), () => this.#reportGone()]) {
      try {
        await part();
      } catch (error) {
        errors.push(error);
      }
    }
    const lost = this.diagnostics.reports.takeLost();
    if (lost.deliveries > 0 || lost.contacts > 0) logWarn(`server reports: ${lost.deliveries} delivery results and ${lost.contacts} refused contacts were not kept, the limit of hosts was full`);
    if (errors.length > 0) throw errors[0];
  }

  // The sums of the delivery attempts for each host since the last report (design Section 7.2). Claire answers with the hosts that the report made unavailable: they get no delivery from this moment.
  async #reportDeliveryResults(): Promise<void> {
    const results = this.diagnostics.reports.takeDeliveryResults();
    for (let start = 0; start < results.length; start += REPORT_ITEMS) {
      const batch = results.slice(start, start + REPORT_ITEMS);
      let recorded;
      try {
        recorded = await this.#api.deliveryResults(batch);
      } catch (error) {
        if (this.#reportIsFinal(error)) {
          logError(`delivery-results report refused (${(error as Error).message}): ${batch.length} sums are not sent again`);
          this.diagnostics.reports.restoreDeliveryResults(results.slice(start + REPORT_ITEMS));
        } else this.diagnostics.reports.restoreDeliveryResults(results.slice(start));
        throw error;
      }
      for (const host of recorded.unavailable) {
        logWarn(`deliveries to ${host} stop: Claire made the server unavailable after failed deliveries`);
        this.#rules?.unavailable.add(host.toLowerCase());
      }
    }
  }

  // The sums of the inbox requests that the sidecar refused, for each host and reason, since the last report (design Section 6.2).
  async #reportContacts(): Promise<void> {
    const contacts = this.diagnostics.reports.takeContacts();
    for (let start = 0; start < contacts.length; start += REPORT_ITEMS) {
      const batch = contacts.slice(start, start + REPORT_ITEMS);
      try {
        await this.#api.serverContacts(batch);
      } catch (error) {
        if (this.#reportIsFinal(error)) {
          logError(`server-contacts report refused (${(error as Error).message}): ${batch.length} sums are not sent again`);
          this.diagnostics.reports.restoreContacts(contacts.slice(start + REPORT_ITEMS));
        } else this.diagnostics.reports.restoreContacts(contacts.slice(start));
        throw error;
      }
    }
  }

  // Sends buffered blocked-subdomain events to Claire (contract 1.39, Section 7.4).
  async #reportPrivateBlocked(): Promise<void> {
    if (this.#privateBlockedFlushTimer !== null) {
      clearTimeout(this.#privateBlockedFlushTimer);
      this.#privateBlockedFlushTimer = null;
    }
    const events = this.#privateBlocked.take();
    for (let start = 0; start < events.length; start += PRIVATE_BLOCKED_REPORT_MAX) {
      const batch = events.slice(start, start + PRIVATE_BLOCKED_REPORT_MAX);
      try {
        await this.#api.privateBlocked(batch);
      } catch (error) {
        if (this.#reportIsFinal(error)) {
          logError(`private-blocked report refused (${(error as Error).message}): ${batch.length} events are not sent again`);
          this.#privateBlocked.restore(events.slice(start + PRIVATE_BLOCKED_REPORT_MAX));
        } else {
          this.#privateBlocked.restore(events.slice(start));
        }
        throw error;
      }
    }
  }

  // The inboxes that Fedify gave up and that Claire did not get at that time.
  async #reportGone(): Promise<void> {
    while (this.#goneBacklog.length > 0) {
      const gone = this.#goneBacklog[0];
      try {
        const removed = await this.#api.deliveryGone(gone);
        logWarn(`delivery gave up for an inbox of ${new URL(gone.inbox).hostname} (${gone.reason}, status ${gone.status ?? "none"}): Claire removed ${removed} followers`);
      } catch (error) {
        if (!this.#reportIsFinal(error)) throw error;
        logError(`delivery-gone report refused (${(error as Error).message}): the entry is not sent again`);
      }
      this.#goneBacklog.shift();
    }
  }

  // Deletes the Fedify data of each host that an administrator purged after the last purge that this process handled (design Section 9); at the start of the process, of each host in the list. A second delete of the same host changes nothing.
  async #purgeServers(): Promise<void> {
    const { purged } = await this.#serverRules();
    const hosts = new Map<string, number>();
    for (const entry of purged) {
      const host = entry.host.toLowerCase();
      const handled = this.#purged.get(host);
      if (handled === undefined || entry.at > handled) hosts.set(host, Math.max(entry.at, hosts.get(host) ?? entry.at));
    }
    // A host that Claire has no record of now needs no entry here: a new purge of it is a new record.
    const listed = new Set(purged.map((entry) => entry.host.toLowerCase()));
    for (const host of [...this.#purged.keys()]) if (!listed.has(host)) this.#purged.delete(host);
    if (hosts.size === 0) return;
    const names = new Set(hosts.keys());
    const deleted = await purgeHosts(this.#kv, names);
    this.diagnostics.reports.forget(names);
    for (const [host, at] of hosts) this.#purged.set(host, at);
    logInfo(`purged servers ${[...names].sort().join(", ")}: ${deleted} entries of the Fedify store deleted`);
  }

  // Returns an HTTP-signature-authenticated document loader using the actor's RSA key when available, falling back to SERVER_ACTOR_ID and finally unsigned ctx.documentLoader.
  async #signedDocumentLoader(ctx: Context<void>, identifier?: string | null): Promise<DocumentLoader> {
    if (identifier && identifier !== SERVER_ACTOR_ID) {
      try {
        const loader = await ctx.getDocumentLoader({ identifier });
        if (loader !== ctx.documentLoader) return loader;
      } catch {
        // Fall through to the server actor key.
      }
    }
    try {
      return await ctx.getDocumentLoader({ identifier: SERVER_ACTOR_ID });
    } catch {
      return ctx.documentLoader;
    }
  }

  // The actor whose key made the valid HTTP signature of a request, or null when the request has no valid signature.
  // The key document must be on the server of its owner: the actor of a key on another server is not a signer. A request with a body must have its digest in the signature (Fedify requires this for the draft form; this function requires it for RFC 9421).
  // `inbound` gives the diagnostic record of a failed check (contract 1.26): the inbox kind (null for a signed read), the activity type, and the body for the digest check.
  async #requestSigner(request: Request, config: ServerConfig, inbound: { inbox: InboxKind | null; type: string | null; body: Uint8Array | null } = { inbox: null, type: null, body: null }, loaderIdentifier?: string | null): Promise<string | null> {
    const signatureInput = request.headers.get("signature-input");
    // A request without a signature header is not a rejected request: it is an unsigned read.
    const signed = signatureInput !== null || request.headers.has("signature");
    // The host of a failed check is the host of the key ID, else the host of `actor` in the body of an inbox request (design Section 6.2).
    const record = (reason: string) => this.diagnostics.inboundRejected({ host: keyIdHost(request.headers) ?? (inbound.inbox === null || inbound.body === null ? null : actorHost(inbound.body)), inbox: inbound.inbox, type: inbound.type, reason, signature: signatureForm(request.headers) });
    if (hasUnsignedRfc9421Digest(request.method, request.headers)) {
      this.#traffic.inboundRejected();
      record("digest_not_signed");
      return null;
    }
    if (!signed) {
      if (inbound.inbox !== null) record("no_signature");
      return null;
    }
    try {
      const ctx = (await this.#federationFor(config)).createContext(new URL(config.canonical_origin), undefined);
      const currentTime = instant(this.#now());
      let result: Awaited<ReturnType<typeof verifyRequestDetailed>>;
      if (inbound.inbox !== null) {
        const documentLoader = await this.#signedDocumentLoader(ctx, loaderIdentifier);
        result = await verifyRequestDetailed(request, { documentLoader, contextLoader: ctx.contextLoader, currentTime });
      } else {
        // Signed GET endpoints serve public Claire server actors first without a /keys lookup; retry signed only on HTTP 401.
        try {
          result = await verifyRequestDetailed(request, { documentLoader: ctx.documentLoader, contextLoader: ctx.contextLoader, currentTime });
        } catch (error) {
          if (keyFetchReason(error) !== "key_fetch_failed:401") throw error;
          const documentLoader = await this.#signedDocumentLoader(ctx, loaderIdentifier);
          result = await verifyRequestDetailed(request, { documentLoader, contextLoader: ctx.contextLoader, currentTime });
        }
      }
      const key = result.verified ? result.key : null;
      const signer = key !== null && key.id !== null && key.ownerId !== null && haveSameAuthority(key.id, key.ownerId) ? key.ownerId : null;
      if (signer !== null) {
        const signerHost = httpHostOf(signer);
        if (signerHost !== null) this.#traffic.inboundVerified(signerHost, new URL(config.canonical_origin).hostname);
      } else if (signed) {
        this.#traffic.inboundRejected();
        record(result.verified ? "key_owner_mismatch" : fedifyReason(result.reason, result.reason.type === "invalidSignature" ? await signatureHint(request.headers, inbound.body, this.#now()) : null));
      } else if (inbound.inbox !== null) record("no_signature");
      return signer === null ? null : signer.href;
    } catch (error) {
      // The key could not be read. The request has no valid signature.
      if (signed) {
        this.#traffic.inboundRejected();
        record(keyFetchReason(error));
      } else logWarn(`signature check failed: ${(error as Error).name}`);
      return null;
    }
  }

  // One inbound activity of the knowledge federation (KNOWLEDGE_FEDERATION_DESIGN.md Section 13, unit KF1): the body as it came goes to Claire with the actor of the key. Claire writes it to its inbox journal before it processes it, and gives the same answer for a second delivery.
  // Answers: 401 without a valid signature, 403 for a blocked domain (after the signature check, as for the other inbox activities), 503 when Claire gave no answer (the sender tries again), else 202. The decision of Claire does not change the answer: a refusal is final, so the sender must not try again.
  async #knowledgeInbox(request: Request, config: ServerConfig, path: string, activity: Record<string, unknown>, blocked: boolean, body: Uint8Array): Promise<Response> {
    const type = typeof activity.type === "string" ? activity.type.slice(0, 64) : null;
    const signer = await this.#requestSigner(request, config, { inbox: inboxKindOf(path), type, body });
    if (signer === null) return text(401, "Failed to verify the request signature.");
    // The request to Claire has the activity and the two actor addresses. Its body limit is the limit of an inbox body, so an activity near that limit cannot go to Claire, and a second delivery cannot change that.
    if (body.byteLength > config.limits.inbox_body_bytes - KNOWLEDGE_ENVELOPE_BYTES) return text(413, "Content Too Large");
    const decision = (value: InboundDecisionRecord["decision"], reason: string | null) => this.#recordDecision({ host: new URL(signer).hostname, inbox: inboxKindOf(path), type, decision: value, reason, recipient: /^\/ap\/actors\/([1-9][0-9]{0,18})\/inbox$/.exec(path)?.[1] ?? null }, null);
    try {
      if (blocked || await this.isBlocked(new URL(signer).hostname)) {
        this.counters.blocked += 1;
        decision("blocked", "blocked_domain");
        return text(403, "Forbidden");
      }
      // The owner of the inbox: an actor path without `/inbox`, or null for the shared inbox.
      const recipient = path === "/ap/inbox" ? null : `${config.canonical_origin}${path.slice(0, -"/inbox".length)}`;
      const result = await this.#api.knowledgeActivity({ activity, signer, verified_by: "http-signature", recipient });
      this.knowledgeCounters[result.decision] += 1;
      if (result.decision !== "processed" && result.decision !== "duplicate") {
        logWarn(`knowledge activity ${result.decision}: ${result.reason}`);
        decision(result.decision, result.reason);
      }
      return new Response(null, { status: 202 });
    } catch (error) {
      logError(`internal federation API is not available: ${(error as Error).name}: ${(error as Error).message}`);
      return text(503, "Service Unavailable", { "retry-after": "5" });
    }
  }

  // Detects HTTP-signed Accept/Reject responses (such as Mastodon replies to Follow or QuoteRequest) whose embedded object is an unsigned JSON map with a local portable ID, which Fedify 2.4.7 rejects with 401 compound proof failure.
  async #portableObjectReplyTarget(request: Request, config: ServerConfig, body: Uint8Array): Promise<PortableObjectReplyTarget | null> {
    const cleanPath = new URL(request.url).pathname;
    let recipient: string | null = null;
    let gatewayDid: string | null = null;
    if (cleanPath !== "/ap/inbox") {
      const gateway = parseGatewayPath(cleanPath);
      const innerPath = gateway !== null ? gateway.path : cleanPath;
      const actorMatch = /^\/ap\/actors\/([^/]+)\/inbox$/.exec(innerPath);
      if (actorMatch === null) return null;
      try {
        recipient = decodeURIComponent(actorMatch[1]);
      } catch {
        return null;
      }
      gatewayDid = gateway?.did ?? null;
    }
    let parsed: unknown;
    try {
      parsed = JSON.parse(new TextDecoder().decode(body));
    } catch {
      return null;
    }
    if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed)) return null;
    const document = parsed as Record<string, unknown>;
    if (document.type !== "Accept" && document.type !== "Reject") return null;
    const idUrl = parseNonPortableHttpUrl(document.id);
    const actorUrl = parseNonPortableHttpUrl(document.actor);
    if (idUrl === null || actorUrl === null) return null;
    const obj = document.object;
    if (typeof obj !== "object" || obj === null || Array.isArray(obj)) return null;
    const objRecord = obj as Record<string, unknown>;
    if ("proof" in objRecord || typeof objRecord.id !== "string") return null;
    const objUrl = parseApUrl(objRecord.id);
    if (objUrl === null || portableDidOf(objUrl) === null) return null;
    if (!(await this.#ownsObjectIri(objUrl, config.canonical_origin))) return null;
    return { type: document.type, document, idUrl, actorUrl, objUrl, recipient, gatewayDid };
  }

  async #portableObjectReplyInbox(request: Request, config: ServerConfig, path: string, target: PortableObjectReplyTarget, blocked: boolean, body: Uint8Array): Promise<Response> {
    const signer = await this.#requestSigner(request, config, { inbox: inboxKindOf(path), type: target.type, body }, target.recipient);
    if (signer === null) return text(401, "Failed to verify the request signature.");
    if (!samePortableOrHttpId(new URL(signer), target.actorUrl)) {
      this.#traffic.inboundRejected();
      this.diagnostics.inboundRejected({ host: keyIdHost(request.headers) ?? actorHost(body), inbox: inboxKindOf(path), type: target.type, reason: "signer_actor_mismatch", signature: signatureForm(request.headers) }, target.idUrl.href.slice(0, 512));
      return text(401, "Failed to verify the request signature.");
    }
    try {
      if (blocked || await this.isBlocked(new URL(signer).hostname)) {
        this.counters.blocked += 1;
        this.#recordDecision({ host: new URL(signer).hostname, inbox: inboxKindOf(path), type: target.type, decision: "blocked", reason: "blocked_domain", recipient: target.recipient }, target.objUrl.href);
        return text(403, "Forbidden");
      }
      if (target.recipient !== null) {
        if (target.recipient === SERVER_ACTOR_ID) {
          if (target.gatewayDid !== null) return notFound();
        } else {
          if (!PUBLIC_ID.test(target.recipient)) return notFound();
          const actorRecord = await this.#api.actor(target.recipient);
          if (actorRecord === null || (target.gatewayDid !== null && actorRecord.portable_did !== target.gatewayDid)) return notFound();
        }
      }
      const fed = await this.#federationFor(config);
      const baseCtx = fed.createContext(new URL(config.canonical_origin), undefined);
      const normalized = { "@context": target.document["@context"] ?? AS2_CONTEXT, ...target.document, object: target.objUrl.href };
      const parsedActivity = await (target.type === "Accept" ? Accept : Reject).fromJsonLd(normalized, { contextLoader: baseCtx.contextLoader }).catch(() => null);
      if (parsedActivity === null) return text(400, "Invalid activity");
      const documentLoader = await baseCtx.getDocumentLoader({ identifier: target.recipient ?? SERVER_ACTOR_ID });
      const inboxCtx = Object.assign(baseCtx, { recipient: target.recipient, documentLoader, forwardActivity: () => Promise.resolve() }) as unknown as InboxContext<void>;
      await this.#onActivity(inboxCtx, parsedActivity);
      return new Response(null, { status: 202 });
    } catch (error) {
      logError(`portable reply inbox failed: ${(error as Error).name}: ${(error as Error).message}`);
      return text(503, "Service Unavailable", { "retry-after": "5" });
    }
  }

  // The body of a rendition (contract 1.20, phase E4b): the sidecar verifies the HTTP signature, and Claire answers only the server actor of another Claire server (KS1). Each refusal is the same 404.
  async #renditionBody(request: Request, config: ServerConfig, publicId: string): Promise<Response> {
    return await this.#signedDocument(request, config, (signer) => this.#api.renditionBody(publicId, signer));
  }

  // A translated rendition body (FNU6 Lane B, contract 1.41): signed GET for server actors only.
  async #renditionBodyTranslation(request: Request, config: ServerConfig, publicId: string, lang: string): Promise<Response> {
    return await this.#signedDocument(request, config, (signer) => this.#api.renditionBodyTranslation(publicId, lang, signer));
  }

  #looksLikeKbSignedInboxRequest(headers: Headers): boolean {
    const raw = `${headers.get("signature-input") ?? ""} ${headers.get("signature") ?? ""}`;
    return /keyid\s*=\s*"https?:\/\/[^"]+\/ap\/kb\/[1-9][0-9]{0,18}(?:#[^"]*)?"/i.test(raw);
  }

  // Handles Decision 2B host KB actor inbox (/ap/kb/{number}/inbox) for non-KF activities (Create, Update, Delete) with HTTP signature + OIP verification and #main-key relay to remote collaborators.
  async #kbActorInbox(request: Request, config: ServerConfig, path: string, kbNumber: string, blocked: boolean, body: Uint8Array): Promise<Response> {
    if (hasUnsignedRfc9421Digest(request.method, request.headers)) {
      this.#traffic.inboundRejected();
      const fields = activityFields(body);
      this.diagnostics.inboundRejected({ host: keyIdHost(request.headers) ?? actorHost(body), inbox: "kb", type: fields.type, reason: "digest_not_signed", signature: "rfc9421" }, fields.id);
      return text(401, "Failed to verify the request signature.");
    }
    let parsed: unknown;
    try {
      parsed = JSON.parse(new TextDecoder().decode(body));
    } catch {
      return text(400, "Invalid activity");
    }
    if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed)) return text(400, "Invalid activity");
    const doc = parsed as Record<string, unknown>;
    const rawType = typeof doc.type === "string" ? doc.type : null;
    const signer = await this.#requestSigner(request, config, { inbox: "kb", type: rawType, body });
    if (signer === null) return text(401, "Failed to verify the request signature.");
    const signerHost = new URL(signer).hostname;
    const decide = (decision: InboundDecisionRecord["decision"], reason: string | null, objIri: string | null = null) =>
      this.#recordDecision({ host: signerHost, inbox: "kb", type: rawType, decision, reason, recipient: null }, objIri);
    try {
      if (blocked || await this.isBlocked(signerHost)) {
        this.counters.blocked += 1;
        decide("blocked", "blocked_domain");
        return text(403, "Forbidden");
      }
      const allowedRawTypes = new Set(["Create", "Update", "Delete", "Follow", "Undo", "Like", "Announce"]);
      if (rawType === null || !allowedRawTypes.has(rawType)) {
        this.counters.dropped += 1;
        decide("dropped", "unsupported_type");
        return new Response(null, { status: 202 });
      }
      const fed = await this.#federationFor(config);
      const ctx = fed.createContext(new URL(config.canonical_origin), undefined);
      const documentLoader = await this.#signedDocumentLoader(ctx, SERVER_ACTOR_ID);
      const activity = await Activity.fromJsonLd(doc, { contextLoader: ctx.contextLoader }).catch(() => null);
      if (activity === null || activity.id === null || activity.actorId === null || !isSupportedApUrl(activity.id)) {
        this.counters.dropped += 1;
        decide("dropped", "invalid_activity");
        return new Response(null, { status: 202 });
      }
      if (!samePortableOrHttpId(activity.actorId, new URL(signer))) {
        this.#traffic.inboundRejected();
        this.diagnostics.inboundRejected({ host: keyIdHost(request.headers) ?? signerHost, inbox: "kb", type: rawType, reason: "signer_actor_mismatch", signature: signatureForm(request.headers) }, activity.id.href.slice(0, 512));
        return text(401, "Failed to verify the request signature.");
      }
      const scribeCheck = await this.#api.scribeInboundCheck({ target_kind: "kb", target_id: kbNumber, signer_actor_iri: signer, activity_type: rawType });
      if (scribeCheck !== null && !scribeCheck.allowed) {
        decide("rejected", scribeCheck.reason ?? "scribe_external_disabled");
        return new Response(JSON.stringify({ error: scribeCheck.reason ?? "scribe_external_disabled" }), { status: 403, headers: { "content-type": "application/json; charset=utf-8", "cache-control": "no-store" } });
      }
      let verifiedOip = false;
      const activityNeedsOip = "proof" in doc || portableDidOf(activity.id) !== null || portableDidOf(activity.actorId) !== null;
      if (activityNeedsOip) {
        const res = ctx.verifyPortableObject
          ? await ctx.verifyPortableObject(doc, { documentLoader, contextLoader: ctx.contextLoader, documentUrl: activity.id })
          : { verified: false as const };
        if ((portableDidOf(activity.id) !== null || portableDidOf(activity.actorId) !== null) && !res.verified) {
          this.#traffic.inboundRejected();
          this.diagnostics.inboundRejected({ host: signerHost, inbox: "kb", type: rawType, reason: "proof_invalid", signature: signatureForm(request.headers) }, activity.id.href.slice(0, 512));
          return text(401, "Failed to verify the request signature.");
        }
        verifiedOip = res.verified;
      }
      if (rawType === "Follow" || rawType === "Undo" || rawType === "Like" || rawType === "Announce") {
        const fetchedActor = await activity.getActor({ documentLoader, contextLoader: ctx.contextLoader, suppressError: true }).catch(() => null);
        if (fetchedActor === null || fetchedActor.id === null || !samePortableOrHttpId(fetchedActor.id, activity.actorId) || fetchedActor.inboxId === null) {
          this.counters.dropped += 1;
          decide("dropped", "invalid_actor");
          return new Response(null, { status: 202 });
        }
        const summary = await actorSummary(fetchedActor, ctx.contextLoader);
        const profile: ActorProfileSummary | null = summary === null ? null : {
          handle: summary.handle,
          name: summary.name,
          actor_type: summary.type,
          url: summary.url,
          icon: summary.icon,
          image: summary.image,
          locked: summary.locked,
          indexable: summary.indexable,
          gateways: summary.gateways,
        };
        const remote: InboxActor = { iri: fetchedActor.id.href, inbox: fetchedActor.inboxId.href, shared_inbox: fetchedActor.endpoints?.sharedInbox?.href ?? null, profile };
        let objectType: string | null = null;
        let objectIri = activity.objectId?.href ?? null;
        if (activity instanceof Undo) {
          const embedded = await parseEmbeddedActivityObject(doc, ctx.contextLoader);
          const undone = embedded instanceof Activity ? embedded : await activity.getObject({ documentLoader, contextLoader: ctx.contextLoader, suppressError: true }).catch(() => null);
          if (undone instanceof Activity) {
            const undoneType = getTypeId(undone);
            objectType = undoneType.hash.slice(1) || undoneType.href;
            objectIri = undone.objectId?.href ?? null;
          }
        }
        const decision = await this.#api.inboxEvent({
          event_id: activity.id.href,
          type: rawType,
          object_type: objectType,
          recipient_public_id: null,
          actor: remote,
          object_iri: objectIri,
          target_iri: null,
          object_iris: [],
          report_content: null,
          vote_option: null,
          verified_by: verifiedOip ? "object-integrity-proof" : "http-signature",
        });
        this.counters[decision.decision] += 1;
        if (decision.decision !== "accepted") {
          decide(decision.decision, decision.reason, objectIri);
          if (decision.reason === "scribe_external_disabled" || decision.reason === "scribe_terminated") {
            return new Response(JSON.stringify({ error: decision.reason }), { status: 403, headers: { "content-type": "application/json; charset=utf-8", "cache-control": "no-store" } });
          }
          return new Response(null, { status: 202 });
        }
        if (rawType === "Follow" && decision.reply === "accept") {
          const digest = new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(activity.id.href)));
          const acceptId = `${config.canonical_origin}/ap/kb/${kbNumber}#accepts/${[...digest.slice(0, 16)].map((b) => b.toString(16).padStart(2, "0")).join("")}`;
          const acceptDoc = {
            "@context": AS2_CONTEXT,
            id: acceptId,
            type: "Accept",
            actor: `${config.canonical_origin}/ap/kb/${kbNumber}`,
            object: activity.id.href,
          };
          await this.#sendKbSignedDocument(config, ctx, kbNumber, acceptDoc, [{ actorIri: fetchedActor.id.href, inboxIri: fetchedActor.inboxId.href }]);
        }
        return new Response(null, { status: 202 });
      }
      let normal: TimelineObject | null = null;
      let deletedIri: string | null = null;
      if (rawType === "Delete") {
        if (activity.objectId === null || !isSupportedApUrl(activity.objectId)) {
          this.counters.dropped += 1;
          decide("dropped", "no_object");
          return new Response(null, { status: 202 });
        }
        deletedIri = activity.objectId.href;
      } else {
        let obj = await activity.getObject({ documentLoader: noFetch, contextLoader: ctx.contextLoader, suppressError: true });
        if (obj === null) obj = await parseEmbeddedActivityObject(doc, ctx.contextLoader);
        if (!isPost(obj) || obj.id === null || !isSupportedApUrl(obj.id)) {
          this.counters.dropped += 1;
          decide("dropped", "invalid_object");
          return new Response(null, { status: 202 });
        }
        if (obj.attributionId === null || !samePortableOrHttpId(obj.attributionId, activity.actorId)) {
          this.counters.dropped += 1;
          decide("dropped", "actor_mismatch", obj.id.href);
          return new Response(null, { status: 202 });
        }
        const objHost = httpHostOf(obj.id);
        if (objHost !== null && await this.isBlocked(objHost)) {
          this.counters.blocked += 1;
          decide("blocked", "blocked_object_domain", obj.id.href);
          return text(403, "Forbidden");
        }
        const rawObj = typeof doc.object === "object" && doc.object !== null && !Array.isArray(doc.object) ? doc.object as Record<string, unknown> : null;
        if (rawObj !== null && ("proof" in rawObj || portableDidOf(obj.id) !== null)) {
          const objDoc = "@context" in rawObj ? rawObj : { "@context": doc["@context"] ?? AS2_CONTEXT, ...rawObj };
          const objRes = ctx.verifyPortableObject
            ? await ctx.verifyPortableObject(objDoc, { documentLoader, contextLoader: ctx.contextLoader, documentUrl: obj.id })
            : { verified: false as const };
          if (portableDidOf(obj.id) !== null && !objRes.verified) {
            this.#traffic.inboundRejected();
            this.diagnostics.inboundRejected({ host: signerHost, inbox: "kb", type: rawType, reason: "proof_invalid", signature: signatureForm(request.headers) }, activity.id.href.slice(0, 512));
            return text(401, "Failed to verify the request signature.");
          }
          verifiedOip = objRes.verified;
        }
        const fetchedActor = await activity.getActor({ documentLoader, contextLoader: ctx.contextLoader, suppressError: true }).catch(() => null);
        const authorActor = fetchedActor !== null && fetchedActor.id !== null && samePortableOrHttpId(fetchedActor.id, activity.actorId) ? fetchedActor : null;
        const author = (authorActor !== null ? await timelineActorProfile(authorActor, ctx.contextLoader) : null) ?? { iri: activity.actorId.href, name: null, handle: null, gateways: [] };
        const built = await normalObject(obj, author, { documentLoader: noFetch, contextLoader: ctx.contextLoader, verifyPortableObject: ctx.verifyPortableObject?.bind(ctx), isBlocked: (h) => this.isBlocked(h), rawObject: rawObj, activity, authorActor });
        if (typeof built === "string") {
          this.counters.dropped += 1;
          decide("dropped", built, obj.id.href);
          return new Response(null, { status: 202 });
        }
        normal = built;
      }
      if (rawType !== "Create" && rawType !== "Update" && rawType !== "Delete") {
        return new Response(null, { status: 202 });
      }
      const eventRes = await this.#api.kbInboxEvents({
        kb_number: kbNumber,
        activity_type: rawType,
        activity_id: activity.id.href,
        signer_actor_iri: signer,
        object: normal,
        deleted_iri: deletedIri,
        verified_oip: verifiedOip,
      });
      this.counters[eventRes.accepted ? "accepted" : "ignored"] += 1;
      if (!eventRes.accepted) {
        decide("ignored", eventRes.reason, normal?.object_iri ?? deletedIri);
        if (eventRes.reason === "scribe_external_disabled" || eventRes.reason === "scribe_terminated") {
          return new Response(JSON.stringify({ error: eventRes.reason }), { status: 403, headers: { "content-type": "application/json; charset=utf-8", "cache-control": "no-store" } });
        }
        return new Response(null, { status: 202 });
      }
      if (eventRes.relay_recipients.length > 0) {
        const dedupKey = ["_claire", "kb_relay", kbNumber, activity.id.href] as const;
        if ((await this.#kv.get(dedupKey)) === undefined) {
          await this.#kv.set(dedupKey, true, { ttl: KB_RELAY_DEDUP_TTL });
          await this.#relayKbActivity(config, ctx, kbNumber, doc, eventRes.relay_recipients);
        }
      }
      return new Response(null, { status: 202 });
    } catch (error) {
      logError(`kb inbox ${path} failed: ${(error as Error).name}: ${(error as Error).message}`);
      return text(503, "Service Unavailable", { "retry-after": "5" });
    }
  }

  async #sendKbSignedDocument(config: ServerConfig, ctx: Context<void>, kbNumber: string, activityDoc: Record<string, unknown>, targets: { actorIri: string; inboxIri: string }[]): Promise<void> {
    if (targets.length === 0) return;
    const pairs = await this.#kbKeyPairs(kbNumber);
    if (pairs.length === 0) {
      logWarn(`kb activity ${kbNumber}: no KB signing key available`);
      return;
    }
    const keyId = new URL(`${config.canonical_origin}/ap/kb/${kbNumber}#main-key`);
    const privateKey = pairs[0].privateKey;
    const checkAddress = privateNetworkAddressCheck(() => this.privateNetworkPolicy(), {
      onBlockedSubdomain: (host, parentHost, context) => this.recordBlockedSubdomain(host, parentHost, context),
    });
    const fetcher = pinnedFetch(undefined, () => this.privateNetworkPolicy(), (host, parentHost, context) => this.recordBlockedSubdomain(host, parentHost, context));
    const payload = JSON.stringify(activityDoc);
    const seen = new Set<string>();
    const ownOrigin = new URL(config.canonical_origin).origin;
    for (const target of targets) {
      let inboxUrl: URL;
      try {
        inboxUrl = new URL(target.inboxIri);
      } catch {
        continue;
      }
      if (seen.has(inboxUrl.href)) continue;
      seen.add(inboxUrl.href);
      if (!isSupportedApUrl(inboxUrl)) continue;
      const isLocal = inboxUrl.origin === ownOrigin;
      if (!isLocal) {
        const host = httpHostOf(inboxUrl);
        if (host !== null && (await this.isBlocked(host) || await this.isUnavailable(host))) continue;
        try {
          await checkAddress(inboxUrl);
        } catch {
          continue;
        }
      }
      const sendSigned = async (spec: HttpMessageSignaturesSpec): Promise<Response> => {
        const timeout = AbortSignal.timeout(15_000);
        const req = new Request(inboxUrl, { method: "POST", headers: { "content-type": "application/activity+json" }, body: payload, redirect: "manual", signal: timeout });
        const signed = await signRequest(req, privateKey, keyId, { currentTime: instant(this.#now()), spec });
        return isLocal ? await this.handle(signed) : await fetcher(signed, { signal: timeout });
      };
      try {
        let resp = await sendSigned("rfc9421");
        if (resp.status === 401 || resp.status === 400) {
          await resp.body?.cancel();
          resp = await sendSigned("draft-cavage-http-signatures-12");
        }
        await resp.body?.cancel();
      } catch {
        void ctx;
      }
    }
  }

  async #relayKbActivity(config: ServerConfig, ctx: Context<void>, kbNumber: string, activityDoc: Record<string, unknown>, recipients: string[]): Promise<void> {
    const pairs = await this.#kbKeyPairs(kbNumber);
    if (pairs.length === 0) {
      logWarn(`kb relay ${kbNumber}: no KB signing key available`);
      return;
    }
    const keyId = new URL(`${config.canonical_origin}/ap/kb/${kbNumber}#main-key`);
    const privateKey = pairs[0].privateKey;
    const checkAddress = privateNetworkAddressCheck(() => this.privateNetworkPolicy(), {
      onBlockedSubdomain: (host, parentHost, context) => this.recordBlockedSubdomain(host, parentHost, context),
    });
    const fetcher = pinnedFetch(undefined, () => this.privateNetworkPolicy(), (host, parentHost, context) => this.recordBlockedSubdomain(host, parentHost, context));
    const docLoader = await ctx.getDocumentLoader({ identifier: SERVER_ACTOR_ID });
    const sanitized = { ...activityDoc };
    delete sanitized.bto;
    delete sanitized.bcc;
    if (typeof sanitized.object === "object" && sanitized.object !== null && !Array.isArray(sanitized.object)) {
      const cleanObj = { ...(sanitized.object as Record<string, unknown>) };
      delete cleanObj.bto;
      delete cleanObj.bcc;
      sanitized.object = cleanObj;
    }
    const payload = JSON.stringify(sanitized);
    const seen = new Set<string>();
    for (const rawRecipient of recipients) {
      if (seen.has(rawRecipient)) continue;
      seen.add(rawRecipient);
      let recipientUrl: URL;
      try {
        recipientUrl = new URL(rawRecipient);
      } catch {
        continue;
      }
      if (!isSupportedApUrl(recipientUrl)) continue;
      const recipientHost = httpHostOf(recipientUrl);
      if (recipientHost !== null && (await this.isBlocked(recipientHost) || await this.isUnavailable(recipientHost))) continue;
      let inboxUrl: URL;
      try {
        const remote = await docLoader(recipientUrl.href, { signal: AbortSignal.timeout(15_000) });
        const docUrl = new URL(remote.documentUrl);
        if (!haveSameAuthority(docUrl, recipientUrl)) continue;
        const actorDoc = typeof remote.document === "object" && remote.document !== null && !Array.isArray(remote.document) ? remote.document as Record<string, unknown> : null;
        if (actorDoc === null || typeof actorDoc.id !== "string" || !samePortableOrHttpId(new URL(actorDoc.id), recipientUrl) || typeof actorDoc.inbox !== "string") continue;
        inboxUrl = new URL(actorDoc.inbox);
      } catch {
        continue;
      }
      if (!haveSameAuthority(inboxUrl, recipientUrl)) continue;
      const inboxHost = httpHostOf(inboxUrl);
      if (inboxHost !== null && (await this.isBlocked(inboxHost) || await this.isUnavailable(inboxHost))) continue;
      try {
        await checkAddress(inboxUrl);
      } catch {
        continue;
      }
      const specKey = [...HOST_KV_PREFIXES.httpMessageSignaturesSpec, inboxUrl.origin] as const;
      const cachedSpec = await this.#kv.get<HttpMessageSignaturesSpec>(specKey);
      const firstSpec: HttpMessageSignaturesSpec = cachedSpec === "rfc9421" || cachedSpec === "draft-cavage-http-signatures-12" ? cachedSpec : "rfc9421";
      const alternateSpec: HttpMessageSignaturesSpec = firstSpec === "rfc9421" ? "draft-cavage-http-signatures-12" : "rfc9421";
      const sendSigned = async (spec: HttpMessageSignaturesSpec): Promise<Response> => {
        const timeout = AbortSignal.timeout(15_000);
        const req = new Request(inboxUrl, { method: "POST", headers: { "content-type": "application/activity+json" }, body: payload, redirect: "manual", signal: timeout });
        return await fetcher(await signRequest(req, privateKey, keyId, { currentTime: instant(this.#now()), spec }), { signal: timeout });
      };
      let usedSpec = firstSpec;
      try {
        let resp = await sendSigned(firstSpec);
        if (resp.status === 401 || resp.status === 400) {
          await resp.body?.cancel();
          usedSpec = alternateSpec;
          resp = await sendSigned(alternateSpec);
        }
        await resp.body?.cancel();
        if (resp.status >= 200 && resp.status < 300) {
          await this.#kv.set(specKey, usedSpec, { ttl: Temporal.Duration.from({ days: 90 }) });
          this.#traffic.deliverySucceeded();
        } else {
          this.#traffic.deliveryFailed(resp.status >= 500 ? "http_5xx" : "http_4xx");
        }
      } catch (error) {
        if (!(error instanceof PrivateAddressError)) this.#traffic.deliveryFailed("other");
      }
    }
  }

  // Handles personal/shared inbox deliveries signed by a remote KB actor (/ap/kb/{digits}) so relayed posts with author OIPs are verified without triggering Fedify actorKeyMismatch.
  async #kbRelayedInbox(request: Request, config: ServerConfig, path: string, blocked: boolean, body: Uint8Array): Promise<Response> {
    if (hasUnsignedRfc9421Digest(request.method, request.headers)) {
      this.#traffic.inboundRejected();
      const fields = activityFields(body);
      this.diagnostics.inboundRejected({ host: keyIdHost(request.headers) ?? actorHost(body), inbox: inboxKindOf(path), type: fields.type, reason: "digest_not_signed", signature: "rfc9421" }, fields.id);
      return text(401, "Failed to verify the request signature.");
    }
    let parsed: unknown;
    try {
      parsed = JSON.parse(new TextDecoder().decode(body));
    } catch {
      return text(400, "Invalid activity");
    }
    if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed)) return text(400, "Invalid activity");
    const doc = parsed as Record<string, unknown>;
    const rawType = typeof doc.type === "string" ? doc.type : null;
    const recipientMatch = /^\/ap\/actors\/([^/]+)\/inbox$/.exec(parseGatewayPath(path)?.path ?? path);
    let recipientHint: string | null = null;
    if (recipientMatch !== null) {
      try {
        recipientHint = decodeURIComponent(recipientMatch[1]);
      } catch {
        recipientHint = null;
      }
    }
    const signer = await this.#requestSigner(request, config, { inbox: inboxKindOf(path), type: rawType, body }, recipientHint);
    if (signer === null) return text(401, "Failed to verify the request signature.");
    let signerUrl: URL;
    try {
      signerUrl = new URL(signer);
    } catch {
      return text(401, "Failed to verify the request signature.");
    }
    if (!isKbActorIri(signerUrl)) return text(401, "Failed to verify the request signature.");
    try {
      if (blocked || await this.isBlocked(signerUrl.hostname)) {
        this.counters.blocked += 1;
        this.#recordDecision({ host: signerUrl.hostname, inbox: inboxKindOf(path), type: rawType, decision: "blocked", reason: "blocked_domain", recipient: null }, null);
        return text(403, "Forbidden");
      }
      const cleanPath = new URL(request.url).pathname;
      let recipient: string | null = null;
      let gatewayDid: string | null = null;
      if (cleanPath !== "/ap/inbox") {
        const gateway = parseGatewayPath(cleanPath);
        const innerPath = gateway !== null ? gateway.path : cleanPath;
        const actorMatch = /^\/ap\/actors\/([^/]+)\/inbox$/.exec(innerPath);
        if (actorMatch === null) return notFound();
        recipient = decodeURIComponent(actorMatch[1]);
        gatewayDid = gateway?.did ?? null;
        if (recipient === SERVER_ACTOR_ID) {
          if (gatewayDid !== null) return notFound();
        } else {
          if (!PUBLIC_ID.test(recipient)) return notFound();
          const actorRecord = await this.#api.actor(recipient);
          if (actorRecord === null || (gatewayDid !== null && actorRecord.portable_did !== gatewayDid)) return notFound();
        }
      }
      const fed = await this.#federationFor(config);
      const baseCtx = fed.createContext(new URL(config.canonical_origin), undefined);
      const documentLoader = await this.#signedDocumentLoader(baseCtx, recipient ?? SERVER_ACTOR_ID);
      const parsedActivity = await Activity.fromJsonLd(doc, { contextLoader: baseCtx.contextLoader }).catch(() => null);
      if (parsedActivity === null || parsedActivity.id === null || parsedActivity.actorId === null) {
        return text(400, "Invalid activity");
      }
      const sameActor = samePortableOrHttpId(parsedActivity.actorId, signerUrl);
      let oipVerified = false;
      const rawObj = typeof doc.object === "object" && doc.object !== null && !Array.isArray(doc.object) ? doc.object as Record<string, unknown> : null;
      if (rawObj !== null && "proof" in rawObj) {
        const objDoc = "@context" in rawObj ? rawObj : { "@context": doc["@context"] ?? AS2_CONTEXT, ...rawObj };
        const objId = typeof rawObj.id === "string" && URL.canParse(rawObj.id) ? new URL(rawObj.id) : parsedActivity.id;
        const res = baseCtx.verifyPortableObject
          ? await baseCtx.verifyPortableObject(objDoc, { documentLoader, contextLoader: baseCtx.contextLoader, documentUrl: objId })
          : { verified: false as const };
        oipVerified = res.verified;
      } else if ("proof" in doc) {
        const res = baseCtx.verifyPortableObject
          ? await baseCtx.verifyPortableObject(doc, { documentLoader, contextLoader: baseCtx.contextLoader, documentUrl: parsedActivity.id })
          : { verified: false as const };
        oipVerified = res.verified;
      }
      if (!sameActor && !oipVerified) {
        this.#traffic.inboundRejected();
        this.diagnostics.inboundRejected({ host: signerUrl.hostname, inbox: inboxKindOf(path), type: rawType, reason: "proof_invalid", signature: signatureForm(request.headers) }, parsedActivity.id.href.slice(0, 512));
        return text(401, "Failed to verify the request signature.");
      }
      const inboxCtx = Object.assign(baseCtx, { recipient, documentLoader, forwardActivity: () => Promise.resolve() }) as unknown as InboxContext<void>;
      if (oipVerified) this.#relayedKbByCtx.set(inboxCtx, signer);
      await this.#onActivity(inboxCtx, parsedActivity);
      return new Response(null, { status: 202 });
    } catch (error) {
      logError(`kb relayed inbox failed: ${(error as Error).name}: ${(error as Error).message}`);
      return text(503, "Service Unavailable", { "retry-after": "5" });
    }
  }

  // A document that Claire gives only to a reader with a valid HTTP signature (the body of a rendition, the source index). Each refusal is the same 404; a query has no answer.
  async #signedDocument(request: Request, config: ServerConfig, read: (signer: string | undefined) => Promise<Record<string, unknown> | null>): Promise<Response> {
    if (new URL(request.url).searchParams.size > 0) return notFound();
    const signer = await this.#requestSigner(request, config);
    try {
      const document = await read(signer ?? undefined);
      if (document === null) return notFound();
      return new Response(request.method === "HEAD" ? null : JSON.stringify(document), { status: 200, headers: { "content-type": "application/activity+json", "cache-control": "private, no-store", vary: "Accept, Signature" } });
    } catch (error) {
      if (error instanceof InternalApiError && error.status === 400) return notFound();
      logError(`internal federation API is not available: ${(error as Error).name}: ${(error as Error).message}`);
      return text(503, "Service Unavailable", { "retry-after": "5" });
    }
  }

  // A Lane B collection of an own published object (renditions or plus-ones). Claire gives the document; replies, likes, and shares go through Fedify setOrderedCollectionDispatcher.
  async #objectCollection(request: Request, config: ServerConfig, publicId: string, name: LaneBObjectCollectionName, gatewayDid: string | null = null): Promise<Response> {
    const params = new URL(request.url).searchParams;
    for (const key of params.keys()) if (key !== "page" && key !== "cursor") return notFound();
    try {
      const document = await this.#api.objectCollection(publicId, name, { page: params.get("page") ?? undefined, cursor: params.get("cursor") ?? undefined });
      if (document === null) return notFound();
      let payload = document;
      if (gatewayDid !== null) {
        const classicPrefix = `${config.canonical_origin}/ap/objects/`;
        const gatewayBase = compatibleObjectId(gatewayDid, null, publicId, [config.canonical_origin], () => new URL(`${classicPrefix}${publicId}`)).href;
        payload = {
          ...document,
          id: `${gatewayBase}/${name}`,
          ...(Array.isArray(document.orderedItems)
            ? {
              orderedItems: document.orderedItems.map((item) => {
                if (typeof item !== "string" || !item.startsWith(classicPrefix)) return item;
                const itemId = item.slice(classicPrefix.length);
                return /^[1-9][0-9]{0,18}$/.test(itemId) ? compatibleObjectId(gatewayDid, null, itemId, [config.canonical_origin], () => new URL(item)).href : item;
              }),
            }
            : {}),
        };
      }
      return new Response(request.method === "HEAD" ? null : JSON.stringify(payload), { status: 200, headers: { "content-type": "application/activity+json", "cache-control": "public, max-age=60" } });
    } catch (error) {
      if (error instanceof InternalApiError && error.status === 400) return notFound();
      logError(`internal federation API is not available: ${(error as Error).name}: ${(error as Error).message}`);
      return text(503, "Service Unavailable", { "retry-after": "5" });
    }
  }

  // A collection of shared knowledge for another server (KNOWLEDGE_FEDERATION_DESIGN.md Sections 6.3 and 8.1, KS1). The sidecar verifies the HTTP signature of the request; Claire decides with the actor of the key and gives the ActivityStreams document.
  // A request without a valid signature goes to Claire without a signer and gets the same 404 as each other refusal: a blocked server learns nothing.
  async #knowledgeCollection(request: Request, config: ServerConfig, name: "kb" | "themes"): Promise<Response> {
    const params = new URL(request.url).searchParams;
    // The query of a page: `page=true` and `max_id`. A request with another key has no answer.
    for (const key of params.keys()) if (key !== "page" && key !== "max_id") return notFound();
    const signer = await this.#requestSigner(request, config);
    try {
      const result = await this.#api.knowledgeCollection(name, { signer, page: params.get("page") ?? undefined, maxId: params.get("max_id") ?? undefined });
      if (result === null) return notFound();
      return new Response(request.method === "HEAD" ? null : JSON.stringify(result.document), { status: 200, headers: { "content-type": "application/activity+json", "cache-control": "private, no-store", vary: "Accept, Signature" } });
    } catch (error) {
      // A query that Claire does not accept is a request that has no answer.
      if (error instanceof InternalApiError && error.status === 400) return notFound();
      logError(`internal federation API is not available: ${(error as Error).name}: ${(error as Error).message}`);
      return text(503, "Service Unavailable", { "retry-after": "5" });
    }
  }

  // A knowledge base actor of this server (KNOWLEDGE_FEDERATION_DESIGN.md Section 9.2, unit KF3): the actor document, a collection (followers, outbox, documents), or one document. Claire gives each document, and the sidecar gives it without a change.
  // The actor document needs no signature: another server reads it to verify the signature of an activity. Each other path answers only a request with a valid HTTP signature that Claire accepts (KS1); each refusal is the same 404.
  async #knowledgeBaseActor(request: Request, config: ServerConfig, match: RegExpExecArray): Promise<Response> {
    const [, number, plain, documents, documentId] = match;
    const params = new URL(request.url).searchParams;
    const answer = (document: Record<string, unknown> | null, cache: string): Response => document === null ? notFound() : new Response(request.method === "HEAD" ? null : JSON.stringify(document), { status: 200, headers: { "content-type": "application/activity+json", "cache-control": cache, vary: "Accept, Signature" } });
    try {
      if (plain === undefined && documents === undefined) {
        if (params.size > 0) return notFound();
        return answer(await this.#api.kbActor(number), "public, max-age=180");
      }
      // The query of a page of the documents collection: `page=true` and `max_id`. A request with another key has no answer.
      for (const key of params.keys()) if (documents === undefined || documentId !== undefined || (key !== "page" && key !== "max_id")) return notFound();
      const signer = await this.#requestSigner(request, config);
      const part = { collection: (plain ?? documents) as "followers" | "outbox" | "documents", document: documentId };
      return answer(await this.#api.kbActorPart(number, part, { signer, page: params.get("page") ?? undefined, maxId: params.get("max_id") ?? undefined }), "private, no-store");
    } catch (error) {
      // A query that Claire does not accept is a request that has no answer.
      if (error instanceof InternalApiError && error.status === 400) return notFound();
      logError(`internal federation API is not available: ${(error as Error).name}: ${(error as Error).message}`);
      return text(503, "Service Unavailable", { "retry-after": "5" });
    }
  }

  // The dependencies of the outbound work of the knowledge federation: the loader that the server actor signs with, and the key of the signer of a task.
  #knowledgeDeps(config: ServerConfig, ctx: Context<void>, documentLoader: KnowledgeDeliveryDeps["documentLoader"]): KnowledgeDeliveryDeps {
    return {
      api: this.#api,
      documentLoader,
      origin: config.canonical_origin,
      isBlocked: (host: string) => this.isBlocked(host),
      isUnavailable: (host: string) => this.isUnavailable(host),
      now: () => this.#now() * 1000,
      signingKey: async (signer: string) => {
        // The first key pair is the RSA pair, for HTTP Signatures. The key ID is the ID of the key in the actor document.
        if (signer === SERVER_SIGNER) {
          const pairs = await this.#keyPairs(SERVER_ACTOR_ID);
          return pairs.length === 0 ? null : { privateKey: pairs[0].privateKey, keyId: new URL("#main-key", ctx.getActorUri(SERVER_ACTOR_ID)) };
        }
        if (signer.startsWith(ACCOUNT_SIGNER_PREFIX)) {
          // An account actor signs its Offer (unit KF4). Its keys are the ones of the account federation; Claire gives no keys for an account that is not an actor.
          const identifier = signer.slice(ACCOUNT_SIGNER_PREFIX.length);
          if (!PUBLIC_ID.test(identifier)) return null;
          const pairs = await this.#keyPairs(identifier);
          if (pairs.length === 0) return null;
          const actorKeys = await ctx.getActorKeyPairs(identifier);
          const keyId = actorKeys[0]?.keyId ?? new URL("#main-key", ctx.getActorUri(identifier));
          return { privateKey: pairs[0].privateKey, keyId };
        }
        if (!PUBLIC_ID.test(signer)) return null;
        const pairs = await this.#kbKeyPairs(signer);
        return pairs.length === 0 ? null : { privateKey: pairs[0].privateKey, keyId: new URL(`${config.canonical_origin}/ap/kb/${signer}#main-key`) };
      },
      sign: (request: Request, privateKey: CryptoKey, keyId: URL, spec?: HttpMessageSignaturesSpec) => signRequest(request, privateKey, keyId, { currentTime: instant(this.#now()), ...(spec === undefined ? {} : { spec }) }),
      kv: this.#kv,
      checkAddress: privateNetworkAddressCheck(() => this.privateNetworkPolicy(), { onBlockedSubdomain: (host, parentHost, context) => this.recordBlockedSubdomain(host, parentHost, context) }),
      // The POST of a delivery connects only to the address that it checked (DNS rebinding, KNOWLEDGE_FEDERATION.md Section 14.5).
      fetch: pinnedFetch(undefined, () => this.privateNetworkPolicy(), (host, parentHost, context) => this.recordBlockedSubdomain(host, parentHost, context)),
      onDelivery: (outcome, task) => {
        if (outcome.result === "delivered") this.#traffic.deliverySucceeded();
        else if (outcome.error === "delivery_timeout") this.#traffic.deliveryFailed("timeout");
        else if (outcome.error === "inbox_unreachable" || outcome.error === "recipient_unavailable") this.#traffic.deliveryFailed("other");
        else if (outcome.error !== null && outcome.error.startsWith("inbox_status_")) this.#traffic.deliveryFailed(Number(outcome.error.slice("inbox_status_".length)) >= 500 ? "http_5xx" : "http_4xx");
        if (task !== undefined) this.diagnostics.recordKnowledgeDelivery(outcome, task);
      },
    };
  }

  // Takes the outbound activities of the knowledge federation that are ready from Claire and delivers each one (unit KF3, knowledge.ts). Returns the number of tasks that Claire gave.
  async processKnowledgeOutbox(limit = KNOWLEDGE_OUTBOX_BATCH): Promise<number> {
    const config = await this.config();
    const ctx = (await this.#federationFor(config)).createContext(new URL(config.canonical_origin), undefined);
    return await processKnowledgeOutbox(this.#knowledgeDeps(config, ctx, await ctx.getDocumentLoader({ identifier: SERVER_ACTOR_ID })), this.knowledgeDeliveryCounters, limit);
  }

  // Takes the reads of documents of other servers for curations from Claire and does them with requests that the server actor signs (unit KF3). Returns the number of reads that Claire gave.
  async processKnowledgeRemoteReads(limit = KNOWLEDGE_READ_BATCH): Promise<number> {
    const config = await this.config();
    const ctx = (await this.#federationFor(config)).createContext(new URL(config.canonical_origin), undefined);
    return await processRemoteReads(this.#knowledgeDeps(config, ctx, await ctx.getDocumentLoader({ identifier: SERVER_ACTOR_ID })), this.knowledgeDeliveryCounters, limit);
  }

  // Takes the reads of known servers and of their /kb collections that are due from Claire, and does them with requests that the server actor signs (knowledge.ts). Returns the number of reads that Claire gave.
  async processKnowledgeReads(limit = KNOWLEDGE_READ_BATCH): Promise<number> {
    const config = await this.config();
    const ctx = (await this.#federationFor(config)).createContext(new URL(config.canonical_origin), undefined);
    const deps = { api: this.#api, documentLoader: await ctx.getDocumentLoader({ identifier: SERVER_ACTOR_ID }), origin: config.canonical_origin, isBlocked: (host: string) => this.isBlocked(host), now: () => this.#now() * 1000 };
    return await processKnowledgeReads(deps, this.knowledgeReadCounters, limit);
  }

  // The rules for other servers. The lists come from Claire and stay in memory until the entity tag in the config changes.
  async #serverRules(): Promise<{ etag: string; suspended: Set<string>; unavailable: Set<string>; purged: PurgedHost[]; privateAllowlist: PrivateAllowlistRule[] }> {
    const config = await this.config();
    if (this.#rules === null || this.#rules.etag !== config.server_rules_etag) {
      const rules = await this.#api.serverRules();
      this.#rules = { etag: config.server_rules_etag, suspended: new Set(rules.suspended), unavailable: new Set(rules.unavailable), purged: rules.purged, privateAllowlist: rules.private_allowlist };
    }
    return this.#rules;
  }

  // True when a blocked domain applies to the host: a domain with the rule `suspend` (contract 1.29). The rule applies to the domain and to its subdomains. An IP address has an exact comparison only.
  async isBlocked(host: string): Promise<boolean> {
    const { suspended } = await this.#serverRules();
    const name = host.toLowerCase().replace(/\.$/, "");
    if (suspended.has(name)) return true;
    if (IPV4.test(name) || name.includes(":")) return false;
    const labels = name.split(".");
    return labels.some((_label, index) => index > 0 && suspended.has(labels.slice(index).join(".")));
  }

  // True when the host gets no delivery (design Section 7.3): the comparison is exact, a subdomain is another server.
  async isUnavailable(host: string): Promise<boolean> {
    return (await this.#serverRules()).unavailable.has(host.toLowerCase().replace(/\.$/, ""));
  }

  // True when the inbox or the shared inbox of a recipient is on a host that gets no delivery.
  async #inboxUnavailable(recipient: Pick<Recipient, "inboxId" | "endpoints">): Promise<boolean> {
    for (const url of [recipient.inboxId, recipient.endpoints?.sharedInbox ?? null]) {
      const host = url !== null ? httpHostOf(url) : null;
      if (host !== null && await this.isUnavailable(host)) return true;
    }
    return false;
  }

  // All followers of an actor as delivery recipients, newest first. The public collection does not use this list.
  async followerRecipients(identifier: string, pageSize = FOLLOWERS_PAGE_SIZE): Promise<Recipient[]> {
    const recipients: Recipient[] = [];
    let maxId: string | undefined = undefined;
    for (;;) {
      const page = await this.#api.followers(identifier, { limit: pageSize, maxId });
      if (page === null) break;
      for (const item of page.items) {
        recipients.push({ id: new URL(item.actor_iri), inboxId: new URL(item.inbox_iri), endpoints: item.shared_inbox_iri === null ? null : { sharedInbox: new URL(item.shared_inbox_iri) } });
        this.diagnostics.noteSharedInbox(item.shared_inbox_iri);
      }
      if (page.next_max_id === null) break;
      maxId = page.next_max_id;
    }
    return recipients;
  }

  // The followers of an actor that can get a delivery: a follower with an actor, an inbox, or a shared inbox on a blocked domain is not in the list, and a follower with an inbox or a shared inbox on an unavailable host is not in the list. Such a follower stays a follower at Claire.
  async deliveryRecipients(identifier: string): Promise<Recipient[]> {
    const recipients: Recipient[] = [];
    for (const recipient of await this.followerRecipients(identifier)) {
      const hosts = [recipient.id, recipient.inboxId, recipient.endpoints?.sharedInbox ?? null].filter((url): url is URL => url !== null).map((url) => httpHostOf(url)).filter((host): host is string => host !== null);
      let blocked = false;
      for (const host of hosts) blocked ||= await this.isBlocked(host);
      if (!blocked && !(await this.#inboxUnavailable(recipient))) recipients.push(recipient);
    }
    return recipients;
  }

  // Takes the ready outbox tasks from Claire and gives each one to Fedify as an activity (design Section 9.3). Returns the number of tasks that Claire gave.
  // An error in one task does not stop the other tasks. A task without an acknowledgement comes again after its lease.
  async processOutboxTasks(limit = OUTBOX_TASK_BATCH): Promise<number> {
    const config = await this.config();
    const tasks = await this.#api.outboxTasks(limit);
    if (tasks.length === 0) return 0;
    const ctx = (await this.#federationFor(config)).createContext(new URL(config.canonical_origin), undefined);
    for (const task of tasks) {
      try {
        this.outboxCounters[await this.#handOff(ctx, task)] += 1;
      } catch (error) {
        this.outboxCounters.failed += 1;
        if (this.#queue === undefined && !(error instanceof InternalApiError)) {
          this.#traffic.deliveryFailed(deliveryFailureClass(error));
          this.diagnostics.outboxError(error, null);
        }
        logError(`outbox task ${task.id} (${task.kind}) failed: ${(error as Error).name}: ${(error as Error).message}`);
      }
    }
    return tasks.length;
  }

  async #handOff(ctx: Context<void>, task: OutboxTask): Promise<"handed_off" | "rejected"> {
    const reject = async (code: string): Promise<"rejected"> => {
      logWarn(`outbox task ${task.id} (${task.kind}) rejected: ${code}`);
      await this.#api.ackOutboxTask(task.id, "rejected", code);
      return "rejected";
    };
    const config = await this.config();
    if (task.actor_public_id.startsWith("kb:") && task.kind === "update_actor") {
      const kbNumber = task.actor_public_id.slice(3);
      const [kbDoc, delivery] = await Promise.all([this.#api.kbActor(kbNumber), this.#api.scribeDelivery(task.actor_public_id)]);
      if (kbDoc === null) return await reject("not_an_actor");
      const ownOrigin = new URL(config.canonical_origin).origin;
      const targets = (delivery?.followers ?? [])
        .filter((f) => delivery?.federation_scope !== "local_only" || new URL(f.actor_iri).origin === ownOrigin)
        .map((f) => ({ actorIri: f.actor_iri, inboxIri: f.shared_inbox_iri ?? f.inbox_iri }));
      const kbActorIri = `${config.canonical_origin}/ap/kb/${kbNumber}`;
      const docCtx = kbDoc["@context"];
      const extraCtx = Array.isArray(docCtx)
        ? docCtx.filter((entry) => entry !== AS2_CONTEXT)
        : (docCtx !== undefined && docCtx !== null && docCtx !== AS2_CONTEXT && (typeof docCtx === "object" || typeof docCtx === "string") ? [docCtx] : []);
      const updateDoc = {
        "@context": [AS2_CONTEXT, ...extraCtx],
        id: `${kbActorIri}#updates/${Math.round(task.created_at * 1000)}`,
        type: "Update",
        actor: kbActorIri,
        to: [PUBLIC_COLLECTION],
        cc: [`${kbActorIri}/followers`],
        object: { ...kbDoc, "claire:scribeFederationState": "terminated", updated: instant(this.#now()).toString() },
      };
      await this.#sendKbSignedDocument(config, ctx, kbNumber, updateDoc, targets);
      await this.#api.ackOutboxTask(task.id, "handed_off");
      return "handed_off";
    }
    const actorRecord = task.actor_public_id === SCRIPTORIUM_ACTOR_ID ? null : await this.#api.actor(task.actor_public_id);
    const agentRecord = actorRecord === null && task.actor_public_id !== SCRIPTORIUM_ACTOR_ID && PUBLIC_ID.test(task.actor_public_id)
      ? await this.#api.agentActor(task.actor_public_id)
      : null;
    if (task.actor_public_id === SCRIPTORIUM_ACTOR_ID || agentRecord !== null) {
      if (task.object_public_id === null) return await reject("no_object");
      const actorUri = ctx.getActorUri(task.actor_public_id);
      const followersUri = ctx.getFollowersUri(task.actor_public_id);
      const objectUri = ctx.getObjectUri(ASObject, { id: task.object_public_id });
      let activity: Activity;
      if (task.kind === "delete") {
        activity = new Delete({ id: new URL("#delete", objectUri), actor: actorUri, to: PUBLIC_COLLECTION, cc: followersUri, object: new Tombstone({ id: objectUri, formerType: Note }) });
      } else {
        const noteRes = await this.#api.note(task.object_public_id);
        if (noteRes === null) return await reject("object_not_found");
        if (noteRes.state === "gone") return await reject("object_gone");
        const rec = noteRes.record;
        const rawBuilt = buildNote(ctx, rec, knownMentions(rec), null);
        const built = await withNoteAttachmentMetadata(rawBuilt, rec.attachments, { contextLoader: ctx.contextLoader });
        const addressing = rec.visibility === "public"
          ? { to: PUBLIC_COLLECTION, cc: followersUri }
          : rec.visibility === "unlisted"
          ? { to: followersUri, cc: PUBLIC_COLLECTION }
          : rec.visibility === "followers"
          ? { to: followersUri }
          : rec.target_kb_iri !== null
          ? { tos: [new URL(rec.target_kb_iri)] }
          : { to: followersUri };
        activity = task.kind === "create"
          ? new Create({ id: new URL("#create", objectUri), actor: actorUri, object: built, published: instant(rec.published_at), ...addressing })
          : new Update({ id: new URL(`#updates/${Math.round(rec.updated_at * 1000)}`, objectUri), actor: actorUri, object: built, published: instant(rec.updated_at), ...addressing });
      }
      const delivery = await this.#api.scribeDelivery(task.object_public_id);
      if (delivery !== null && delivery.kind !== "not_scribe") {
        const ownOrigin = new URL(config.canonical_origin).origin;
        const recipients: Recipient[] = delivery.followers
          .filter((f) => delivery.federation_scope !== "local_only" || new URL(f.actor_iri).origin === ownOrigin)
          .map((f) => ({
            id: new URL(f.actor_iri),
            inboxId: new URL(f.inbox_iri),
            endpoints: f.shared_inbox_iri === null ? null : { sharedInbox: new URL(f.shared_inbox_iri) },
          }));
        if (recipients.length > 0) {
          await ctx.sendActivity({ identifier: task.actor_public_id }, recipients, activity, { preferSharedInbox: delivery.federation_scope !== "local_only", orderingKey: objectUri.href });
        }
      } else {
        await ctx.sendActivity({ identifier: task.actor_public_id }, "followers", activity, { preferSharedInbox: true, syncCollection: true, orderingKey: objectUri.href });
      }
      await this.#api.ackOutboxTask(task.id, "handed_off");
      return "handed_off";
    }
    const didKey = await this.#didKey(task.actor_public_id);
    const actor = actorRecord ? compatibleActorId(actorRecord, () => ctx.getActorUri(task.actor_public_id)) : ctx.getActorUri(task.actor_public_id);
    const followers = actorRecord ? compatibleActorSubId(actorRecord, "/followers", () => ctx.getFollowersUri(task.actor_public_id)) : ctx.getFollowersUri(task.actor_public_id);
    const audience = { actor, to: PUBLIC_COLLECTION, cc: followers };
    if (task.kind === "update_actor" || task.kind === "delete_actor" || task.kind === "move") {
      let activity: Activity;
      if (task.kind === "update_actor") {
        // The account is not an actor now (it is not active, or it is purged). Such an account sends nothing (design Section 8.1).
        if (actorRecord === null) return await reject("not_an_actor");
        // The ID has the time of the change, the same rule as for the Update of an object.
        const person = await buildPerson(ctx, actorRecord, didKey);
        activity = await signIfPortable(new Update({ id: new URL(`#updates/${Math.round(actorRecord.updated_at * 1000)}`, actor), object: person, ...audience }), didKey, ctx.contextLoader);
      } else if (task.kind === "move") {
        if (actorRecord === null) return await reject("not_an_actor");
        if (actorRecord.moved_to === null) return await reject("no_object");
        let target: URL;
        try {
          target = new URL(actorRecord.moved_to);
        } catch {
          return await reject("no_object");
        }
        if (!isSupportedApUrl(target) || samePortableOrHttpId(target, actor)) return await reject("no_object");
        const targetHost = httpHostOf(target);
        if (targetHost !== null && await this.isBlocked(targetHost)) return await reject("blocked_domain");
        activity = await signIfPortable(new Move({ id: new URL(`#moves/${Math.round(actorRecord.updated_at * 1000)}`, actor), object: actor, target, ...audience }), didKey, ctx.contextLoader);
      } else {
        // Claire gives the keys of a purged actor only for this task. Without a key no remote server has a key to verify with, and nothing can be sent.
        const keyForPurge = actorRecord === null ? null : didKey;
        if ((await ctx.getActorKeyPairs(task.actor_public_id)).length === 0 && keyForPurge === null) return await reject("no_actor_key");
        activity = await signIfPortable(new Delete({ id: new URL("#delete", actor), object: actor, ...audience }), keyForPurge, ctx.contextLoader);
      }
      await ctx.sendActivity({ identifier: task.actor_public_id }, "followers", activity, { preferSharedInbox: true, syncCollection: true, orderingKey: actor.href });
      // After this acknowledgement of a delete_actor task, Claire deletes the followers and the keys of the actor.
      await this.#api.ackOutboxTask(task.id, "handed_off");
      if (task.kind === "delete_actor") this.#keys.delete(task.actor_public_id);
      return "handed_off";
    }
    if (task.object_public_id === null) return await reject("no_object");
    let objectUri = compatibleObjectId(actorRecord?.portable_did ?? null, null, task.object_public_id, actorRecord?.gateways ?? [], () => ctx.getObjectUri(ASObject, { id: task.object_public_id! }));
    let activity: Activity;
    if (task.kind === "delete") {
      const tombstone = await signIfPortable(new Tombstone({ id: objectUri, formerType: Article }), didKey, ctx.contextLoader);
      activity = await signIfPortable(new Delete({ id: new URL("#delete", objectUri), object: tombstone, ...audience }), didKey, ctx.contextLoader);
    } else {
      const result = await this.#api.object(task.object_public_id);
      if (result === null) return await reject("object_not_found");
      if (result.state === "gone") return await reject("object_gone");
      const record = result.record;
      if (record.actor_public_id !== task.actor_public_id) return await reject("actor_mismatch");
      objectUri = articleUri(ctx, record, actorRecord);
      const article = await signIfPortable(buildArticle(ctx, record, actorRecord, didKey !== null), didKey, ctx.contextLoader);
      // The ID of an Update has the time of the change: each change is one activity, and a second handoff of the same change is the same activity.
      const raw = task.kind === "create" ? new Create({ id: new URL("#create", objectUri), object: article, published: instant(record.published_at), ...audience }) : new Update({ id: new URL(`#updates/${Math.round(record.updated_at * 1000)}`, objectUri), object: article, published: instant(record.updated_at), ...audience });
      activity = await signIfPortable(raw, didKey, ctx.contextLoader);
    }
    // The ordering key keeps the Create, the Update, and the Delete of one object in sequence for each remote server.
    await ctx.sendActivity({ identifier: task.actor_public_id }, "followers", activity, { preferSharedInbox: true, syncCollection: true, orderingKey: objectUri.href });
    await this.#api.ackOutboxTask(task.id, "handed_off");
    return "handed_off";
  }

  // Takes the ready client tasks from Claire (contract 1.3) and gives each one to Fedify. Returns the number of tasks that Claire gave.
  async processClientTasks(limit = OUTBOX_TASK_BATCH): Promise<number> {
    const config = await this.config();
    const tasks = await this.#api.clientTasks(limit);
    if (tasks.length === 0) return 0;
    const ctx = (await this.#federationFor(config)).createContext(new URL(config.canonical_origin), undefined);
    for (const task of tasks) {
      try {
        this.outboxCounters[await this.#handOffClient(ctx, task)] += 1;
      } catch (error) {
        this.outboxCounters.failed += 1;
        if (this.#queue === undefined && !(error instanceof InternalApiError)) {
          this.#traffic.deliveryFailed(deliveryFailureClass(error));
          this.diagnostics.outboxError(error, null);
        }
        logError(`client task ${task.id} (${task.kind}) failed: ${(error as Error).name}: ${(error as Error).message}`);
      }
    }
    return tasks.length;
  }

  // Takes the ready tasks of the outbound interactions from Claire (contract 1.6, unit FP4-9) and gives each one to Fedify (notes.ts). Returns the number of tasks that Claire gave.
  async processInteractionTasks(limit = OUTBOX_TASK_BATCH): Promise<number> {
    const config = await this.config();
    const tasks = await this.#api.interactionTasks(limit);
    if (tasks.length === 0) return 0;
    const ctx = (await this.#federationFor(config)).createContext(new URL(config.canonical_origin), undefined);
    const deps = { api: this.#api, didKey: (identifier: string) => this.#didKey(identifier), isBlocked: (host: string) => this.isBlocked(host), isUnavailable: (host: string) => this.isUnavailable(host), deliveryRecipients: (identifier: string) => this.deliveryRecipients(identifier) };
    for (const task of tasks) {
      try {
        this.outboxCounters[await handOffInteraction(deps, ctx, task)] += 1;
      } catch (error) {
        this.outboxCounters.failed += 1;
        if (this.#queue === undefined && !(error instanceof InternalApiError)) {
          this.#traffic.deliveryFailed(deliveryFailureClass(error));
          this.diagnostics.outboxError(error, null);
        }
        logError(`interaction task ${task.id} (${task.kind}) failed: ${(error as Error).name}: ${(error as Error).message}`);
      }
    }
    return tasks.length;
  }

  async #handOffClient(ctx: Context<void>, task: ClientTask): Promise<"handed_off" | "rejected"> {
    const reject = async (code: string): Promise<"rejected"> => {
      logWarn(`client task ${task.id} (${task.kind}) rejected: ${code}`);
      await this.#api.ackClientTask(task.id, "rejected", code);
      return "rejected";
    };
    const sender = { identifier: task.actor_public_id };
    const actorRecord = await this.#api.actor(task.actor_public_id);
    const didKey = actorRecord?.portable_did ? await this.#didKey(task.actor_public_id) : null;
    const actorUri = actorRecord ? compatibleActorId(actorRecord, () => ctx.getActorUri(task.actor_public_id)) : ctx.getActorUri(task.actor_public_id);
    // A server that gets no delivery (design Section 7.3, decision A8) or a blocked domain is rejected before any lookup.
    const targetHost = actorAddressHost(task.target);
    if (targetHost !== null && await this.isBlocked(targetHost)) return await reject("blocked_domain");
    if (targetHost !== null && await this.isUnavailable(targetHost)) return await reject(SERVER_UNAVAILABLE);
    // The remote actor: a handle goes through WebFinger, an IRI is fetched. The fetch is signed with the key of the actor (servers with authorized fetch).
    let remote: unknown = null;
    try {
      remote = await ctx.lookupObject(task.target, { documentLoader: await ctx.getDocumentLoader(sender) });
    } catch {
      remote = null;
    }
    if (!isActor(remote) || remote.id === null || remote.inboxId === null) return await reject("actor_not_found");
    const hosts = [remote.id, remote.inboxId, remote.endpoints?.sharedInbox ?? null].filter((url): url is URL => url !== null).map((url) => httpHostOf(url)).filter((host): host is string => host !== null);
    for (const host of hosts) if (await this.isBlocked(host)) return await reject("blocked_domain");
    if (await this.#inboxUnavailable(remote)) return await reject(SERVER_UNAVAILABLE);
    const resolveActor = async (): Promise<ResolvedActor | null> => {
      const summary = await actorSummary(remote, ctx.contextLoader);
      if (summary === null || summary.type === null) return null;
      return {
        iri: summary.iri,
        type: summary.type,
        inbox: remote.inboxId!.href,
        shared_inbox: remote.endpoints?.sharedInbox?.href ?? null,
        name: summary.name,
        handle: summary.handle,
        url: summary.url,
        icon: summary.icon,
        image: summary.image,
        locked: summary.locked,
        indexable: summary.indexable,
      };
    };
    if (task.kind === "follow") {
      if (task.following_id === null) return await reject("no_following_id");
      const resolved = await resolveActor();
      if (resolved === null) return await reject("unsupported_actor_type");
      const follow = await signIfPortable(new Follow({ id: new URL(`#follows/${task.following_id}`, actorUri), actor: actorUri, object: remote.id }), didKey, ctx.contextLoader);
      // Persist actor_iri and check already_following/blocked_domain in Claire before sending so an immediate remote Accept cannot race ahead of ackClientTask.
      const ackStatus = await this.#api.ackClientTask(task.id, "handed_off", null, resolved);
      if (ackStatus !== "handed_off") return "rejected";
      await ctx.sendActivity(sender, remote, follow);
      return "handed_off";
    }
    if (task.kind === "block") {
      const resolved = await resolveActor();
      if (resolved === null) return await reject("unsupported_actor_type");
      const blockId = new URL(task.following_id === null ? `#client-tasks/${task.id}/block` : `#blocks/${task.following_id}`, actorUri);
      const block = await signIfPortable(new Block({ id: blockId, actor: actorUri, to: remote.id, object: remote.id }), didKey, ctx.contextLoader);
      const ackStatus = await this.#api.ackClientTask(task.id, "handed_off", null, resolved);
      if (ackStatus !== "handed_off") return "rejected";
      await ctx.sendActivity(sender, remote, block);
      return "handed_off";
    }
    let activity: Activity;
    if (task.kind === "undo_follow") {
      // The ID of the Follow is the one that the follow task sent. A follow without a number (none today) gets an ID from the task.
      const followId = new URL(task.following_id === null ? `#client-tasks/${task.id}/follow` : `#follows/${task.following_id}`, actorUri);
      const follow = await signIfPortable(new Follow({ id: followId, actor: actorUri, object: remote.id }), didKey, ctx.contextLoader);
      activity = await signIfPortable(new Undo({ id: new URL(`${followId.hash}/undo`, actorUri), actor: actorUri, object: follow }), didKey, ctx.contextLoader);
    } else if (task.kind === "unblock") {
      const blockId = new URL(task.following_id === null ? `#client-tasks/${task.id}/block` : `#blocks/${task.following_id}`, actorUri);
      const block = await signIfPortable(new Block({ id: blockId, actor: actorUri, object: remote.id }), didKey, ctx.contextLoader);
      activity = await signIfPortable(new Undo({ id: new URL(`${blockId.hash}/undo`, actorUri), actor: actorUri, to: remote.id, object: block }), didKey, ctx.contextLoader);
    } else if (task.kind === "flag") {
      const objectUrls: URL[] = [];
      const seen = new Set<string>();
      for (const raw of task.object_iris) {
        if (!URL.canParse(raw)) continue;
        const parsed = new URL(raw);
        if (!isSupportedApUrl(parsed) || seen.has(parsed.href)) continue;
        seen.add(parsed.href);
        objectUrls.push(parsed);
      }
      if (objectUrls.length === 0) objectUrls.push(remote.id);
      const flagId = new URL(task.following_id === null ? `#flags/${task.id}` : `#flags/${task.following_id}`, actorUri);
      const trimmed = task.content?.trim() ?? "";
      activity = await signIfPortable(new Flag({ id: flagId, actor: actorUri, to: remote.id, objects: objectUrls, ...(trimmed !== "" ? { content: trimmed.slice(0, 4096) } : {}) }), didKey, ctx.contextLoader);
    } else if (task.kind === "vote") {
      const rawPoll = task.object_iris[0] ?? "";
      const pollUrl = URL.canParse(rawPoll) ? new URL(rawPoll) : null;
      const optionName = task.content?.trim().slice(0, 512) ?? "";
      if (pollUrl === null || !isSupportedApUrl(pollUrl) || !optionName) {
        return await reject("invalid_vote");
      }
      const pollHost = httpHostOf(pollUrl);
      if (pollHost !== null && await this.isBlocked(pollHost)) return await reject("blocked_domain");
      const published = instant(this.#now());
      const voteNote = await signIfPortable(new Note({ id: new URL(`#votes/${task.id}`, actorUri), attribution: actorUri, to: remote.id, name: optionName, replyTarget: pollUrl, published }), didKey, ctx.contextLoader);
      activity = await signIfPortable(new Create({ id: new URL(`#votes/${task.id}/create`, actorUri), actor: actorUri, to: remote.id, object: voteNote, published }), didKey, ctx.contextLoader);
    } else {
      // reject_follow: the owner removed the follower. The Follow of the remote actor is described by its actor and object.
      activity = await signIfPortable(new Reject({ id: new URL(`#rejects/client-tasks/${task.id}`, actorUri), actor: actorUri, object: new Follow({ actor: remote.id, object: actorUri }) }), didKey, ctx.contextLoader);
    }
    await ctx.sendActivity(sender, remote, activity, task.kind === "vote" ? { preferSharedInbox: false } : undefined);
    await this.#api.ackClientTask(task.id, "handed_off");
    return "handed_off";
  }

  // Takes the ready thread fetch tasks from Claire (contract 1.5, unit FP4-6) and gives the fetched objects to Claire. Returns the number of tasks that Claire gave. The work is in context.ts.
  async processContextTasks(limit = CONTEXT_TASK_BATCH): Promise<number> {
    const config = await this.config();
    const ctx = (await this.#federationFor(config)).createContext(new URL(config.canonical_origin), undefined);
    return await processContextTasks({ api: this.#api, ctx, origin: config.canonical_origin, isBlocked: (host) => this.isBlocked(host), counters: this.outboxCounters }, limit);
  }

  // Takes the fetches of opinions that wait from Claire and does them with requests that the server actor signs (contract 1.23, opinions.ts). Returns the number of fetches that Claire gave.
  async processOpinionTasks(limit = OPINION_TASK_BATCH): Promise<number> {
    const config = await this.config();
    const ctx = (await this.#federationFor(config)).createContext(new URL(config.canonical_origin), undefined);
    return await processOpinionTasks({ api: this.#api, ctx, origin: config.canonical_origin, isBlocked: (host) => this.isBlocked(host), counters: this.outboxCounters }, limit);
  }

  // Takes the fills of recent posts after a follow that wait from Claire and does them with requests that the key of each account signs (contract 1.24, fills.ts). Returns the number of fills that Claire gave.
  async processFillTasks(limit = FILL_TASK_BATCH): Promise<number> {
    const config = await this.config();
    const ctx = (await this.#federationFor(config)).createContext(new URL(config.canonical_origin), undefined);
    return await processFillTasks({ api: this.#api, ctx, origin: config.canonical_origin, isBlocked: (host) => this.isBlocked(host), counters: this.outboxCounters }, limit);
  }

  async #ownsObjectIri(url: URL, origin: string): Promise<boolean> {
    if (url.href.startsWith(`${origin}/`)) return true;
    const did = portableDidOf(url);
    if (did === null) return false;
    const path = parseGatewayPath(url.pathname)?.path ?? (url.pathname || "/");
    return (await this.#api.portable(did, path)) !== null;
  }

  // One verified inbound activity: makes the event, gets the decision of Claire, and sends the reply (design Section 6.3).
  // An error from the internal API or from the fetch of the remote actor goes to Fedify, and the inbox queue tries again.
  async #onActivity(ctx: InboxContext<void>, activity: Activity): Promise<void> {
    const type = getTypeId(activity).hash.slice(1) || getTypeId(activity).href;
    // The diagnostic record of each result that is not `accepted` (contract 1.26).
    const actorHostOf = activity.actorId !== null ? httpHostOf(activity.actorId) : null;
    const decide = (decision: InboundDecisionRecord["decision"], reason: string | null) => this.#recordDecision({ host: actorHostOf, inbox: ctx.recipient === null ? "shared" : "personal", type, decision, reason, recipient: ctx.recipient !== null && (ctx.recipient === SCRIPTORIUM_ACTOR_ID || PUBLIC_ID.test(ctx.recipient)) ? ctx.recipient : null }, activity.objectId?.href ?? null);
    const drop = (why: string) => {
      this.counters.dropped += 1;
      logWarn(`inbox activity ${type} dropped: ${why}`);
      decide("dropped", why);
    };
    if (activity.id === null || activity.actorId === null) return drop("no activity ID or no actor");
    // Fedify verified the activity before this listener.
    const config = await this.config();
    if (actorHostOf !== null) {
      this.#traffic.inboundVerified(actorHostOf, new URL(config.canonical_origin).hostname);
      if (await this.isBlocked(actorHostOf)) {
        this.counters.blocked += 1;
        decide("blocked", "blocked_domain");
        return;
      }
    }

    const actor = await activity.getActor({ ...ctx, suppressError: true });
    if (actor === null || actor.id === null || !samePortableOrHttpId(actor.id, activity.actorId) || actor.inboxId === null) return drop("the actor document has no inbox");
    const gwHost = actor.gateway ? httpHostOf(actor.gateway) : null;
    if (gwHost !== null && await this.isBlocked(gwHost)) {
      this.counters.blocked += 1;
      decide("blocked", "blocked_domain");
      return;
    }
    const document = await activity.toJsonLd({ contextLoader: ctx.contextLoader }) as Record<string, unknown>;
    let objectType: string | null = null;
    let objectIri = activity.objectId?.href ?? null;
    if (activity instanceof Undo) {
      // Check the embedded activity first because Fedify dereferences portable fragment IDs to the fragmentless actor document.
      const embedded = await parseEmbeddedActivityObject(document, ctx.contextLoader);
      const undone = embedded instanceof Activity ? embedded : await activity.getObject({ ...ctx, suppressError: true });
      if (undone instanceof Activity) {
        const undoneType = getTypeId(undone);
        objectType = undoneType.hash.slice(1) || undoneType.href;
        objectIri = undone.objectId?.href ?? null;
      }
    }
    const recipient = ctx.recipient !== null && (ctx.recipient === SCRIPTORIUM_ACTOR_ID || PUBLIC_ID.test(ctx.recipient)) ? ctx.recipient : null;
    const summary = await actorSummary(actor, ctx.contextLoader);
    const profile: ActorProfileSummary | null = summary === null ? null : {
      handle: summary.handle,
      name: summary.name,
      actor_type: summary.type,
      url: summary.url,
      icon: summary.icon,
      image: summary.image,
      locked: summary.locked,
      indexable: summary.indexable,
      gateways: summary.gateways,
    };
    const remote: InboxActor = { iri: actor.id.href, inbox: actor.inboxId.href, shared_inbox: actor.endpoints?.sharedInbox?.href ?? null, profile };
    this.diagnostics.noteSharedInbox(remote.shared_inbox);
    // Fedify verified the activity with one of the mechanisms that the activity has. The value names the strongest one that is present.
    const verifiedBy = "proof" in document ? "object-integrity-proof" : "signature" in document ? "ld-signature" : "http-signature";
    // Quotes (unit FP4-9Q): a QuoteRequest for an object of this server, and the answer to the quote request of an own note. Claire applies the quote policy and checks the authorization.
    const quote = await quoteEventOf(activity, config.canonical_origin, { event_id: activity.id.href, recipient_public_id: recipient, actor: remote, verified_by: verifiedBy }, { documentLoader: ctx.documentLoader, contextLoader: ctx.contextLoader, ownsTarget: (url) => this.#ownsObjectIri(url, config.canonical_origin) });
    if (quote !== null) {
      const result = await this.#api.quoteEvent(quote);
      this.counters[result.decision] += 1;
      if (result.decision !== "accepted") {
        logWarn(`inbox activity ${type} ${result.decision}: ${result.reason}`);
        decide(result.decision, result.reason);
      }
      return;
    }
    let targetIri = activity instanceof Add || activity instanceof Remove ? activity.targetId?.href ?? null : null;
    let voteOption: string | null = null;
    if (activity instanceof Move) {
      if (activity.objectId === null || activity.targetId === null) return drop("move missing object or target");
      if (!samePortableOrHttpId(activity.objectId, actor.id)) return drop("move object does not match actor");
      if (!isSupportedApUrl(activity.targetId) || samePortableOrHttpId(activity.targetId, actor.id)) return drop("invalid move target");
      const targetHost = httpHostOf(activity.targetId);
      if (targetHost !== null && await this.isBlocked(targetHost)) {
        this.counters.blocked += 1;
        decide("blocked", "blocked_domain");
        return;
      }
      const targetActor = await activity.getTarget({ ...ctx, suppressError: true });
      if (targetActor === null || !isActor(targetActor) || targetActor.id === null || !samePortableOrHttpId(targetActor.id, activity.targetId) || targetActor.inboxId === null) {
        return drop("move target is not a valid actor");
      }
      const targetGwHost = targetActor.gateway ? httpHostOf(targetActor.gateway) : null;
      if (targetGwHost !== null && await this.isBlocked(targetGwHost)) {
        this.counters.blocked += 1;
        decide("blocked", "blocked_domain");
        return;
      }
      if (!targetActor.aliasIds.some((alias) => samePortableOrHttpId(alias, activity.objectId!))) {
        return drop("move target alsoKnownAs does not include object");
      }
      objectType = null;
      objectIri = actor.id.href;
      targetIri = targetActor.id.href;
    } else {
      const pollVote = activity instanceof Create ? await this.#pollVoteInfo(ctx, activity, actor) : null;
      if (pollVote !== null) {
        if (pollVote.blockedHost !== null) {
          this.counters.blocked += 1;
          decide("blocked", "blocked_object_domain");
          return;
        }
        objectType = "Note";
        objectIri = pollVote.voteIri;
        targetIri = pollVote.pollIri;
        voteOption = pollVote.voteOption;
      } else {
        const timeline = await this.#timelineEvent(ctx, activity, actor, objectType, objectIri, { event_id: activity.id.href, recipient_public_id: recipient, actor: remote, verified_by: verifiedBy }, document);
        if (timeline === "dropped") return;
        if (timeline !== null) {
          const result = await this.#api.timelineEvent(timeline);
          this.counters[result.decision] += 1;
          if (result.decision !== "accepted") {
            logWarn(`inbox activity ${type} ${result.decision}: ${result.reason}`);
            decide(result.decision, result.reason);
            if (result.reason === "scribe_external_disabled" || result.reason === "scribe_terminated") {
              this.#scribeDeniedByEventId.set(activity.id.href, result.reason);
            }
          }
          for (const notice of result.notices) await this.#sendNotice(ctx, actor, timeline.object_iri, notice);
          if (activity instanceof Create && result.forward_actor_public_ids.length > 0) {
            await this.#forwardReply(ctx, timeline, result.forward_actor_public_ids);
          }
          return;
        }
      }
    }
    const objectIris = activity instanceof Flag ? activity.objectIds.map((id) => id.href).slice(0, 32) : [];
    const reportContent = activity instanceof Flag ? (activity.content?.toString().trim().slice(0, 4096) || null) : null;
    const event: InboxEvent = { event_id: activity.id.href, type, object_type: objectType, recipient_public_id: recipient, actor: remote, object_iri: objectIri, target_iri: targetIri, object_iris: objectIris, report_content: reportContent, vote_option: voteOption, verified_by: verifiedBy };
    const decision: InboxDecision = await this.#api.inboxEvent(event);
    this.counters[decision.decision] += 1;
    if (decision.decision !== "accepted") {
      logWarn(`inbox activity ${type} ${decision.decision}: ${decision.reason}`);
      decide(decision.decision, decision.reason);
      if (decision.reason === "scribe_external_disabled" || decision.reason === "scribe_terminated") {
        this.#scribeDeniedByEventId.set(activity.id.href, decision.reason);
      }
    }
    if (!(activity instanceof Follow)) return;

    const kbMatch = activity.objectId !== null ? KB_ACTOR_PATH.exec(activity.objectId.pathname) : null;
    if (kbMatch !== null && decision.decision === "accepted" && decision.reply === "accept" && actor.inboxId !== null) {
      const kbNumber = kbMatch[1];
      const digest = new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(event.event_id)));
      const acceptId = `${config.canonical_origin}/ap/kb/${kbNumber}#accepts/${[...digest.slice(0, 16)].map((b) => b.toString(16).padStart(2, "0")).join("")}`;
      await this.#sendKbSignedDocument(config, ctx, kbNumber, {
        "@context": AS2_CONTEXT,
        id: acceptId,
        type: "Accept",
        actor: `${config.canonical_origin}/ap/kb/${kbNumber}`,
        object: event.event_id,
      }, [{ actorIri: actor.id.href, inboxIri: actor.inboxId.href }]);
      return;
    }

    let followedId: string | null = null;
    const parsedFollowed = ctx.parseUri(activity.objectId, { portable: true });
    if (parsedFollowed?.type === "actor" && (parsedFollowed.identifier === SCRIPTORIUM_ACTOR_ID || PUBLIC_ID.test(parsedFollowed.identifier))) {
      followedId = parsedFollowed.identifier;
    } else if (activity.objectId !== null) {
      const gateway = parseGatewayPath(activity.objectId.pathname);
      if (gateway !== null) {
        const resolved = await this.#api.portable(gateway.did, gateway.path);
        if (resolved?.state === "found" && resolved.kind === "actor" && PUBLIC_ID.test(resolved.public_id)) {
          followedId = resolved.public_id;
        }
      }
    }
    if (followedId === null) return;
    const sender = { identifier: followedId };
    const actorRecord = followedId === SCRIPTORIUM_ACTOR_ID ? null : await this.#api.actor(followedId);
    const didKey = actorRecord?.portable_did ? await this.#didKey(followedId) : null;
    const localActorUri = actorRecord ? compatibleActorId(actorRecord, () => ctx.getActorUri(followedId!)) : ctx.getActorUri(followedId);
    // Reference portable Follow activities by IRI only because an embedded map with a portable ID without its remote proof fails compound verification.
    const followPortable = activity.id !== null && (portableDidOf(activity.id) !== null || (activity.actorId !== null && portableDidOf(activity.actorId) !== null));
    const followObject = followPortable ? activity.id! : new Follow({ id: activity.id, actor: activity.actorId, object: activity.objectId });
    const replyId = async (kind: string) => {
      const digest = new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(event.event_id)));
      return new URL(`#${kind}/${[...digest.slice(0, 16)].map((b) => b.toString(16).padStart(2, "0")).join("")}`, localActorUri);
    };
    if (decision.decision === "accepted" && decision.reply === "accept") {
      const accept = await signIfPortable(new Accept({ id: await replyId("accepts"), actor: localActorUri, object: followObject }), didKey, ctx.contextLoader);
      await ctx.sendActivity(sender, actor, accept);
      return;
    }
    // A Reject needs the key of the actor that was followed. An account that is not an actor has no key, so it sends no reply. A blocked domain and an address that is not permitted get no delivery.
    if (decision.decision === "rejected" && decision.reason === "recipient_mismatch" && ((await ctx.getActorKeyPairs(followedId)).length > 0 || didKey !== null)) {
      const reject = await signIfPortable(new Reject({ id: await replyId("rejects"), actor: localActorUri, object: followObject }), didKey, ctx.contextLoader);
      await ctx.sendActivity(sender, actor, reject);
    }
  }

  // Detects inbound Create(Note) poll votes targeting a local Question so they route to /inbox-events cleanly.
  async #pollVoteInfo(ctx: InboxContext<void>, activity: Create, actor: Actor): Promise<{ voteOption: string; pollIri: string; voteIri: string | null; blockedHost: string | null } | null> {
    const origin = (await this.config()).canonical_origin;
    const obj = await activity.getObject({ documentLoader: noFetch, contextLoader: ctx.contextLoader, suppressError: true });
    if (!(obj instanceof Note) || obj.attributionId === null || actor.id === null || !samePortableOrHttpId(obj.attributionId, actor.id)) return null;
    const replyTarget = obj.replyTargetId;
    if (replyTarget === null || !(await this.#ownsObjectIri(replyTarget, origin))) return null;
    const optionName = obj.name?.toString().trim() ?? "";
    const contentText = obj.content?.toString().trim() ?? "";
    if (!optionName || contentText !== "") return null;
    const objHost = obj.id !== null ? httpHostOf(obj.id) : null;
    const blockedHost = objHost !== null && await this.isBlocked(objHost) ? objHost : null;
    return { voteOption: optionName.slice(0, 512), pollIri: replyTarget.href, voteIri: obj.id?.href ?? null, blockedHost };
  }

  // Sends one automatic notice for a non-public message (design Section 6.2 rule 4, unit FP4-8): a Note of the account to the sender only, with inReplyTo = the object and a Mention of the sender. The Note is not public and not in the outbox collection.
  // The ID has a digest of the object ID: a second run of the same inbox activity makes the same Note. Claire finds a reply to a notice by the fragment #auto-replies/ and sends no notice for it.
  async #sendNotice(ctx: Context<void>, sender: Actor, objectIri: string, notice: TimelineNotice): Promise<void> {
    if (sender.id === null || !PUBLIC_ID.test(notice.actor_public_id)) return;
    const [pairs, didKey, actorRecord] = await Promise.all([ctx.getActorKeyPairs(notice.actor_public_id), this.#didKey(notice.actor_public_id), this.#api.actor(notice.actor_public_id)]);
    if (pairs.length === 0 && didKey === null) return;
    const actorUri = actorRecord ? compatibleActorId(actorRecord, () => ctx.getActorUri(notice.actor_public_id)) : ctx.getActorUri(notice.actor_public_id);
    const digest = new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(objectIri)));
    const noteId = new URL(`#auto-replies/${[...digest.slice(0, 16)].map((b) => b.toString(16).padStart(2, "0")).join("")}`, actorUri);
    const published = instant(this.#now());
    const note = await signIfPortable(new Note({
      id: noteId,
      attribution: actorUri,
      to: sender.id,
      replyTarget: new URL(objectIri),
      contents: [notice.content, new LanguageString(notice.content, notice.language)],
      tags: [new Mention({ href: sender.id, name: actorProfile(sender)?.handle ?? sender.id.href })],
      published,
    }), didKey, ctx.contextLoader);
    const create = await signIfPortable(new Create({ id: new URL(`${noteId.hash}/create`, actorUri), actor: actorUri, to: sender.id, object: note, published }), didKey, ctx.contextLoader);
    await ctx.sendActivity({ identifier: notice.actor_public_id }, sender, create);
  }

  // Forward a verified reply Create to local target actors' followers when the activity carries a signature or proof (FN7c). Only forward when both reply and parent are publicly fetchable ("public" or "unlisted").
  async #forwardReply(ctx: InboxContext<void>, timeline: TimelineEvent, forwardActorPublicIds: string[]): Promise<void> {
    if (timeline.public !== true || !timeline.object || !isPubliclyFetchableVisibility(timeline.object.visibility)) return;
    if (timeline.parents.length > 0 && !isPubliclyFetchableVisibility(timeline.parents[0].visibility)) return;
    const origin = (await this.config()).canonical_origin;
    if (timeline.in_reply_to !== null && URL.canParse(timeline.in_reply_to)) {
      const parentUrl = new URL(timeline.in_reply_to);
      if (await this.#ownsObjectIri(parentUrl, origin)) {
        const innerPath = parseGatewayPath(parentUrl.pathname)?.path ?? parentUrl.pathname;
        const match = OBJECT_PATH.exec(innerPath);
        if (match !== null) {
          const parentNote = await this.#api.note(match[1]);
          if (parentNote?.state === "found" && !isPubliclyFetchableVisibility(parentNote.record.visibility)) return;
        }
      }
    }
    const senderUrl = new URL(timeline.actor.iri);
    const excludeBaseUris = !haveSameAuthority(senderUrl, new URL(origin)) ? [senderUrl] : [];
    const seen = new Set<string>();
    for (const forwarderId of forwardActorPublicIds) {
      if (!PUBLIC_ID.test(forwarderId) || seen.has(forwarderId)) continue;
      seen.add(forwarderId);
      if ((await ctx.getActorKeyPairs(forwarderId)).length === 0) continue;
      await ctx.forwardActivity({ identifier: forwarderId }, "followers", {
        skipIfUnsigned: true,
        preferSharedInbox: true,
        excludeBaseUris,
        orderingKey: timeline.object_iri,
      });
    }
  }

  // The timeline event of an activity (unit FP4-4), null when the activity is not for the timelines (then it goes to Claire as an inbox event), or "dropped" when the object cannot have a normal form.
  // Create, Update, and Announce of a post; Delete of an object that is not the actor; Undo(Announce).
  async #timelineEvent(ctx: InboxContext<void>, activity: Activity, actor: Actor, undoneType: string | null, objectIri: string | null, base: Pick<TimelineEvent, "event_id" | "recipient_public_id" | "actor" | "verified_by">, activityDocument?: Record<string, unknown>): Promise<TimelineEvent | "dropped" | null> {
    if (objectIri === null || objectIri === base.actor.iri) return null;
    const origin = (await this.config()).canonical_origin;
    // An Announce of an object of this server and its Undo are reactions (unit FP4-8): they stay inbox events, and Claire counts them.
    const parsedObjectIri = URL.canParse(objectIri) ? new URL(objectIri) : null;
    const ownObject = parsedObjectIri !== null && await this.#ownsObjectIri(parsedObjectIri, origin);
    const remoteType = actorType(actor);
    const ctxRelayedByKb = this.#relayedKbByCtx.get(ctx) ?? null;
    const without = (type: TimelineEvent["type"], isPublicObject: boolean | null): TimelineEvent => ({ event_id: base.event_id, type, recipient_public_id: base.recipient_public_id, actor: base.actor, announced_by: null, object_iri: objectIri, public: isPublicObject, object: null, parents: [], actor_type: remoteType, mentioned: [], in_reply_to: null, verified_by: base.verified_by, relayed_by_kb_iri: ctxRelayedByKb });
    if (activity instanceof Undo) return undoneType === "Announce" && !ownObject ? without("Undo", null) : null;
    if (activity instanceof Delete) return without("Delete", null);
    const type = activity instanceof Create ? "Create" : activity instanceof Update ? "Update" : activity instanceof Announce ? "Announce" : null;
    if (type === null || (type === "Announce" && ownObject)) return null;
    // The diagnostic record of a drop (contract 1.26).
    const actorUrl = new URL(base.actor.iri);
    const decide = (decision: "dropped" | "blocked", reason: string) => this.#recordDecision({ host: httpHostOf(actorUrl), inbox: ctx.recipient === null ? "shared" : "personal", type, decision, reason, recipient: base.recipient_public_id }, objectIri);
    const drop = (why: string): "dropped" => {
      this.counters.dropped += 1;
      logWarn(`inbox activity ${type} dropped: ${why}`);
      decide("dropped", why);
      return "dropped";
    };
    // An Update changes only an item that exists, and its object is in the activity. A Create or an Announce can need fetches: Claire says first if an account follows the actor (RS2, RS4).
    const interest = type === "Update" ? null : await this.#api.timelineInterest(base.actor.iri);
    const followed = interest === null || interest.followed;
    // An actor that no account follows gets no fetch. Its Create can still be for an account (a mention or a reply to an own object, Section 6.6 rule 1): only the object in the activity is read.
    if (!followed && type !== "Create") return null;
    const capture = followed ? captureFetchedDocuments(ctx.documentLoader) : null;
    const load: LoadOptions & { suppressError: true } = { documentLoader: capture ? capture.documentLoader : noFetch, contextLoader: ctx.contextLoader, verifyPortableObject: ctx.verifyPortableObject?.bind(ctx), isBlocked: (host) => this.isBlocked(host), suppressError: true };
    let object = await activity.getObject(load);
    // An embedded portable object in a verified Create cannot be dereferenced via noFetch when the author is unfollowed; parse it directly because inbox verification already checked its proof.
    if (object === null && !followed && type === "Create") {
      object = await parseEmbeddedActivityObject(activityDocument, ctx.contextLoader);
    }
    if (!isPost(object) || object.id === null) return null;
    const mentioned = type === "Create" ? await localMentions(object, origin, load) : [];
    const inReplyTo = object.replyTargetId?.href ?? null;
    const replyToOwn = object.replyTargetId !== null && await this.#ownsObjectIri(object.replyTargetId, origin);
    const preVisibility = classifyVisibility(object, activity, actor);
    if (!followed && mentioned.length === 0 && !replyToOwn && preVisibility.visibility !== "kb" && ctxRelayedByKb === null) return null;
    const objectHost = httpHostOf(object.id);
    if (objectHost !== null && await this.isBlocked(objectHost)) {
      this.counters.blocked += 1;
      decide("blocked", "blocked_object_domain");
      return "dropped";
    }
    const selfProfile = await timelineActorProfile(actor, ctx.contextLoader);
    if (selfProfile === null) return drop("the actor has no ID");
    let author = selfProfile;
    if (type === "Announce") {
      if (object.attributionId === null) return drop("the announced object has no author");
      const attrHost = httpHostOf(object.attributionId);
      if (attrHost !== null && await this.isBlocked(attrHost)) {
        this.counters.blocked += 1;
        decide("blocked", "blocked_author_domain");
        return "dropped";
      }
      author = await this.#authorProfile(object, load);
    } else if (object.attributionId === null || !samePortableOrHttpId(object.attributionId, actorUrl)) {
      // Only the author makes or changes an object.
      return drop("the object has another author");
    }
    const rawKey = `${base.event_id}\0${object.id.href}`;
    const cachedRaw = this.#inboundObjects.get(rawKey)?.rawObject ?? null;
    this.#inboundObjects.delete(rawKey);
    const rawDocObject = type === "Create" || type === "Update" ? activityDocument?.object : undefined;
    const rawObject = cachedRaw ?? (typeof rawDocObject === "object" && rawDocObject !== null && !Array.isArray(rawDocObject) ? rawDocObject as Record<string, unknown> : null) ?? capture?.rawObjectFor(object) ?? null;
    const normal = await normalObject(object, author, { ...load, rawObject, activity, authorActor: actor });
    if (typeof normal === "string") return drop(normal);
    const isPublicObject = isPubliclyFetchableVisibility(normal.visibility);
    let relayedByKbIri: string | null = ctxRelayedByKb;
    if (relayedByKbIri === null && "getSignedKeyOwner" in ctx && typeof ctx.getSignedKeyOwner === "function") {
      const signedOwner = await ctx.getSignedKeyOwner().catch(() => null);
      if (signedOwner?.id && isKbActorIri(signedOwner.id) && rawObject !== null && "proof" in rawObject && ctx.verifyPortableObject) {
        const objWithCtx = "@context" in rawObject ? rawObject : { "@context": activityDocument?.["@context"] ?? AS2_CONTEXT, ...rawObject };
        const res = await ctx.verifyPortableObject(objWithCtx, { documentLoader: ctx.documentLoader, contextLoader: ctx.contextLoader, documentUrl: object.id });
        if (res.verified) relayedByKbIri = signedOwner.id.href;
      }
    }
    const parents = interest !== null && interest.followed && interest.context_fetch === "on" ? await this.#parents(object, interest.context_depth, load, capture) : [];
    return { event_id: base.event_id, type, recipient_public_id: base.recipient_public_id, actor: base.actor, announced_by: type === "Announce" ? selfProfile : null, object_iri: normal.object_iri, public: isPublicObject, object: normal, parents, actor_type: remoteType, mentioned, in_reply_to: inReplyTo, verified_by: base.verified_by, relayed_by_kb_iri: relayedByKbIri };
  }

  // The profile of the author of an object. When the actor document is not available, the profile has the ID only.
  async #authorProfile(object: Post, load: LoadOptions & { suppressError: true }): Promise<TimelineActor> {
    const fetched = await object.getAttribution(load);
    const profile = fetched !== null && fetched.id !== null && object.attributionId !== null && samePortableOrHttpId(fetched.id, object.attributionId) ? await timelineActorProfile(fetched, load.contextLoader) : null;
    return profile ?? { iri: object.attributionId!.href, name: null, handle: null, gateways: [] };
  }

  // The reply chain of a post, nearest parent first, `depth` levels at most (design Section 6.5 rule 2). The chain stops at a parent that is not a public post, has no author, is on a blocked domain, or cannot be fetched. A parent on this server comes through the loopback (RD30), and Claire checks it against its own data.
  async #parents(post: Post, depth: number, load: LoadOptions & { suppressError: true }, capture: ReturnType<typeof captureFetchedDocuments> | null): Promise<TimelineObject[]> {
    const parents: TimelineObject[] = [];
    let current = post;
    while (parents.length < depth) {
      const target = current.replyTargetId;
      const targetHost = target !== null ? httpHostOf(target) : null;
      if (target === null || (targetHost !== null && await this.isBlocked(targetHost))) break;
      const parent = await current.getReplyTarget(load);
      if (!isPost(parent) || parent.id === null || !samePortableOrHttpId(parent.id, target) || parent.attributionId === null || !isPublic(parent)) break;
      const attrHost = httpHostOf(parent.attributionId);
      if (attrHost !== null && await this.isBlocked(attrHost)) break;
      const normal = await normalObject(parent, await this.#authorProfile(parent, load), { ...load, rawObject: capture?.rawObjectFor(parent) ?? null });
      if (typeof normal === "string") break;
      parents.push(normal);
      current = parent;
    }
    return parents;
  }

  // A Fedify context for code that has no HTTP request, for example a signed fetch with the key of the server actor.
  async createContext(): Promise<Context<void>> {
    const config = await this.config();
    return (await this.#federationFor(config)).createContext(new URL(config.canonical_origin), undefined);
  }

  async #federationFor(config: ServerConfig): Promise<Federation<void>> {
    const rules = await this.#serverRules();
    const allowPrivate = config.allow_private_addresses || (this.#ssrfGuardInstalled && rules.privateAllowlist.length > 0);
    if (this.#federation === null || this.#federation.origin !== config.canonical_origin || this.#federation.handleHost !== config.handle_host || this.#federation.allowPrivate !== allowPrivate || this.#federation.version !== config.software.version) {
      this.#queueAbort?.abort();
      this.#queueAbort = null;
      const value = await this.#build(config.canonical_origin, config.handle_host, allowPrivate, config.software.version);
      this.#federation = { origin: config.canonical_origin, handleHost: config.handle_host, allowPrivate, version: config.software.version, value };
      if (this.#queue !== undefined) {
        const controller = new AbortController();
        this.#queueAbort = controller;
        void value.startQueue(undefined, { signal: controller.signal }).catch((error) => {
          if (!controller.signal.aborted) logError(`queue listener failed: ${(error as Error).name}: ${(error as Error).message}`);
        });
      }
    }
    return this.#federation.value;
  }

  async #loadActorKeys(identifier: string): Promise<{ pairs: CryptoKeyPair[]; didKey: DidKeyMaterial | null }> {
    const now = this.#now();
    const cached = this.#keys.get(identifier);
    if (cached !== undefined && cached.expires > now) return { pairs: cached.pairs, didKey: cached.didKey };
    this.#keys.delete(identifier);
    const keys = await this.#api.actorKeys(identifier);
    if (keys === null) return { pairs: [], didKey: null };
    const pairs: CryptoKeyPair[] = [];
    // The RSA key is first: Fedify uses the first key for HTTP Signatures.
    for (const alg of ["rsa2048", "ed25519"] as const) {
      const key = keys.keys.find((k) => k.alg === alg);
      if (key === undefined) continue;
      pairs.push({ privateKey: await importJwk(key.private_jwk as JsonWebKey, "private"), publicKey: await importJwk(key.public_jwk as JsonWebKey, "public") });
    }
    let didKey: DidKeyMaterial | null = null;
    const portableKey = keys.keys.find((k) => k.alg === "portable_ed25519");
    if (portableKey !== undefined) {
      const privateKey = await importJwk(portableKey.private_jwk as JsonWebKey, "private");
      const publicKey = await importJwk(portableKey.public_jwk as JsonWebKey, "public");
      didKey = await didKeyMaterialFromPair(privateKey, publicKey);
    }
    this.#keys.set(identifier, { pairs, didKey, expires: now + KEY_CACHE_SECONDS });
    return { pairs, didKey };
  }

  async #keyPairs(identifier: string): Promise<CryptoKeyPair[]> {
    return (await this.#loadActorKeys(identifier)).pairs;
  }

  async #didKey(identifier: string): Promise<DidKeyMaterial | null> {
    if (identifier === SERVER_ACTOR_ID || !PUBLIC_ID.test(identifier)) return null;
    return (await this.#loadActorKeys(identifier)).didKey;
  }

  // The key pairs of a knowledge base actor of this server (unit KF3), the RSA pair first. The cache is the cache of the account keys; the entry has the prefix `kb/`, which no actor identifier has.
  async #kbKeyPairs(number: string): Promise<CryptoKeyPair[]> {
    const now = this.#now();
    const entry = `kb/${number}`;
    const cached = this.#keys.get(entry);
    if (cached !== undefined && cached.expires > now) return cached.pairs;
    this.#keys.delete(entry);
    const keys = await this.#api.kbActorKeys(number);
    if (keys === null) return [];
    const pairs: CryptoKeyPair[] = [];
    for (const alg of ["rsa2048", "ed25519"]) {
      const key = keys.keys.find((k) => k.alg === alg);
      if (key === undefined) continue;
      pairs.push({ privateKey: await importJwk(key.private_jwk as JsonWebKey, "private"), publicKey: await importJwk(key.public_jwk as JsonWebKey, "public") });
    }
    this.#keys.set(entry, { pairs, didKey: null, expires: now + KEY_CACHE_SECONDS });
    return pairs;
  }

  async #build(origin: string, handleHost: string, allowPrivateAddress: boolean, softwareVersion: string): Promise<Federation<void>> {
    // allowPrivateAddress is false in production: Fedify then refuses each document address that is not public. The development switch of Claire (contract 1.8) permits a test server at a private address.
    // The results of the deliveries go to the traffic counters (GF20) and diagnostics from Fedify's native OTel meterProvider and onOutboxError.
    const meterProvider = federationMeterProvider({
      onDeliverySent: (event) => {
        if (!event.success) return;
        this.#traffic.deliverySucceeded();
        this.diagnostics.recordDeliverySuccess(event.host, event.activityType, "account");
      },
    }) as Parameters<ReturnType<typeof assembleFederationBuilder>["build"]>[0]["meterProvider"];
    const outboxError = (error: Error, activity: Activity | null) => {
      this.#traffic.deliveryFailed(deliveryFailureClass(error));
      const typeId = activity === null ? null : getTypeId(activity);
      this.diagnostics.outboxError(error, activity === null ? null : { id: activity.id?.href ?? null, type: typeId === null ? null : typeId.hash.slice(1) || typeId.href, actor: activity.actorId?.href ?? null, object: activity.objectId?.href ?? null });
    };
    // The circuit breaker of Fedify stays on with its default values (design Section 4): it protects the queue in the short term. Each change of state and held-activity drop gets logged.
    const circuitBreaker = {
      onStateChange: (remoteHost: string, previousState: string, newState: string) => {
        const line = `circuit breaker of ${remoteHost}: ${previousState} -> ${newState}`;
        if (newState === "closed") logInfo(line);
        else logWarn(line);
      },
      onActivityDrop: (remoteHost: string, drop: { activityType: string; reason?: string; heldSince: Temporal.Instant }) => {
        logWarn(`circuit breaker dropped held ${drop.activityType} for ${remoteHost} (held since ${drop.heldSince.toString()})`);
        this.diagnostics.recordCircuitBreakerDrop(remoteHost, drop.activityType);
      },
    };
    const builder = assembleFederationBuilder({
      api: this.#api,
      origin,
      handleHost,
      config: () => this.config(),
      keyPairs: (identifier) => this.#keyPairs(identifier),
      didKey: (identifier) => this.#didKey(identifier),
      authState: this.#authState,
      deliveryRecipients: (identifier) => this.deliveryRecipients(identifier),
      onActivity: (ctx, activity) => this.#onActivity(ctx, activity),
      onRequestFinished: (ctx, report) => this.#recordInboxReportRejection(ctx, report),
      onError: (_ctx, error) => logError(`inbox listener failed: ${error.name}: ${error.message}`),
      onPermanentFailure: (gone) => this.#deliveryGone(gone),
    });
    if (!this.#debug) {
      return await builder.build({ ...federationRuntimeOptions(origin, softwareVersion), kv: this.#kv, queue: this.#queue, origin: { webOrigin: origin, handleHost }, allowPrivateAddress, meterProvider, onOutboxError: outboxError, circuitBreaker, manuallyStartQueue: true });
    }
    void this.#tracerProvider?.shutdown();
    const debugExporter = new FedifySpanExporter(this.#kv);
    const provider = new BasicTracerProvider({ sampler: new AlwaysOnSampler(), spanProcessors: [new SimpleSpanProcessor(debugExporter)] });
    this.#tracerProvider = provider;
    const built = await builder.build({ ...federationRuntimeOptions(origin, softwareVersion), kv: this.#kv, queue: this.#queue, origin: { webOrigin: origin, handleHost }, allowPrivateAddress, meterProvider, tracerProvider: provider as FederationOptions<void>["tracerProvider"], onOutboxError: outboxError, circuitBreaker, manuallyStartQueue: true });
    return createFederationDebugger(built, { exporter: debugExporter, kv: this.#kv, path: DEBUG_PATH_PREFIX });
  }
}

// Parses an embedded JSON-LD object map from an already-verified activity document, inheriting root @context when absent.
async function parseEmbeddedActivityObject(document: Record<string, unknown> | undefined, contextLoader: DocumentLoader): Promise<ASObject | null> {
  const raw = document?.object;
  if (typeof raw !== "object" || raw === null || Array.isArray(raw)) return null;
  const map = raw as Record<string, unknown>;
  const withContext = "@context" in map ? map : { "@context": document?.["@context"] ?? "https://www.w3.org/ns/activitystreams", ...map };
  return await ASObject.fromJsonLd(withContext, { contextLoader }).catch(() => null);
}
