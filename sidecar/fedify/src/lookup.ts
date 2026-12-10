// Fediverse lookup of the sidecar (FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md unit FNU1a, Lane A; docs/implementation/FEDERATION.md Section 30): Claire gives a handle or an address, and the sidecar answers with the profile of an actor or with the normal form of a public post.
//
// Rules of this module:
// - `ctx.lookupObject` of Fedify does the lookup: a handle goes through WebFinger, an address is read as a document. The key of the account signs each read of a document (servers with authorized fetch).
// - The object comes from a document on the origin of its own ID. Fedify makes this check: `lookupObject` has the default `crossOrigin: "ignore"` and gives null when the ID of the object and the address of the document (after the redirects) have different origins (@fedify/vocab 2.4.6 lookup.ts). An object without an ID passes that check of Fedify, so this module refuses it.
// - Only an object with an `http:` or `https:` ID gets an answer. `ctx.lookupObject` can give a portable object (FEP-ef61, an `ap:` ID); such an ID has no host for the rules of the other servers, and `URL.origin` is "null" for it.
// - No request goes to a blocked domain, and no request is made when the host of the target is a server that is unavailable (the block comes first). The loader refuses a document on a blocked domain (the self link of a WebFinger answer can be on another host than the handle). After the lookup, the hosts of the object ID and of the author are checked too: a redirect can lead to another host.
// - Only a public post has a normal form (timeline.ts). The server of the post makes the statement about the author: the author must be on the origin of the post.
// - The numbers of an actor are the `totalItems` of its `followers`, `following`, and `outbox` collections. A number that is not available is null: these reads never fail the lookup.
// - A target on this server has no special path: the request goes through the loopback of the sidecar (RD30), as a request to another server goes to the network.
// - Time limits: LOOKUP_SECONDS for the lookup with the read of the author, and LOOKUP_COUNT_SECONDS for the collections inside that limit.

import type { Context, DocumentLoader } from "@fedify/fedify";
import { type Actor, type Collection, isActor, Link, type Object as ASObject, PropertyValue } from "@fedify/fedify/vocab";
import type { TimelineEvent, TimelineObject } from "./internal_api.ts";
import { actorAddressHost } from "./notes.ts";
import { actorProfile, actorType, authorProfile, captureFetchedDocuments, isPost, isPublic, noFetch, normalObject, type Post } from "./timeline.ts";
import { haveSameAuthority, httpHostOf, isSupportedApUrl, parseApUrl, portableDidOf } from "./portable.ts";

// The largest number of characters of a target.
export const LOOKUP_TARGET_MAX = 2048;
export const LOOKUP_SECONDS = 10;
export const LOOKUP_COUNT_SECONDS = 4;
export const LOOKUP_SUMMARY_MAX = 16384;
const LOOKUP_FIELDS_MAX = 4;
const LOOKUP_FIELD_NAME_MAX = 512;
const LOOKUP_FIELD_VALUE_MAX = 4096;
const URL_MAX = 2048;

export type LookupReason = "not_found" | "blocked_domain" | "server_unavailable" | "not_public" | "unsupported_type" | "too_large";

export interface LookupField {
  name: string;
  value_html: string;
}

// The profile of an actor for Claire. `summary_html` and field `value_html` come from the other server as HTML: Claire sanitizes them before rendering.
export interface LookupActor {
  iri: string;
  type: NonNullable<TimelineEvent["actor_type"]>;
  name: string | null;
  handle: string | null;
  url: string | null;
  summary_html: string | null;
  icon: string | null;
  image: string | null;
  fields: LookupField[];
  locked: boolean;
  indexable: boolean;
  followers: number | null;
  following: number | null;
  posts: number | null;
}

// The body of the answer of `GET /internal/lookup`. The four keys are always there.
export type LookupResult =
  | { result: "actor"; reason: null; actor: LookupActor; object: null }
  | { result: "object"; reason: null; actor: null; object: TimelineObject }
  | { result: "none"; reason: LookupReason; actor: null; object: null };

export interface LookupDeps {
  ctx: Pick<Context<void>, "lookupObject"> & Partial<Pick<Context<void>, "verifyPortableObject">>;
  // Signed loader of Fedify with the key of the account. It refuses a private network address.
  documentLoader: DocumentLoader;
  contextLoader: DocumentLoader;
  // True when a blocked domain applies to the host.
  isBlocked: (host: string) => Promise<boolean>;
  // True when the host is in the list of the servers that get no delivery: an exact host.
  isUnavailable: (host: string) => Promise<boolean>;
}

