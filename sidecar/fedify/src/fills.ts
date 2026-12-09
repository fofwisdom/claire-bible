// Fill of recent posts after a follow (DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md Section 5.13, phase E10a, contract 1.24).
//
// - Claire makes one fill when a follow of an account becomes accepted. The sidecar traverses the `featured` collection of the followed actor (the pinned posts, as Mastodon does), then its `outbox` (as FediFetcher does), up to `2 * maxItems` candidate posts, and gives the public posts to Claire.
// - The key of the account signs each read: the account follows the actor, and a server in authorized fetch mode needs a signature (rule 4).
// - The limits of one fill: 60 requests and 30 seconds (rule 7). No request goes to a blocked domain; the document loader of Fedify refuses a private address. A request to this server goes through the loopback of the sidecar (RD30).
// - A post and its actor collections must stay on the origin of the actor (rule 5). An `Announce` in the outbox is skipped (rule 3). Only a public post of the actor goes to Claire; Claire decides the rest (the retention, the replies, 20 posts).

import type { Context, DocumentLoader } from "@fedify/fedify";
import { Create, isActor, Object as ASObject, traverseCollection } from "@fedify/fedify/vocab";
import { objectBatches } from "./context.ts";
import type { FillTask, InternalApi, TimelineObject } from "./internal_api.ts";
import { actorProfile, captureFetchedDocuments, isPost, isPublic, normalObject, type Post } from "./timeline.ts";
import { logError, logWarn } from "./log.ts";

export const FILL_TASK_BATCH = 2;
export const FILL_SECONDS = 30;
const MAX_REQUESTS = 60;

export interface FillReadOptions {
  documentLoader: DocumentLoader;
  contextLoader: DocumentLoader;
  traverseCollection?: Context<void>["traverseCollection"];
  origin: string;
  isBlocked: (host: string) => Promise<boolean>;
  maxItems: number;
  deadline: number;
}

// Traverse the `featured` collection and the `outbox` of an actor via ctx.traverseCollection, returning public posts in normal form.
export async function readActorPosts(actorIri: string, options: FillReadOptions): Promise<TimelineObject[]> {
  const capture = captureFetchedDocuments(options.documentLoader);
  let requests = 0;
  const loader: DocumentLoader = async (url, init) => {
    const iri = new URL(url);
    if (requests >= MAX_REQUESTS || Date.now() > options.deadline) throw new Error("the limit of the fill");
    // A document of this server comes through the loopback of the sidecar (RD30): an account of this server is filled as an account of another server.
    if ((iri.protocol !== "https:" && iri.protocol !== "http:") || await options.isBlocked(iri.hostname)) throw new Error("a request that is not permitted");
    requests += 1;
    return await capture.documentLoader(url, init);
  };
  const home = new URL(actorIri).origin;
  const collectionLoader: DocumentLoader = async (url, init) => {
    if (new URL(url).origin !== home) throw new Error("a request that is not permitted");
    return await loader(url, init);
  };
  const collectionLoad = { documentLoader: collectionLoader, contextLoader: options.contextLoader, suppressError: true as const };
  const traverse = options.traverseCollection ?? traverseCollection;
  let actor: unknown;
  try {
    const remote = await loader(actorIri);
    actor = await ASObject.fromJsonLd(remote.document, { documentLoader: loader, contextLoader: options.contextLoader });
  } catch {
    return [];
  }
  if (!isActor(actor) || actor.id?.href !== actorIri) return [];
  const author = actorProfile(actor) ?? { iri: actorIri, name: null, handle: null };
  const posts = new Map<string, Post>();
  const take = (object: unknown) => {
    if (isPost(object) && object.id !== null && object.id.origin === home && !posts.has(object.id.href)) posts.set(object.id.href, object);
  };
  const limit = 2 * options.maxItems;
  const stopped = () => posts.size >= limit || requests >= MAX_REQUESTS || Date.now() > options.deadline;
  if (actor.featuredId?.origin === home && !stopped()) {
    const featured = await actor.getFeatured(collectionLoad);
    if (featured !== null && (featured.id === null || featured.id.origin === home)) {
      for await (const item of traverse(featured, collectionLoad)) {
        take(item);
        if (stopped()) break;
      }
    }
  }
  if (actor.outboxId?.origin === home && !stopped()) {
    const outbox = await actor.getOutbox(collectionLoad);
    if (outbox !== null && (outbox.id === null || outbox.id.origin === home)) {
      for await (const item of traverse(outbox, collectionLoad)) {
        if (item instanceof Create && item.actorId?.href === actorIri && (item.objectId === null || item.objectId.origin === home)) {
          take(await item.getObject(collectionLoad));
        }
        if (stopped()) break;
      }
    }
  }
  const objects: TimelineObject[] = [];
  for (const post of posts.values()) {
    if (!isPublic(post) || post.attributionId?.href !== actorIri) continue;
    const normal = await normalObject(post, author, { documentLoader: loader, contextLoader: options.contextLoader, isBlocked: options.isBlocked, rawObject: capture.rawObjectFor(post) });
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
  const objects = await readActorPosts(task.actor_iri, { documentLoader, contextLoader: deps.ctx.contextLoader, traverseCollection: deps.ctx.traverseCollection.bind(deps.ctx), origin: deps.origin, isBlocked: deps.isBlocked, maxItems: task.max_items, deadline: Date.now() + FILL_SECONDS * 1000 });
  const batches = objectBatches(objects);
  if (batches.length === 0) batches.push([]);
  for (const [index, batch] of batches.entries()) {
    // null: the fill does not wait now (for example a second run after the lease).
    if ((await deps.api.fillObjects(task.id, batch, index === batches.length - 1)) === null) return "rejected";
  }
  return "handed_off";
}
