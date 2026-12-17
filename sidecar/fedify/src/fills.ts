// Fill of recent posts after a follow (DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md Section 5.13, phase E10a, contract 1.24).
//
// - Claire makes one fill when a follow of an account becomes accepted. The sidecar traverses the `featured` collection of the followed actor (the pinned posts, as Mastodon does), then its `outbox` (as FediFetcher does), up to `2 * maxItems` candidate posts, and gives the public posts to Claire.
// - The key of the account signs each read: the account follows the actor, and a server in authorized fetch mode needs a signature (rule 4).
// - The limits of one fill: 60 requests and 30 seconds (rule 7). No request goes to a blocked domain; the document loader of Fedify refuses a private address. A request to this server goes through the loopback of the sidecar (RD30).
// - A post and its actor collections must stay on the origin of the actor (rule 5). An `Announce` in the outbox is skipped (rule 3). Only a public post of the actor goes to Claire; Claire decides the rest (the retention, the replies, 20 posts).

import type { Context, DocumentLoader } from "@fedify/fedify";
import { type Collection, CollectionPage, Create, isActor, Object as ASObject, type OrderedCollection, OrderedCollectionPage, traverseCollection } from "@fedify/fedify/vocab";
import { objectBatches } from "./context.ts";
import type { FillTask, InternalApi, TimelineObject } from "./internal_api.ts";
import { captureFetchedDocuments, isPost, isPublic, normalObject, type Post, timelineActorProfile } from "./timeline.ts";
import { haveSameAuthority, httpHostOf, isSupportedApUrl, portableDidOf, samePortableOrHttpId } from "./portable.ts";
import { logError, logWarn } from "./log.ts";

export const FILL_TASK_BATCH = 2;
export const FILL_SECONDS = 30;
const MAX_REQUESTS = 60;

export interface FillReadOptions {
  documentLoader: DocumentLoader;
  contextLoader: DocumentLoader;
  traverseCollection?: Context<void>["traverseCollection"];
  verifyPortableObject?: Context<void>["verifyPortableObject"];
  origin: string;
  isBlocked: (host: string) => Promise<boolean>;
  maxItems: number;
  deadline: number;
}

