// Object dispatchers for published KB documents (Article), own Notes, native Tombstones, and FEP-044f QuoteAuthorizations (FN3/FN6).

import type { Context, FederationBuilder } from "@fedify/fedify";
import { Article, LanguageString, Note, Object as ASObject, PUBLIC_COLLECTION, QuoteAuthorization, Tombstone } from "@fedify/fedify/vocab";
import { instant, PUBLIC_ID } from "./actors.ts";
import type { InternalApi, ObjectRecord } from "./internal_api.ts";
import { buildNote, knownMentions, withNoteAttachmentMetadata } from "./notes.ts";
import { objectCollections } from "./object_collections.ts";
import { buildQuoteAuthorization, quoteInteractionPolicy } from "./quotes.ts";
import { renditionFields, withRenditionFields } from "./renditions.ts";

export function buildArticle(ctx: Context<void>, record: ObjectRecord): Article {
  const id = ctx.getObjectUri(ASObject, { id: record.public_id });
  return new Article({
    id,
    ...objectCollections(id, record),
    attribution: ctx.getActorUri(record.actor_public_id),
    names: record.name_language === null ? [record.name] : [record.name, new LanguageString(record.name, record.name_language)],
    // Mastodon shows the summary of an Article under its title, not as a content warning (PUBLISH_VIEW_AND_PREVIEW_DESIGN.md PV2).
    ...(record.summary === null ? {} : { summaries: record.content_language === null ? [record.summary] : [record.summary, new LanguageString(record.summary, record.content_language)] }),
    contents: record.content_language === null ? [record.content] : [record.content, new LanguageString(record.content, record.content_language)],
    url: record.url === null ? null : new URL(record.url),
    published: instant(record.published_at),
    updated: instant(record.updated_at),
    to: PUBLIC_COLLECTION,
    cc: ctx.getFollowersUri(record.actor_public_id),
    interactionPolicy: quoteInteractionPolicy(ctx, record.actor_public_id, "public"),
  });
}

export interface ObjectBuilderDeps {
  api: InternalApi;
}

export function registerObjects(builder: FederationBuilder<void>, deps: ObjectBuilderDeps): void {
  // Single dispatcher for published documents (Article) and own notes (Note) sharing one numeric ID space (RT7).
  builder.setObjectDispatcher(ASObject, "/ap/objects/{id}", async (ctx, values) => {
    if (!PUBLIC_ID.test(values.id)) return null;
    const result = await deps.api.object(values.id);
    if (result === null) {
      const note = await deps.api.note(values.id);
      if (note === null) return null;
      if (note.state === "gone") {
        return new Tombstone({ id: ctx.getObjectUri(ASObject, { id: values.id }), formerType: Note, deleted: instant(note.gone_at) });
      }
      return await withNoteAttachmentMetadata(buildNote(ctx, note.record, knownMentions(note.record)), note.record.attachments, { contextLoader: ctx.contextLoader });
    }
    if (result.state === "gone") {
      return new Tombstone({ id: ctx.getObjectUri(ASObject, { id: values.id }), formerType: Article, deleted: instant(result.gone_at) });
    }
    const id = ctx.getObjectUri(ASObject, { id: result.record.public_id });
    return await withRenditionFields(buildArticle(ctx, result.record), renditionFields(id, result.record, (publicId) => ctx.getObjectUri(ASObject, { id: publicId })), { contextLoader: ctx.contextLoader });
  });

  // Approved FEP-044f QuoteAuthorization without embedded quoting object; revoked authorizations return 410 Tombstone.
  builder.setObjectDispatcher(QuoteAuthorization, "/ap/quote-authorizations/{id}", async (ctx, values) => {
    if (!PUBLIC_ID.test(values.id)) return null;
    const result = await deps.api.quoteAuthorization(values.id);
    if (result === null) return null;
    if (result.state === "gone") {
      return new Tombstone({ id: ctx.getObjectUri(QuoteAuthorization, { id: values.id }), formerType: QuoteAuthorization, deleted: instant(result.gone_at) });
    }
    return buildQuoteAuthorization(ctx, result.record);
  });
}