// The target of a lookup without the spaces around it, or null for a text that is not a handle (`@name@host`, `name@host`, `acct:name@host`) and not a supported IRI (https:, http:, ap:, ap+ef61:). An `http:` address is a target only when the canonical origin of this server is `http:` (a development server).
export function lookupTarget(raw: string, origin: string): string | null {
  const target = raw.trim();
  if (target.length < 1 || target.length > LOOKUP_TARGET_MAX) return null;
  const url = parseApUrl(target);
  if (url === null) {
    // `@name@host` and `name@host` are not URLs. actorAddressHost checks whether they are valid handles.
    return actorAddressHost(target) === null ? null : target;
  }
  const protocol = url.protocol;
  if (protocol === "ap:" || protocol === "ap+ef61:") return portableDidOf(url) === null ? null : target;
  if (actorAddressHost(target) === null) return null;
  return protocol === "acct:" || protocol === "https:" || (protocol === "http:" && new URL(origin).protocol === "http:") ? target : null;
}

// A loader that stops each request when the signal aborts. The property accessors of Fedify give no signal to the loader.
function withSignal(loader: DocumentLoader, signal: AbortSignal): DocumentLoader {
  return (url, options) => loader(url, { ...options, signal: options?.signal ?? signal });
}

function none(reason: LookupReason): LookupResult {
  return { result: "none", reason, actor: null, object: null };
}

// The first `url` of an actor as an address, or null. Claire makes a link from it, so only an `http:` or `https:` address of URL_MAX characters at most is given.
function safeHttpUrl(url: URL | Link | null): string | null {
  const value = url instanceof Link ? url.href : url;
  return value === null || (value.protocol !== "https:" && value.protocol !== "http:") || value.href.length > URL_MAX ? null : value.href;
}

function profileUrl(actor: Actor): string | null {
  return safeHttpUrl(actor.url);
}

async function actorMediaUrl(embedded: () => Promise<ASObject | null>, directId: URL | null): Promise<string | null> {
  try {
    const media = await embedded();
    if (media !== null) {
      const fromMedia = safeHttpUrl(media.url);
      if (fromMedia !== null) return fromMedia;
    }
  } catch {
    // Embedded object read only: fall back to the direct URL reference when present.
  }
  return safeHttpUrl(directId);
}

async function actorFields(actor: Actor, contextLoader: DocumentLoader): Promise<LookupField[]> {
  const fields: LookupField[] = [];
  for await (const attachment of actor.getAttachments({ documentLoader: noFetch, contextLoader, suppressError: true })) {
    if (fields.length >= LOOKUP_FIELDS_MAX) break;
    if (!(attachment instanceof PropertyValue)) continue;
    const name = attachment.name?.toString().trim().slice(0, LOOKUP_FIELD_NAME_MAX) ?? "";
    const valueHtml = attachment.value?.toString().slice(0, LOOKUP_FIELD_VALUE_MAX) ?? "";
    if (!name && !valueHtml) continue;
    fields.push({ name, value_html: valueHtml });
  }
  return fields;
}

// The `totalItems` of the followers, the following, and the outbox collection of an actor, in that sequence. A collection must share the actor's authority (origin or DID). Null: the actor names no such collection, the read failed or was not complete at the time limit, or the collection gives no number.
async function collectionTotals(actor: Actor, homeUrl: URL, deps: LookupDeps, signal: AbortSignal): Promise<[number | null, number | null, number | null]> {
  const limit = new AbortController();
  const timer = setTimeout(() => limit.abort(), LOOKUP_COUNT_SECONDS * 1000);
  const load = { documentLoader: withSignal(deps.documentLoader, AbortSignal.any([signal, limit.signal])), contextLoader: deps.contextLoader, suppressError: true as const };
  const total = async (id: URL | null, read: () => Promise<Collection | null>): Promise<number | null> => {
    if (id === null || !haveSameAuthority(id, homeUrl)) return null;
    try {
      const count = (await read())?.totalItems ?? null;
      return count !== null && Number.isSafeInteger(count) && count >= 0 ? count : null;
    } catch {
      return null;
    }
  };
  try {
    return await Promise.all([total(actor.followersId, () => actor.getFollowers(load)), total(actor.followingId, () => actor.getFollowing(load)), total(actor.outboxId, () => actor.getOutbox(load))]);
  } finally {
    clearTimeout(timer);
  }
}

// Reads the actor document of the author of a post. Null when the read fails.
async function readAuthor(post: Post, load: { documentLoader: DocumentLoader; contextLoader: DocumentLoader }): Promise<Actor | null> {
  try {
    return await post.getAttribution({ ...load, suppressError: true });
  } catch {
    return null;
  }
}