// Traverses a portable outbox whose embedded Create items use fragment IDs (such as #create) that Fedify getItems() refuses to trust inline and cannot HTTP-dereference.
async function* traversePortableOutbox(
  collection: Collection | OrderedCollection,
  pageLoader: DocumentLoader,
  contextLoader: DocumentLoader,
  capture: ReturnType<typeof captureFetchedDocuments>,
  verifyPortableObject: FillReadOptions["verifyPortableObject"],
  homeUrl: URL,
  isStopped: () => boolean,
): AsyncIterable<ASObject> {
  const fromJsonLdOpts = { documentLoader: pageLoader, contextLoader, ...(verifyPortableObject ? { verifyPortableObject } : {}) };
  const verifyAndLoadUrl = async (target: URL): Promise<ASObject | null> => {
    if (!haveSameAuthority(target, homeUrl)) return null;
    try {
      const remote = await pageLoader(target.href);
      if (verifyPortableObject && portableDidOf(target) !== null) {
        const verified = await verifyPortableObject(remote.document, { documentLoader: pageLoader, contextLoader, documentUrl: new URL(remote.documentUrl) });
        if (!verified.verified) return null;
      }
      return await ASObject.fromJsonLd(remote.document, fromJsonLdOpts);
    } catch {
      return null;
    }
  };
  const parseEntry = async (entry: unknown, parentDoc: unknown): Promise<ASObject | null> => {
    if (typeof entry === "string") {
      try {
        return await verifyAndLoadUrl(new URL(entry));
      } catch {
        return null;
      }
    }
    if (entry === null || typeof entry !== "object" || Array.isArray(entry)) return null;
    const raw = entry as Record<string, unknown>;
    const parentContext = parentDoc !== null && typeof parentDoc === "object" && !Array.isArray(parentDoc) ? (parentDoc as Record<string, unknown>)["@context"] : undefined;
    const doc = "@context" in raw || parentContext === undefined ? raw : { ...raw, "@context": parentContext };
    const idRef = typeof raw.id === "string" ? raw.id : typeof raw["@id"] === "string" ? raw["@id"] : null;
    if (verifyPortableObject) {
      if (idRef === null) return null;
      try {
        const idUrl = new URL(idRef);
        if (portableDidOf(idUrl) !== null) {
          const verified = await verifyPortableObject(doc, { documentLoader: pageLoader, contextLoader, documentUrl: idUrl });
          if (!verified.verified) return idUrl.hash === "" ? await verifyAndLoadUrl(idUrl) : null;
        }
      } catch {
        return null;
      }
    }
    try {
      return await ASObject.fromJsonLd(doc, fromJsonLdOpts);
    } catch {
      return null;
    }
  };
  const pageItemsOf = (doc: unknown): unknown[] => {
    if (doc === null || typeof doc !== "object" || Array.isArray(doc)) return [];
    const rec = doc as Record<string, unknown>;
    const raw = rec.orderedItems ?? rec.items;
    return Array.isArray(raw) ? raw : raw !== undefined ? [raw] : [];
  };
  if (collection.firstId === null) {
    const rawCollection = capture.rawObjectFor(collection);
    for (const entry of pageItemsOf(rawCollection)) {
      if (isStopped()) break;
      const parsed = await parseEntry(entry, rawCollection);
      if (parsed !== null) yield parsed;
    }
    return;
  }
  const seenPages = new Set<string>();
  let nextUrl: URL | null = collection.firstId;
  while (nextUrl !== null && !isStopped()) {
    if (!haveSameAuthority(nextUrl, homeUrl) || seenPages.has(nextUrl.href)) break;
    seenPages.add(nextUrl.href);
    let remote: { document: unknown; documentUrl: string };
    try {
      remote = await pageLoader(nextUrl.href);
    } catch {
      break;
    }
    if (verifyPortableObject) {
      const verified = await verifyPortableObject(remote.document, { documentLoader: pageLoader, contextLoader, documentUrl: new URL(remote.documentUrl) });
      if (!verified.verified) break;
    }
    let page: ASObject;
    try {
      page = await ASObject.fromJsonLd(remote.document, fromJsonLdOpts);
    } catch {
      break;
    }
    if (!(page instanceof CollectionPage || page instanceof OrderedCollectionPage)) break;
    for (const entry of pageItemsOf(remote.document)) {
      if (isStopped()) break;
      const parsed = await parseEntry(entry, remote.document);
      if (parsed !== null) yield parsed;
    }
    nextUrl = page.nextId;
  }
}

