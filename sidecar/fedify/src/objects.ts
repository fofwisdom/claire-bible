// Object dispatchers for published KB documents (Article), own Notes, native Tombstones, and FEP-044f QuoteAuthorizations (FN3/FN6).

import type { Context, FederationBuilder, RequestContext } from "@fedify/fedify";
import { Article, LanguageString, Note, Object as ASObject, PUBLIC_COLLECTION, QuoteAuthorization, Tombstone } from "@fedify/fedify/vocab";
import { instant, PUBLIC_ID } from "./actors.ts";
import type { InternalApi, ObjectRecord } from "./internal_api.ts";
import { buildNote, knownMentions, withNoteAttachmentMetadata } from "./notes.ts";
import { objectCollections } from "./object_collections.ts";
import { type ActorIdentity, buildQuoteAuthorization, quoteInteractionPolicy } from "./quotes.ts";
import { compatibleActorId, compatibleActorSubId, compatibleObjectId, type DidKeyMaterial, signIfPortable, signWithExtensionJsonLd } from "./portable.ts";
import { renditionFields, withRenditionFields } from "./renditions.ts";

export function articleUri(ctx: Context<void>, record: Pick<ObjectRecord, "public_id" | "portable_did" | "portable_path">, actor: ActorIdentity | null = null): URL {
  return compatibleObjectId(record.portable_did, record.portable_path, record.public_id, actor?.gateways ?? [], () => ctx.getObjectUri(ASObject, { id: record.public_id }));
}

export function buildArticle(ctx: Context<void>, record: ObjectRecord, actor: ActorIdentity | null = null, referenceCollections = false): Article {
  const id = articleUri(ctx, record, actor);
  const attribution = actor ? compatibleActorId(actor, () => ctx.getActorUri(record.actor_public_id)) : ctx.getActorUri(record.actor_public_id);
  const followers = actor ? compatibleActorSubId(actor, "/followers", () => ctx.getFollowersUri(record.actor_public_id)) : ctx.getFollowersUri(record.actor_public_id);
  return new Article({
    id,
    ...objectCollections(id, record, referenceCollections),
    attribution,
    names: record.name_language === null ? [record.name] : [record.name, new LanguageString(record.name, record.name_language)],
    // Mastodon shows the summary of an Article under its title, not as a content warning (PUBLISH_VIEW_AND_PREVIEW_DESIGN.md PV2).
    ...(record.summary === null ? {} : { summaries: record.content_language === null ? [record.summary] : [record.summary, new LanguageString(record.summary, record.content_language)] }),
    contents: record.content_language === null ? [record.content] : [record.content, new LanguageString(record.content, record.content_language)],
    url: record.url === null ? null : new URL(record.url),
    published: instant(record.published_at),
    updated: instant(record.updated_at),
    to: PUBLIC_COLLECTION,
    cc: followers,
    interactionPolicy: quoteInteractionPolicy(ctx, record.actor_public_id, "public", actor),
  });
}

export interface ObjectBuilderDeps {
  api: InternalApi;
  didKey: (identifier: string) => Promise<DidKeyMaterial | null>;
}

export function registerObjects(builder: FederationBuilder<void>, deps: ObjectBuilderDeps): void {
  const goneUri = (ctx: RequestContext<void>, id: string) => (ctx.portableRequest ? ctx.portableRequest.id : ctx.getObjectUri(ASObject, { id }));

  // Single dispatcher for published documents (Article) and own notes (Note) sharing one numeric ID space (RT7).
  builder
    .setObjectDispatcher(ASObject, "/ap/objects/{id}", async (ctx, values) => {
      if (!PUBLIC_ID.test(values.id)) return null;
      const result = await deps.api.object(values.id);
      if (result === null) {
        const note = await deps.api.note(values.id);
        if (note === null) return null;
        if (note.state === "gone") {
          return new Tombstone({ id: goneUri(ctx, values.id), formerType: Note, deleted: instant(note.gone_at) });
        }
        const actor = note.record.portable_did === null ? null : await deps.api.actor(note.record.actor_public_id);
        const didKey = note.record.portable_did === null ? null : await deps.didKey(note.record.actor_public_id);
        const built = await withNoteAttachmentMetadata(buildNote(ctx, note.record, knownMentions(note.record), actor), note.record.attachments, { contextLoader: ctx.contextLoader });
        return built instanceof Note ? await signWithExtensionJsonLd(built, Note, didKey, ctx.contextLoader) : await signIfPortable(built, didKey, ctx.contextLoader);
      }
      if (result.state === "gone") {
        return new Tombstone({ id: goneUri(ctx, values.id), formerType: Article, deleted: instant(result.gone_at) });
      }
      const actor = result.record.portable_did === null ? null : await deps.api.actor(result.record.actor_public_id);
      const didKey = result.record.portable_did === null ? null : await deps.didKey(result.record.actor_public_id);
      const id = articleUri(ctx, result.record, actor);
      const renditionUrl = (publicId: string) => compatibleObjectId(result.record.portable_did, null, publicId, actor?.gateways ?? [], () => ctx.getObjectUri(ASObject, { id: publicId }));
      const built = await withRenditionFields(buildArticle(ctx, result.record, actor), renditionFields(id, result.record, renditionUrl), { contextLoader: ctx.contextLoader });
      return await signWithExtensionJsonLd(built, Article, didKey, ctx.contextLoader);
    })
    .authorize(() => true);

  // Approved FEP-044f QuoteAuthorization without embedded quoting object; revoked authorizations return 410 Tombstone.
  builder
    .setObjectDispatcher(QuoteAuthorization, "/ap/quote-authorizations/{id}", async (ctx, values) => {
      if (!PUBLIC_ID.test(values.id)) return null;
      const result = await deps.api.quoteAuthorization(values.id);
      if (result === null) return null;
      if (result.state === "gone") {
        const id = ctx.portableRequest ? ctx.portableRequest.id : ctx.getObjectUri(QuoteAuthorization, { id: values.id });
        return new Tombstone({ id, formerType: QuoteAuthorization, deleted: instant(result.gone_at) });
      }
      const actor = await deps.api.actor(result.record.actor_public_id);
      const didKey = actor?.portable_did ? await deps.didKey(result.record.actor_public_id) : null;
      const targetNote = actor?.portable_did ? await deps.api.note(result.record.object_public_id) : null;
      const targetPath = targetNote?.state === "found" ? targetNote.record.portable_path : null;
      const built = buildQuoteAuthorization(ctx, result.record, actor, targetPath);
      return await signIfPortable(built, didKey, ctx.contextLoader);
    })
    .authorize(() => true);
}
