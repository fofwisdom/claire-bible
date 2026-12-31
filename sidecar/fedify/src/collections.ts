// Standard ActivityPub collection dispatchers: followers (with signed ?base-url= FEP-8fcf sync), following, outbox, featured, featuredTags, and object replies/likes/shares (FN5/FN6).

import type { Context, FederationBuilder, RequestContext } from "@fedify/fedify";
import { Create, Hashtag, Note, Object as ASObject, PUBLIC_COLLECTION, type Recipient } from "@fedify/fedify/vocab";
import { instant, PUBLIC_ID } from "./actors.ts";
import { type ActorFeaturedPage, type ActorFeaturedTagsPage, type ActorOutboxPage, type ActorRecord, type AgentActorRecord, type FollowersPage, type FollowingPage, type InternalApi, isPubliclyFetchableVisibility, SCRIPTORIUM_ACTOR_ID, SERVER_ACTOR_ID, type StructuredObjectCollection } from "./internal_api.ts";
import { buildNote, knownMentions, withNoteAttachmentMetadata } from "./notes.ts";
import { buildArticle } from "./objects.ts";
import { compatibleActorId, compatibleActorSubId, compatibleObjectId, type DidKeyMaterial, haveSameAuthority, signIfPortable, signWithExtensionJsonLd } from "./portable.ts";

export const OUTBOX_PAGE_SIZE = 20;
export const COLLECTION_PAGE_SIZE = 40;

export interface CollectionBuilderDeps {
  api: InternalApi;
  deliveryRecipients: (identifier: string) => Promise<Recipient[]>;
  didKey: (identifier: string) => Promise<DidKeyMaterial | null>;
}