// Looks up a handle or an address (a result of `lookupTarget`) and gives the answer for Claire. An error of `isBlocked` or `isUnavailable` (the internal API is not available) goes to the caller; an error of the lookup is the answer `not_found`.
export async function fediverseLookup(deps: LookupDeps, target: string): Promise<LookupResult> {
  const targetHost = actorAddressHost(target);
  const parsedTarget = parseApUrl(target);
  const portableTarget = parsedTarget !== null && (parsedTarget.protocol === "ap:" || parsedTarget.protocol === "ap+ef61:") && portableDidOf(parsedTarget) !== null ? parsedTarget : null;
  if (targetHost === null && portableTarget === null) return none("not_found");
  // A blocked domain comes first: its objects are never shown, with or without deliveries to the server.
  if (targetHost !== null && await deps.isBlocked(targetHost)) return none("blocked_domain");
  if (targetHost !== null && await deps.isUnavailable(targetHost)) return none("server_unavailable");
  const limit = new AbortController();
  const timer = setTimeout(() => limit.abort(), LOOKUP_SECONDS * 1000);
  try {
    const signed = withSignal(deps.documentLoader, limit.signal);
    const capture = captureFetchedDocuments(signed);
    // The self link of a WebFinger answer can be on another host than the handle: the loader refuses a document on a blocked domain before the request.
    let refused = false;
    const documentLoader: DocumentLoader = async (url, options) => {
      const host = httpHostOf(new URL(url));
      if (host !== null && await deps.isBlocked(host)) {
        refused = true;
        throw new Error(`no fetch of ${url}`);
      }
      return await capture.documentLoader(url, options);
    };
    const load = { documentLoader, contextLoader: deps.contextLoader, ...(deps.ctx.verifyPortableObject ? { verifyPortableObject: deps.ctx.verifyPortableObject } : {}) };
    let found: ASObject | null = null;
    try {
      found = await deps.ctx.lookupObject(target, { ...load, signal: limit.signal });
    } catch {
      found = null;
    }
    if (found === null) return none(refused ? "blocked_domain" : "not_found");
    if (found.id === null) return none("not_found");
    const id = found.id;
    if (!isSupportedApUrl(id)) return none("unsupported_type");
    // A redirect or gateway dereference can lead to another host.
    const idHost = httpHostOf(id);
    if (idHost !== null && await deps.isBlocked(idHost)) return none("blocked_domain");
    if (isActor(found)) {
      const gwHost = found.gateway ? httpHostOf(found.gateway) : null;
      if (gwHost !== null && await deps.isBlocked(gwHost)) return none("blocked_domain");
      const type = actorType(found);
      const profile = actorProfile(found);
      if (type === null || profile === null) return none("unsupported_type");
      const mediaLoad = { documentLoader: noFetch, contextLoader: deps.contextLoader, suppressError: true as const };
      const [[followers, following, posts], icon, image, fields] = await Promise.all([
        collectionTotals(found, id, deps, limit.signal),
        actorMediaUrl(() => found.getIcon(mediaLoad), found.iconId),
        actorMediaUrl(() => found.getImage(mediaLoad), found.imageId),
        actorFields(found, deps.contextLoader),
      ]);
      const actor: LookupActor = { iri: profile.iri, type, name: profile.name, handle: profile.handle, url: profileUrl(found), summary_html: found.summary?.toString().slice(0, LOOKUP_SUMMARY_MAX) ?? null, icon, image, fields, locked: found.manuallyApprovesFollowers ?? false, indexable: found.indexable ?? false, followers, following, posts };
      return { result: "actor", reason: null, actor, object: null };
    }
    if (!isPost(found)) return none("unsupported_type");
    if (!isPublic(found)) return none("not_public");
    const authorId = found.attributionId;
    // The object's authority (origin or DID) must match its author's authority.
    if (authorId === null || !haveSameAuthority(authorId, id)) return none("unsupported_type");
    const authorHost = httpHostOf(authorId);
    if (authorHost !== null && await deps.isBlocked(authorHost)) return none("blocked_domain");
    const normal = await normalObject(found, authorProfile(await readAuthor(found, load), authorId), { documentLoader, contextLoader: deps.contextLoader, verifyPortableObject: deps.ctx.verifyPortableObject, isBlocked: deps.isBlocked, rawObject: capture.rawObjectFor(found) });
    if (normal === "too_large") return none("too_large");
    if (normal === "no_id") return none("not_found");
    return { result: "object", reason: null, actor: null, object: normal };
  } finally {
    clearTimeout(timer);
  }
}