// Traverse the `featured` collection and the `outbox` of an actor via ctx.traverseCollection, returning public posts in normal form.
export async function readActorPosts(actorIri: string, options: FillReadOptions): Promise<TimelineObject[]> {
  const capture = captureFetchedDocuments(options.documentLoader);
  let requests = 0;
  const loader: DocumentLoader = async (url, init) => {
    const iri = new URL(url);
    if (requests >= MAX_REQUESTS || Date.now() > options.deadline) throw new Error("the limit of the fill");
    // A document of this server comes through the loopback of the sidecar (RD30): an account of this server is filled as an account of another server.
    const host = httpHostOf(iri);
    if (!isSupportedApUrl(iri) || (host !== null && await options.isBlocked(host))) throw new Error("a request that is not permitted");
    requests += 1;
    return await capture.documentLoader(url, init);
  };
  const homeUrl = new URL(actorIri);
  const collectionLoader: DocumentLoader = async (url, init) => {
    if (!haveSameAuthority(new URL(url), homeUrl)) throw new Error("a request that is not permitted");
    return await loader(url, init);
  };
  const collectionLoad = { documentLoader: collectionLoader, contextLoader: options.contextLoader, ...(options.verifyPortableObject ? { verifyPortableObject: options.verifyPortableObject } : {}), suppressError: true as const };
  const traverse = options.traverseCollection ?? traverseCollection;
  let actor: unknown;
  try {
    const remote = await loader(actorIri);
    if (options.verifyPortableObject && portableDidOf(homeUrl) !== null) {
      const verified = await options.verifyPortableObject(remote.document, { documentLoader: loader, contextLoader: options.contextLoader, documentUrl: new URL(remote.documentUrl) });
      if (!verified.verified) return [];
    }
    actor = await ASObject.fromJsonLd(remote.document, options.verifyPortableObject ? { documentLoader: loader, contextLoader: options.contextLoader, verifyPortableObject: options.verifyPortableObject } : { documentLoader: loader, contextLoader: options.contextLoader });
  } catch {
    return [];
  }
  if (!isActor(actor) || actor.id === null || !samePortableOrHttpId(actor.id, homeUrl)) return [];
  const author = await timelineActorProfile(actor, options.contextLoader) ?? { iri: actorIri, name: null, handle: null, gateways: [] };
  const posts = new Map<string, Post>();
  const take = (object: unknown) => {
    if (isPost(object) && object.id !== null && haveSameAuthority(object.id, homeUrl) && !posts.has(object.id.href)) posts.set(object.id.href, object);
  };
  const limit = 2 * options.maxItems;
  const stopped = () => posts.size >= limit || requests >= MAX_REQUESTS || Date.now() > options.deadline;
  if (actor.featuredId !== null && haveSameAuthority(actor.featuredId, homeUrl) && !stopped()) {
    const featured = await actor.getFeatured(collectionLoad);
    if (featured !== null && (featured.id === null || haveSameAuthority(featured.id, homeUrl))) {
      for await (const item of traverse(featured, collectionLoad)) {
        take(item);
        if (stopped()) break;
      }
    }
  }
  if (actor.outboxId !== null && haveSameAuthority(actor.outboxId, homeUrl) && !stopped()) {
    const outbox = await actor.getOutbox(collectionLoad);
    if (outbox !== null && (outbox.id === null || haveSameAuthority(outbox.id, homeUrl))) {
      const outboxItems = portableDidOf(homeUrl) !== null || portableDidOf(actor.outboxId) !== null ? traversePortableOutbox(outbox, collectionLoader, options.contextLoader, capture, options.verifyPortableObject, homeUrl, stopped) : traverse(outbox, collectionLoad);
      for await (const item of outboxItems) {
        if (item instanceof Create && item.actorId !== null && samePortableOrHttpId(item.actorId, homeUrl) && (item.objectId === null || haveSameAuthority(item.objectId, homeUrl))) {
          take(await item.getObject(collectionLoad));
        }
        if (stopped()) break;
      }
    }
  }
  const objects: TimelineObject[] = [];
  for (const post of posts.values()) {
    if (!isPublic(post) || post.attributionId === null || !samePortableOrHttpId(post.attributionId, homeUrl)) continue;
    const normal = await normalObject(post, author, { documentLoader: loader, contextLoader: options.contextLoader, verifyPortableObject: options.verifyPortableObject, isBlocked: options.isBlocked, rawObject: capture.rawObjectFor(post) });
    if (typeof normal !== "string") objects.push(normal);
  }
  return objects;
}

export interface FillTaskDeps {
  api: InternalApi;
  ctx: Context<void>;
  origin: string;
  isBlocked: (host: string) => Promise<boolean>;
  counters: { handed_off: number; rejected: number; failed: number };
}

// Takes the fills that wait from Claire and does each one. Returns the number of fills that Claire gave. An error in one fill does not stop the others; a fill without its last call comes again after its lease.
export async function processFillTasks(deps: FillTaskDeps, limit = FILL_TASK_BATCH): Promise<number> {
  const tasks = await deps.api.fillTasks(limit);
  for (const task of tasks) {
    try {
      deps.counters[await runFill(deps, task)] += 1;
    } catch (error) {
      deps.counters.failed += 1;
      logError(`fill task ${task.id} failed: ${(error as Error).name}: ${(error as Error).message}`);
    }
  }
  return tasks.length;
}

async function runFill(deps: FillTaskDeps, task: FillTask): Promise<"handed_off" | "rejected"> {
  if ((await deps.ctx.getActorKeyPairs(task.actor_public_id)).length === 0) {
    logWarn(`fill task ${task.id}: no key of the account`);
    return "rejected";
  }
  const documentLoader = await deps.ctx.getDocumentLoader({ identifier: task.actor_public_id });
  const objects = await readActorPosts(task.actor_iri, { documentLoader, contextLoader: deps.ctx.contextLoader, traverseCollection: deps.ctx.traverseCollection.bind(deps.ctx), verifyPortableObject: deps.ctx.verifyPortableObject?.bind(deps.ctx), origin: deps.origin, isBlocked: deps.isBlocked, maxItems: task.max_items, deadline: Date.now() + FILL_SECONDS * 1000 });
  const batches = objectBatches(objects);
  if (batches.length === 0) batches.push([]);
  for (const [index, batch] of batches.entries()) {
    // null: the fill does not wait now (for example a second run after the lease).
    if ((await deps.api.fillObjects(task.id, batch, index === batches.length - 1)) === null) return "rejected";
  }
  return "handed_off";
}