export function registerCollections(builder: FederationBuilder<void>, deps: CollectionBuilderDeps): void {
  const actorCache = new WeakMap<Request, Map<string, Promise<ActorRecord | null>>>();
  const agentCache = new WeakMap<Request, Map<string, Promise<AgentActorRecord | null>>>();
  const followersMetaCache = new WeakMap<Request, Map<string, Promise<FollowersPage | null>>>();
  const followingMetaCache = new WeakMap<Request, Map<string, Promise<FollowingPage | null>>>();
  const outboxMetaCache = new WeakMap<Request, Map<string, Promise<ActorOutboxPage | null>>>();
  const featuredCache = new WeakMap<Request, Map<string, Promise<ActorFeaturedPage | null>>>();
  const featuredTagsCache = new WeakMap<Request, Map<string, Promise<ActorFeaturedTagsPage | null>>>();
  const repliesMetaCache = new WeakMap<Request, Map<string, Promise<StructuredObjectCollection | null>>>();

  const cachedByRequest = <T>(store: WeakMap<Request, Map<string, Promise<T>>>, ctx: RequestContext<void>, key: string, load: () => Promise<T>): Promise<T> => {
    let map = store.get(ctx.request);
    if (map === undefined) {
      map = new Map();
      store.set(ctx.request, map);
    }
    let pending = map.get(key);
    if (pending === undefined) {
      pending = load();
      map.set(key, pending);
    }
    return pending;
  };

  const actorFor = (ctx: RequestContext<void>, identifier: string) =>
    cachedByRequest(actorCache, ctx, identifier, () => deps.api.actor(identifier));
  const agentFor = (ctx: RequestContext<void>, identifier: string) =>
    cachedByRequest(agentCache, ctx, identifier, () => deps.api.agentActor(identifier));
  const isCollectionActorId = (identifier: string) => identifier === SCRIPTORIUM_ACTOR_ID || PUBLIC_ID.test(identifier);
  const collectionActorMeta = async (ctx: Context<void>, identifier: string): Promise<{ kind: "scriptorium" | "agent" | "human"; hideCollections: boolean } | null> => {
    if (identifier === SCRIPTORIUM_ACTOR_ID) return { kind: "scriptorium", hideCollections: false };
    if (!PUBLIC_ID.test(identifier)) return null;
    const actor = "request" in ctx ? await actorFor(ctx as RequestContext<void>, identifier) : await deps.api.actor(identifier);
    if (actor !== null) return { kind: "human", hideCollections: actor.hide_collections };
    const agent = "request" in ctx ? await agentFor(ctx as RequestContext<void>, identifier) : await deps.api.agentActor(identifier);
    return agent !== null ? { kind: "agent", hideCollections: false } : null;
  };
  const followersFirst = (ctx: RequestContext<void>, identifier: string) =>
    cachedByRequest(followersMetaCache, ctx, identifier, () => deps.api.followers(identifier, { limit: 1 }));
  const followingFirst = (ctx: RequestContext<void>, identifier: string) =>
    cachedByRequest(followingMetaCache, ctx, identifier, () => deps.api.following(identifier, { limit: 1 }));
  const outboxFirst = (ctx: RequestContext<void>, identifier: string) =>
    cachedByRequest(outboxMetaCache, ctx, identifier, () => deps.api.actorOutbox(identifier, { limit: 1 }));
  const featuredFor = (ctx: RequestContext<void>, identifier: string) =>
    cachedByRequest(featuredCache, ctx, identifier, () => deps.api.actorFeatured(identifier));
  const featuredTagsFor = (ctx: RequestContext<void>, identifier: string) =>
    cachedByRequest(featuredTagsCache, ctx, identifier, () => deps.api.actorFeaturedTags(identifier));
  const repliesFirst = (ctx: RequestContext<void>, objectId: string) =>
    cachedByRequest(repliesMetaCache, ctx, objectId, () => deps.api.structuredObjectCollection(objectId, "replies"));

  const objectOwnerId = async (id: string): Promise<string | null> => {
    if (!PUBLIC_ID.test(id)) return null;
    const note = await deps.api.note(id);
    if (note?.state === "found") return note.record.portable_did === null || !isPubliclyFetchableVisibility(note.record.visibility) ? null : note.record.actor_public_id;
    const obj = await deps.api.object(id);
    if (obj?.state === "found") return obj.record.portable_did === null ? null : obj.record.actor_public_id;
    return null;
  };

  // Followers dispatcher: when actor.hide_collections is true, anonymous public reads see totalItems only (RD9); when false, public reads paginate followers; signed ?base-url= requests always receive matching-origin followers for FEP-8fcf sync; internal deliveries always receive all permitted recipients.
  builder
    .setFollowersDispatcher("/ap/actors/{identifier}/followers", async (ctx, identifier, cursor, filter) => {
      if (!isCollectionActorId(identifier)) return null;
      if (!("request" in ctx)) {
        const recipients = await deps.deliveryRecipients(identifier);
        return { items: filter ? recipients.filter((recipient) => recipient.id !== null && haveSameAuthority(recipient.id, filter)) : recipients };
      }
      const reqCtx = ctx as RequestContext<void>;
      const meta = await collectionActorMeta(reqCtx, identifier);
      if (meta === null) return null;
      if (filter !== undefined) {
        let documentLoader = await reqCtx.getDocumentLoader({ identifier }).catch(() => reqCtx.documentLoader);
        if (documentLoader === reqCtx.documentLoader) {
          documentLoader = await reqCtx.getDocumentLoader({ identifier: SERVER_ACTOR_ID }).catch(() => reqCtx.documentLoader);
        }
        const signer = await reqCtx.getSignedKeyOwner({ documentLoader });
        if (signer === null || signer.id === null || !haveSameAuthority(signer.id, filter)) return { items: [] };
        const recipients = await deps.deliveryRecipients(identifier);
        return { items: recipients.filter((recipient) => recipient.id !== null && haveSameAuthority(recipient.id, filter)) };
      }
      if (meta.hideCollections) return cursor === null ? { items: [] } : null;
      if (cursor !== null && cursor !== "" && !PUBLIC_ID.test(cursor)) return null;
      const page = await deps.api.followers(identifier, { limit: COLLECTION_PAGE_SIZE, maxId: cursor || undefined });
      if (page === null) return null;
      return {
        items: page.items.map((item) => ({
          id: new URL(item.actor_iri),
          inboxId: new URL(item.inbox_iri),
          endpoints: item.shared_inbox_iri === null ? null : { sharedInbox: new URL(item.shared_inbox_iri) },
        })),
        nextCursor: page.next_max_id,
      };
    })
    .setFirstCursor(async (ctx, identifier, filter) => {
      if (!isCollectionActorId(identifier) || filter !== undefined) return null;
      const meta = await collectionActorMeta(ctx, identifier);
      if (meta === null || meta.hideCollections) return null;
      return "";
    })
    .setCounter(async (ctx, identifier, filter) => {
      if (!isCollectionActorId(identifier) || filter !== undefined) return null;
      return (await followersFirst(ctx, identifier))?.total ?? null;
    });

  // Following collection shows totalItems only when actor.hide_collections is true (RD9); otherwise paginates accepted follows.
  builder
    .setFollowingDispatcher("/ap/actors/{identifier}/following", async (ctx, identifier, cursor) => {
      if (!PUBLIC_ID.test(identifier) || (cursor !== null && cursor !== "" && !PUBLIC_ID.test(cursor))) return null;
      const actor = await actorFor(ctx, identifier);
      if (actor === null) return null;
      if (actor.hide_collections) return cursor === null ? { items: [] } : null;
      const page = await deps.api.following(identifier, { limit: COLLECTION_PAGE_SIZE, maxId: cursor || undefined });
      if (page === null) return null;
      return {
        items: page.items.map((item) => new URL(item.actor_iri)),
        nextCursor: page.next_max_id,
      };
    })
    .setFirstCursor(async (ctx, identifier) => {
      if (!PUBLIC_ID.test(identifier)) return null;
      const actor = await actorFor(ctx, identifier);
      if (actor === null || actor.hide_collections) return null;
      return "";
    })
    .setCounter(async (ctx, identifier) => {
      if (!PUBLIC_ID.test(identifier)) return null;
      return (await followingFirst(ctx, identifier))?.total ?? null;
    });

  builder
    .setOutboxDispatcher("/ap/actors/{identifier}/outbox", async (ctx, identifier, cursor) => {
      // Empty cursor selects the first (newest) page; otherwise cursor is an upper exclusive numeric object ID.
      if (!isCollectionActorId(identifier) || (cursor !== null && cursor !== "" && !PUBLIC_ID.test(cursor))) return null;
      const page = await deps.api.actorOutbox(identifier, { limit: OUTBOX_PAGE_SIZE, maxId: cursor || undefined });
      if (page === null) return null;
      const actorRecord: ActorRecord | null = identifier === SCRIPTORIUM_ACTOR_ID ? null : await deps.api.actor(identifier);
      const didKey = actorRecord?.portable_did ? await deps.didKey(identifier) : null;
      const actorUri = actorRecord ? compatibleActorId(actorRecord, () => ctx.getActorUri(identifier)) : ctx.getActorUri(identifier);
      const followersUri = actorRecord ? compatibleActorSubId(actorRecord, "/followers", () => ctx.getFollowersUri(identifier)) : ctx.getFollowersUri(identifier);
      const audience = { actor: actorUri, to: PUBLIC_COLLECTION, cc: followersUri };
      const items = await Promise.all(page.items.map(async (item) => {
        const objectUri = compatibleObjectId(actorRecord?.portable_did ?? null, null, item.id, actorRecord?.gateways ?? [], () => ctx.getObjectUri(ASObject, { id: item.id }));
        const activity = new Create({ id: new URL("#create", objectUri), object: objectUri, published: instant(item.published_at), ...audience });
        return await signIfPortable(activity, didKey, ctx.contextLoader);
      }));
      return { items, nextCursor: page.next_max_id };
    })
    .setFirstCursor(async (ctx, identifier) => (isCollectionActorId(identifier) && (await outboxFirst(ctx, identifier)) !== null ? "" : null))
    .setLastCursor(async (ctx, identifier) => {
      if (!isCollectionActorId(identifier)) return null;
      const page = await outboxFirst(ctx, identifier);
      if (page === null) return null;
      if (page.total <= OUTBOX_PAGE_SIZE || page.items.length === 0) return "";
      const oldest = await deps.api.actorOutbox(identifier, { limit: 1, minId: "1" });
      if (oldest === null || oldest.items.length === 0) return "";
      return String(BigInt(oldest.items[0].id) + 1n);
    })
    .setCounter(async (ctx, identifier) => {
      if (!isCollectionActorId(identifier)) return null;
      return (await outboxFirst(ctx, identifier))?.total ?? null;
    });

  builder
    .setFeaturedDispatcher("/ap/actors/{identifier}/featured", async (ctx, identifier) => {
      if (!PUBLIC_ID.test(identifier)) return null;
      const featured = await featuredFor(ctx, identifier);
      if (featured === null) return null;
      const actor = await deps.api.actor(identifier);
      const didKey = actor?.portable_did ? await deps.didKey(identifier) : null;
      const items: (ReturnType<typeof buildArticle> | ReturnType<typeof buildNote>)[] = [];
      for (const entry of featured.items) {
        if (entry.kind === "object") {
          const res = await deps.api.object(entry.id);
          if (res?.state === "found") items.push(await signIfPortable(buildArticle(ctx, res.record, actor), didKey, ctx.contextLoader));
        } else {
          const res = await deps.api.note(entry.id);
          if (res?.state === "found" && isPubliclyFetchableVisibility(res.record.visibility)) {
            const built = await withNoteAttachmentMetadata(buildNote(ctx, res.record, knownMentions(res.record), actor), res.record.attachments, { contextLoader: ctx.contextLoader });
            items.push(built instanceof Note ? await signWithExtensionJsonLd(built, Note, didKey, ctx.contextLoader) : await signIfPortable(built, didKey, ctx.contextLoader));
          }
        }
      }
      return { items };
    })
    .setCounter(async (ctx, identifier) => {
      if (!PUBLIC_ID.test(identifier)) return null;
      return (await featuredFor(ctx, identifier))?.total ?? null;
    });

  builder
    .setFeaturedTagsDispatcher("/ap/actors/{identifier}/tags", async (ctx, identifier) => {
      if (!PUBLIC_ID.test(identifier)) return null;
      const page = await featuredTagsFor(ctx, identifier);
      if (page === null) return null;
      return { items: page.items.map((tag) => new Hashtag({ href: new URL(tag.href), name: `#${tag.name}` })) };
    })
    .setCounter(async (ctx, identifier) => {
      if (!PUBLIC_ID.test(identifier)) return null;
      return (await featuredTagsFor(ctx, identifier))?.total ?? null;
    });

  // Object collections: replies, likes, shares served via Fedify setOrderedCollectionDispatcher with ?cursor= (FN5).
  builder
    .setOrderedCollectionDispatcher("object-replies", ASObject, "/ap/objects/{id}/replies", async (_ctx, values, cursor) => {
      if (!PUBLIC_ID.test(values.id)) return null;
      if (cursor !== null && !/^[0-9]{1,6}$/.test(cursor)) return null;
      const page = await deps.api.structuredObjectCollection(values.id, "replies", cursor);
      if (page === null) return null;
      return {
        // Reference items by IRI so portable collections do not embed unsigned stub objects under FEP-ef61.
        items: page.items.map((item) => new URL(item) as unknown as ASObject),
        prevCursor: page.prev_cursor,
        nextCursor: page.next_cursor,
      };
    })
    .setFirstCursor(async (ctx, values) => (PUBLIC_ID.test(values.id) && (await repliesFirst(ctx, values.id)) !== null ? "0" : null))
    .setCounter(async (ctx, values) => {
      if (!PUBLIC_ID.test(values.id)) return null;
      return (await repliesFirst(ctx, values.id))?.total ?? null;
    })
    .mapPortableOwner((_ctx, values) => objectOwnerId(values.id));

  for (const name of ["likes", "shares"] as const) {
    builder
      .setOrderedCollectionDispatcher(`object-${name}`, ASObject, `/ap/objects/{id}/${name}`, async (_ctx, values, cursor) => {
        if (!PUBLIC_ID.test(values.id) || cursor !== null) return null;
        const page = await deps.api.structuredObjectCollection(values.id, name);
        return page === null ? null : { items: [] };
      })
      .setCounter(async (_ctx, values) => {
        if (!PUBLIC_ID.test(values.id)) return null;
        return (await deps.api.structuredObjectCollection(values.id, name))?.total ?? null;
      })
      .mapPortableOwner((_ctx, values) => objectOwnerId(values.id));
  }
}
