// Standard ActivityPub collection dispatchers: followers (with signed ?base-url= FEP-8fcf sync), following, outbox, featured, featuredTags, and object replies/likes/shares (FN5/FN6).

import type { FederationBuilder, RequestContext } from "@fedify/fedify";
import { Create, Hashtag, Object as ASObject, PUBLIC_COLLECTION, type Recipient } from "@fedify/fedify/vocab";
import { instant, PUBLIC_ID } from "./actors.ts";
import type { ActorFeaturedPage, ActorFeaturedTagsPage, ActorOutboxPage, InternalApi, StructuredObjectCollection } from "./internal_api.ts";
import { buildNote, knownMentions, withNoteAttachmentMetadata } from "./notes.ts";
import { buildArticle } from "./objects.ts";

export const OUTBOX_PAGE_SIZE = 20;

export interface CollectionBuilderDeps {
  api: InternalApi;
  deliveryRecipients: (identifier: string) => Promise<Recipient[]>;
}

export function registerCollections(builder: FederationBuilder<void>, deps: CollectionBuilderDeps): void {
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

  const outboxFirst = (ctx: RequestContext<void>, identifier: string) =>
    cachedByRequest(outboxMetaCache, ctx, identifier, () => deps.api.actorOutbox(identifier, { limit: 1 }));
  const featuredFor = (ctx: RequestContext<void>, identifier: string) =>
    cachedByRequest(featuredCache, ctx, identifier, () => deps.api.actorFeatured(identifier));
  const featuredTagsFor = (ctx: RequestContext<void>, identifier: string) =>
    cachedByRequest(featuredTagsCache, ctx, identifier, () => deps.api.actorFeaturedTags(identifier));
  const repliesFirst = (ctx: RequestContext<void>, objectId: string) =>
    cachedByRequest(repliesMetaCache, ctx, objectId, () => deps.api.structuredObjectCollection(objectId, "replies"));

  // Followers dispatcher: anonymous public reads see totalItems only (empty items); signed ?base-url= requests receive matching-origin followers for FEP-8fcf sync; internal deliveries receive all permitted recipients.
  builder
    .setFollowersDispatcher("/ap/actors/{identifier}/followers", async (ctx, identifier, _cursor, filter) => {
      if (!PUBLIC_ID.test(identifier)) return null;
      if (!("request" in ctx)) {
        const recipients = await deps.deliveryRecipients(identifier);
        return { items: filter ? recipients.filter((recipient) => recipient.id?.origin === filter.origin) : recipients };
      }
      if ((await deps.api.actor(identifier)) === null) return null;
      if (filter === undefined) return { items: [] };
      const signer = await (ctx as RequestContext<void>).getSignedKeyOwner();
      if (signer === null || signer.id === null || signer.id.origin !== filter.origin) return { items: [] };
      const recipients = await deps.deliveryRecipients(identifier);
      return { items: recipients.filter((recipient) => recipient.id?.origin === filter.origin) };
    })
    .setCounter(async (_ctx, identifier, filter) => {
      if (!PUBLIC_ID.test(identifier) || filter !== undefined) return null;
      return (await deps.api.followers(identifier, { limit: 1 }))?.total ?? null;
    });

  // Following collection shows totalItems only (design Section 5.1 rule 7, RD9).
  builder
    .setFollowingDispatcher("/ap/actors/{identifier}/following", async (_ctx, identifier) => {
      if (!PUBLIC_ID.test(identifier)) return null;
      return (await deps.api.following(identifier)) === null ? null : { items: [] };
    })
    .setCounter(async (_ctx, identifier) => {
      if (!PUBLIC_ID.test(identifier)) return null;
      return (await deps.api.following(identifier))?.total ?? null;
    });

  builder
    .setOutboxDispatcher("/ap/actors/{identifier}/outbox", async (ctx, identifier, cursor) => {
      // Empty cursor selects the first (newest) page; otherwise cursor is an upper exclusive numeric object ID.
      if (!PUBLIC_ID.test(identifier) || (cursor !== null && cursor !== "" && !PUBLIC_ID.test(cursor))) return null;
      const page = await deps.api.actorOutbox(identifier, { limit: OUTBOX_PAGE_SIZE, maxId: cursor || undefined });
      if (page === null) return null;
      const audience = { actor: ctx.getActorUri(identifier), to: PUBLIC_COLLECTION, cc: ctx.getFollowersUri(identifier) };
      const items = page.items.map((item) => {
        const objectUri = ctx.getObjectUri(ASObject, { id: item.id });
        return new Create({ id: new URL("#create", objectUri), object: objectUri, published: instant(item.published_at), ...audience });
      });
      return { items, nextCursor: page.next_max_id };
    })
    .setFirstCursor(async (ctx, identifier) => (PUBLIC_ID.test(identifier) && (await outboxFirst(ctx, identifier)) !== null ? "" : null))
    .setLastCursor(async (ctx, identifier) => {
      if (!PUBLIC_ID.test(identifier)) return null;
      const page = await outboxFirst(ctx, identifier);
      if (page === null) return null;
      if (page.total <= OUTBOX_PAGE_SIZE || page.items.length === 0) return "";
      const oldest = await deps.api.actorOutbox(identifier, { limit: 1, minId: "1" });
      if (oldest === null || oldest.items.length === 0) return "";
      return String(BigInt(oldest.items[0].id) + 1n);
    })
    .setCounter(async (ctx, identifier) => {
      if (!PUBLIC_ID.test(identifier)) return null;
      return (await outboxFirst(ctx, identifier))?.total ?? null;
    });

  builder
    .setFeaturedDispatcher("/ap/actors/{identifier}/featured", async (ctx, identifier) => {
      if (!PUBLIC_ID.test(identifier)) return null;
      const featured = await featuredFor(ctx, identifier);
      if (featured === null) return null;
      const items: (ReturnType<typeof buildArticle> | ReturnType<typeof buildNote>)[] = [];
      for (const entry of featured.items) {
        if (entry.kind === "object") {
          const res = await deps.api.object(entry.id);
          if (res?.state === "found") items.push(buildArticle(ctx, res.record));
        } else {
          const res = await deps.api.note(entry.id);
          if (res?.state === "found") items.push(await withNoteAttachmentMetadata(buildNote(ctx, res.record, knownMentions(res.record)), res.record.attachments, { contextLoader: ctx.contextLoader }));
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
        items: page.items.map((item) => new ASObject({ id: new URL(item) })),
        prevCursor: page.prev_cursor,
        nextCursor: page.next_cursor,
      };
    })
    .setFirstCursor(async (ctx, values) => (PUBLIC_ID.test(values.id) && (await repliesFirst(ctx, values.id)) !== null ? "0" : null))
    .setCounter(async (ctx, values) => {
      if (!PUBLIC_ID.test(values.id)) return null;
      return (await repliesFirst(ctx, values.id))?.total ?? null;
    });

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
      });
  }
}
