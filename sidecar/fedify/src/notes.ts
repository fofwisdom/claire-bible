// Outbound interactions of the sidecar (FEDERATION_REMOTE_READING_DESIGN.md Sections 5.2 and 5.4, contract 1.6, unit FP4-9): the Note of an own note, and the handoff of the tasks note, update_note, delete_note, like, undo_like, announce, and undo_announce.
//
// Rules of this module:
// - Claire is canonical. The HTML of a note comes from Claire, made from plain text and sanitized. The sidecar adds the addressing, the tags, and the language map.
// - A note is public: `to` is the public collection, `cc` has the followers collection, the mentioned actors, and the group of the thread. A reply has `inReplyTo`. The Mention tags are the mentions of the content only; the author of the parent of a reply gets the activity in its inbox also without a mention (owner decision 2026-12-02, `recipients` of the task).
// - A handle without an actor IRI is resolved with WebFinger. A handle that does not resolve, or an actor on a blocked domain, gets no tag and no delivery; the note is sent without it. The resolved actors go to Claire with the acknowledgement.
// - With a language, the Note has `content` and `contentMap` (RT8), and a content warning has `summary` and `summaryMap`. The options of a poll and the attachments have no `nameMap`: a vote gives the `name` of an option.
// - Each activity has a stable ID, so that a second handoff of the same task makes the same activity: {object}#create, {object}#updates/{ms}, {object}#delete, {actor}#likes/{n}, {actor}#announces/{n}, and {...}/undo for the Undo of the last two.
// - A fetch of a remote actor is signed with the key of the actor (servers with authorized fetch).
// - A server that is unavailable gets no delivery (FEDERATED_SERVER_MANAGEMENT_DESIGN.md Section 7.3, contract 1.29). An actor on such a server is not looked up and is not a recipient. An action whose target is on such a server is rejected with `server_unavailable` (decision A8): a like or its Undo, a new reply, and an answer to a quote request. A boost, an edit, and a delete still go to the other recipients.
// - Quotes (contract 1.7, unit FP4-9Q, quotes.ts): a Note has canQuote from its quote policy, `quote` (with `quoteUrl`) while its quote waits or is approved, and `quoteAuthorization` for an approved quote. A quote_request task sends QuoteRequest to the author of the quoted object and then Create of the note. The tasks quote_authorize, quote_reject, and quote_revoke answer the request of a remote actor.

import type { Context, DocumentLoader } from "@fedify/fedify";
import { type Activity, type Actor, Announce, Audio, Collection, Create, Delete, Hashtag, Image, isActor, LanguageString, Like, Mention, Note, Object as ASObject, PUBLIC_COLLECTION, Question, type Recipient, Tombstone, Translation, Undo, Update, Video } from "@fedify/fedify/vocab";
import { type InteractionTask, type InternalApi, isPubliclyFetchableVisibility, type NoteAttachment, type NoteRecord, type PublishedTranslation, type ResolvedMention } from "./internal_api.ts";
import { type ActorIdentity, buildQuoteAnswer, buildQuoteRequest, quoteInteractionPolicy } from "./quotes.ts";
import { objectCollections } from "./object_collections.ts";
import { compatibleActorId, compatibleActorSubId, compatibleHashlinkUrl, compatibleObjectId, type DidKeyMaterial, httpHostOf, signIfPortable } from "./portable.ts";
import { logWarn } from "./log.ts";

// The parts of the Sidecar that this module uses.
export interface InteractionDeps {
  api: InternalApi;
  didKey(identifier: string): Promise<DidKeyMaterial | null>;
  // True when a blocked domain applies to the host.
  isBlocked(host: string): Promise<boolean>;
  // True when the host is in the list of the servers that get no delivery: an exact host.
  isUnavailable(host: string): Promise<boolean>;
  // The followers of an actor that can get a delivery.
  deliveryRecipients(identifier: string): Promise<Recipient[]>;
}

// A mention that has an actor IRI: it becomes a Mention tag and an entry of `cc`.
export interface NoteMention {
  handle: string | null;
  iri: string;
}

// The error code of a task whose target is on a server that gets no delivery.
export const SERVER_UNAVAILABLE = "server_unavailable";

// The host of the address of an actor: an IRI, or a handle (`@name@host`, `name@host`, `acct:name@host`). Null when the text is not one of them.
export function actorAddressHost(target: string): string | null {
  const handle = /^(?:acct:)?@?[^@\s/]+@([^@\s/]+)$/i.exec(target);
  try {
    const url = new URL(handle === null ? target : `https://${handle[1]}`);
    return url.protocol === "https:" || url.protocol === "http:" ? url.hostname.toLowerCase() : null;
  } catch {
    return null;
  }
}

function instant(seconds: number): Temporal.Instant {
  return Temporal.Instant.fromEpochMilliseconds(Math.round(seconds * 1000));
}

// The ID of an own note: Compatible Identifier on the actor gateway, else classic object path (RT7).
export function noteUri(ctx: Context<void>, record: Pick<NoteRecord, "public_id" | "actor_public_id" | "portable_did" | "portable_path">, actor: ActorIdentity | null = null): URL {
  return compatibleObjectId(record.portable_did ?? actor?.portable_did ?? null, record.portable_path, record.public_id, actor?.gateways ?? [], () => ctx.getObjectUri(ASObject, { id: record.public_id }));
}

// The mentions of a record that have an actor IRI. The object path uses them: it makes no network request.
export function knownMentions(record: NoteRecord): NoteMention[] {
  return record.mentions.filter((m): m is NoteMention => m.iri !== null);
}

export const MAX_NOTE_ATTACHMENTS = 4;
const TOOT_ATTACHMENT_CONTEXT = { blurhash: "toot:blurhash", focalPoint: "toot:focalPoint" };

function mediaDuration(seconds: number | null): Temporal.Duration | null {
  if (seconds === null || !Number.isFinite(seconds) || seconds <= 0) return null;
  return Temporal.Duration.from({ milliseconds: Math.round(seconds * 1000) });
}

export function buildFep22cdTranslations(translations: readonly PublishedTranslation[]): Translation[] {
  return translations.map((t) => new Translation({
    language: new Intl.Locale(t.language),
    translator: new URL(t.translator_iri),
    sourceUpdated: Temporal.Instant.from(t.source_updated),
    ...(t.url ? { url: new URL(t.url) } : {}),
  }));
}

function attachmentObject(attachment: NoteAttachment, index: number, portableDid: string | null, gateways: readonly string[], record: Pick<NoteRecord, "visibility" | "language" | "translations">): Image | Video | Audio {
  const publiclyFetchable = isPubliclyFetchableVisibility(record.visibility);
  const hashlinkUrl = publiclyFetchable ? compatibleHashlinkUrl(portableDid, attachment.digest_multibase, gateways) : null;
  const url = hashlinkUrl ?? new URL(attachment.url);
  const digest = publiclyFetchable && hashlinkUrl !== null && attachment.digest_multibase !== null ? { digestMultibase: attachment.digest_multibase } : {};
  const duration = mediaDuration(attachment.duration);
  const posterHashlink = publiclyFetchable && attachment.poster_url !== null ? compatibleHashlinkUrl(portableDid, attachment.poster_digest_multibase, gateways) : null;
  const icon = attachment.poster_url === null ? null : new Image({
    url: posterHashlink ?? new URL(attachment.poster_url),
    mediaType: "image/jpeg",
    ...(publiclyFetchable && posterHashlink !== null && attachment.poster_digest_multibase !== null ? { digestMultibase: attachment.poster_digest_multibase } : {}),
  });
  let nameField: { name: string | null } | { names: (string | LanguageString)[] } = { name: attachment.name };
  if (publiclyFetchable && record.translations.length > 0 && attachment.name !== null) {
    const names: (string | LanguageString)[] = [attachment.name];
    if (record.language !== null) names.push(new LanguageString(attachment.name, record.language));
    for (const tr of record.translations) {
      const trName = tr.attachment_names[index];
      if (trName !== undefined && trName !== null && trName.trim() !== "" && tr.language !== record.language) {
        names.push(new LanguageString(trName, tr.language));
      }
    }
    nameField = { names };
  }
  if (attachment.kind === "video") {
    return new Video({ url, mediaType: attachment.media_type, ...nameField, width: attachment.width, height: attachment.height, duration, icon, ...digest });
  }
  if (attachment.kind === "audio") {
    return new Audio({ url, mediaType: attachment.media_type, ...nameField, duration, icon, ...digest });
  }
  return new Image({ url, mediaType: attachment.media_type, ...nameField, width: attachment.width, height: attachment.height, ...digest });
}

// The Note or Question of an own note. The same form is in the delivery and at the object path.
export function buildNote(ctx: Context<void>, record: NoteRecord, mentions: NoteMention[], actor: ActorIdentity | null = null, referenceCollections = false): Note | Question {
  const id = noteUri(ctx, record, actor);
  const attribution = actor ? compatibleActorId(actor, () => ctx.getActorUri(record.actor_public_id)) : ctx.getActorUri(record.actor_public_id);
  const followers = actor ? compatibleActorSubId(actor, "/followers", () => ctx.getFollowersUri(record.actor_public_id)) : ctx.getFollowersUri(record.actor_public_id);
  const publiclyFetchable = isPubliclyFetchableVisibility(record.visibility);
  const publishTranslations = publiclyFetchable && record.translations.length > 0;
  const mentionUrls = mentions.map((m) => new URL(m.iri));
  const addressing = (() => {
    if (record.visibility === "public") {
      const ccs = [followers, ...mentionUrls];
      if (record.audience !== null) ccs.push(new URL(record.audience));
      return { to: PUBLIC_COLLECTION, ccs, audience: record.audience === null ? null : new URL(record.audience) };
    }
    if (record.visibility === "unlisted") {
      const ccs = [PUBLIC_COLLECTION, ...mentionUrls];
      if (record.audience !== null) ccs.push(new URL(record.audience));
      return { to: followers, ccs, audience: record.audience === null ? null : new URL(record.audience) };
    }
    if (record.visibility === "followers") {
      const ccs = [...mentionUrls];
      if (record.audience !== null) ccs.push(new URL(record.audience));
      return { to: followers, ccs, audience: record.audience === null ? null : new URL(record.audience) };
    }
    if (record.visibility === "direct") {
      return { tos: record.direct_recipients.map((iri) => new URL(iri)), ccs: [] as URL[], audience: null };
    }
    const kbUrl = record.target_kb_iri !== null ? new URL(record.target_kb_iri) : null;
    return { tos: kbUrl !== null ? [kbUrl] : [], ccs: [] as URL[], audience: kbUrl };
  })();
  const contents: (string | LanguageString)[] = record.language === null ? [record.content] : [record.content, new LanguageString(record.content, record.language)];
  if (publishTranslations) {
    for (const tr of record.translations) {
      if (tr.content_html !== "" && tr.language !== record.language) {
        contents.push(new LanguageString(tr.content_html, tr.language));
      }
    }
  }
  const summaryProps = (() => {
    if (record.summary === null || (record.language === null && !publishTranslations)) {
      return { summary: record.summary };
    }
    const summaries: (string | LanguageString)[] = [record.summary];
    if (record.language !== null) summaries.push(new LanguageString(record.summary, record.language));
    if (publishTranslations) {
      for (const tr of record.translations) {
        if (tr.summary !== null && tr.summary !== "" && tr.language !== record.language) {
          summaries.push(new LanguageString(tr.summary, tr.language));
        }
      }
    }
    return { summaries };
  })();
  const common = {
    id,
    // replies, likes, and shares (phase E6).
    ...objectCollections(id, record, referenceCollections),
    attribution,
    contents,
    ...summaryProps,
    sensitive: record.sensitive,
    replyTarget: record.in_reply_to === null ? null : new URL(record.in_reply_to),
    tags: [...mentions.map((m) => new Mention({ href: new URL(m.iri), name: m.handle ?? m.iri })), ...record.tags.map((t) => new Hashtag({ href: new URL(t.href), name: t.name }))],
    // The permalink of the note (contract 1.17). Without it, the object ID.
    url: record.url === null ? id : new URL(record.url),
    published: instant(record.published_at),
    // Only an edited note has `updated` (Section 5.4 rule 12).
    updated: record.edited_at === null ? null : instant(record.edited_at),
    ...addressing,
    // Quotes (unit FP4-9Q). Fedify writes `quote` (FEP-044f), and `quoteUrl` with the keys of other servers (RT9).
    interactionPolicy: quoteInteractionPolicy(ctx, record.actor_public_id, publiclyFetchable ? record.quote_policy : "nobody", actor),
    quote: record.quote === null ? null : new URL(record.quote),
    quoteUrl: record.quote === null ? null : new URL(record.quote),
    quoteAuthorization: record.quote_authorization === null ? null : new URL(record.quote_authorization),
    ...(publishTranslations ? { translations: buildFep22cdTranslations(record.translations) } : {}),
  };
  if (record.poll !== null) {
    const optionAddressing = record.visibility === "public"
      ? { to: PUBLIC_COLLECTION }
      : record.visibility === "unlisted"
      ? { to: followers, cc: PUBLIC_COLLECTION }
      : record.visibility === "followers"
      ? { to: followers }
      : record.visibility === "direct"
      ? { tos: record.direct_recipients.map((iri) => new URL(iri)) }
      : { tos: record.target_kb_iri !== null ? [new URL(record.target_kb_iri)] : [] };
    const optionNotes = record.poll.options.map((opt, index) => {
      if (publishTranslations) {
        const names: (string | LanguageString)[] = [opt.title];
        if (record.language !== null) names.push(new LanguageString(opt.title, record.language));
        for (const tr of record.translations) {
          const trOpt = tr.poll_options[index];
          if (trOpt !== undefined && trOpt.trim() !== "" && tr.language !== record.language) {
            names.push(new LanguageString(trOpt, tr.language));
          }
        }
        return new Note({ names, ...optionAddressing, replies: new Collection({ totalItems: opt.votes_count }) });
      }
      return new Note({ name: opt.title, ...optionAddressing, replies: new Collection({ totalItems: opt.votes_count }) });
    });
    const endTime = record.poll.closed_at === null ? null : instant(record.poll.closed_at);
    const closed = record.poll.closed ? (endTime ?? instant(record.updated_at)) : null;
    return new Question({
      ...common,
      ...(record.poll.multiple ? { inclusiveOptions: optionNotes } : { exclusiveOptions: optionNotes }),
      voters: record.poll.voters_count,
      endTime,
      closed,
    });
  }
  const portableDid = publiclyFetchable ? (record.portable_did ?? actor?.portable_did ?? null) : null;
  const gateways = actor?.gateways ?? [];
  const attachments = record.attachments.slice(0, MAX_NOTE_ATTACHMENTS).map((attachment, index) => attachmentObject(attachment, index, portableDid, gateways, record));
  return new Note({
    ...common,
    ...(attachments.length > 0 ? { attachments } : {}),
  });
}

// Adds toot:blurhash and toot:focalPoint properties to a dispatched Note when attachments carry them.
export async function withNoteAttachmentMetadata(note: Note | Question, attachments: NoteAttachment[], loaders: { contextLoader: DocumentLoader }): Promise<Note | Question> {
  if (!(note instanceof Note)) return note;
  const limited = attachments.slice(0, MAX_NOTE_ATTACHMENTS);
  if (limited.length === 0 || limited.every((a) => a.blurhash === null && a.focal_point === null)) return note;
  const compact = await note.toJsonLd({ format: "compact", contextLoader: loaders.contextLoader }) as Record<string, unknown>;
  const rawAttachments = Array.isArray(compact.attachment) ? compact.attachment : compact.attachment !== undefined ? [compact.attachment] : [];
  if (rawAttachments.length === 0) return note;
  const enriched = rawAttachments.map((item, i) => {
    if (typeof item !== "object" || item === null || Array.isArray(item)) return item;
    const meta = limited[i];
    if (!meta) return item;
    const next: Record<string, unknown> = { ...(item as Record<string, unknown>) };
    if (meta.blurhash !== null) next.blurhash = meta.blurhash;
    if (meta.focal_point !== null) next.focalPoint = [meta.focal_point[0], meta.focal_point[1]];
    return next;
  });
  const context = Array.isArray(compact["@context"]) ? compact["@context"] : [compact["@context"]];
  return await Note.fromJsonLd({ ...compact, "@context": [...context, TOOT_ATTACHMENT_CONTEXT], attachment: enriched.length === 1 ? enriched[0] : enriched }, { contextLoader: loaders.contextLoader });
}

// Gives one interaction task to Fedify as an activity and sends the acknowledgement. An error (the internal API is not available, the actor has no key) goes to the caller: the task has no acknowledgement and comes again after its lease.
export async function handOffInteraction(deps: InteractionDeps, ctx: Context<void>, task: InteractionTask): Promise<"handed_off" | "rejected"> {
  const reject = async (code: string): Promise<"rejected"> => {
    logWarn(`interaction task ${task.id} (${task.kind}) rejected: ${code}`);
    await deps.api.ackInteractionTask(task.id, "rejected", code);
    return "rejected";
  };
  const sender = { identifier: task.actor_public_id };
  const actorRecord = await deps.api.actor(task.actor_public_id);
  const didKey = actorRecord?.portable_did ? await deps.didKey(task.actor_public_id) : null;
  const actorUri = actorRecord ? compatibleActorId(actorRecord, () => ctx.getActorUri(task.actor_public_id)) : ctx.getActorUri(task.actor_public_id);
  const followersUri = actorRecord ? compatibleActorSubId(actorRecord, "/followers", () => ctx.getFollowersUri(task.actor_public_id)) : ctx.getFollowersUri(task.actor_public_id);
  const documentLoader = await ctx.getDocumentLoader(sender);
  // A remote actor that can get a delivery. SERVER_UNAVAILABLE: the server of the actor or of its inbox gets no delivery (the actor is not looked up when the host of the address tells that). null: the address does not give an actor with an inbox, or a blocked domain applies to it.
  const find = async (target: string): Promise<Actor | typeof SERVER_UNAVAILABLE | null> => {
    const targetHost = actorAddressHost(target);
    // A blocked domain comes first: its actors are never recipients, with or without deliveries to the server.
    if (targetHost !== null && await deps.isUnavailable(targetHost)) return (await deps.isBlocked(targetHost)) ? null : SERVER_UNAVAILABLE;
    let found: unknown = null;
    try {
      found = await ctx.lookupObject(target, { documentLoader });
    } catch {
      found = null;
    }
    if (!isActor(found) || found.id === null || found.inboxId === null) return null;
    const hosts = [found.id, found.inboxId, found.endpoints?.sharedInbox ?? null].filter((url): url is URL => url !== null).map((url) => httpHostOf(url)).filter((host): host is string => host !== null);
    for (const host of hosts) if (await deps.isBlocked(host)) return null;
    for (const url of [found.inboxId, found.endpoints?.sharedInbox ?? null]) {
      const host = url !== null ? httpHostOf(url) : null;
      if (host !== null && await deps.isUnavailable(host)) return SERVER_UNAVAILABLE;
    }
    return found;
  };
  // The same, for a recipient that is not the target of the task: an actor on an unavailable server is no recipient.
  const lookup = async (target: string): Promise<Actor | null> => {
    const found = await find(target);
    return found === SERVER_UNAVAILABLE ? null : found;
  };
  // One delivery for each actor, also when an actor is a follower and a mention.
  const send = async (recipients: (Recipient | Actor)[], activity: Activity, orderingKey: string, preferSharedInbox = true): Promise<void> => {
    const seen = new Set<string>();
    const unique = recipients.filter((r) => r.id !== null && !seen.has(r.id.href) && seen.add(r.id.href) !== undefined);
    if (unique.length > 0) await ctx.sendActivity(sender, unique, activity, { preferSharedInbox, orderingKey });
  };
  const sendToFollowersAndDirect = async (direct: Actor[], activity: Activity, orderingKey: string): Promise<void> => {
    await ctx.sendActivity(sender, "followers", activity, { preferSharedInbox: true, syncCollection: true, orderingKey });
    if (direct.length === 0) return;
    const followerInboxes = new Set<string>();
    for (const r of await deps.deliveryRecipients(task.actor_public_id)) {
      const target = r.endpoints?.sharedInbox?.href ?? r.inboxId?.href;
      if (target !== undefined) followerInboxes.add(target);
    }
    const extra = direct.filter((actor) => {
      const target = actor.endpoints?.sharedInbox?.href ?? actor.inboxId?.href;
      return target !== undefined && !followerInboxes.has(target);
    });
    if (extra.length > 0) await send(extra, activity, orderingKey);
  };

  if (task.kind === "quote_authorize" || task.kind === "quote_reject" || task.kind === "quote_revoke") {
    // The answer to the request of a remote actor to quote an own object (Section 6.6 rule 5).
    if (task.recipients.length === 0) return await reject("no_quote");
    const quoting = await find(task.recipients[0]);
    if (quoting === SERVER_UNAVAILABLE) return await reject(SERVER_UNAVAILABLE);
    if (quoting === null) return await reject("actor_not_found");
    const answer = await buildQuoteAnswer(ctx, task, quoting, actorRecord, didKey);
    if (typeof answer === "string") return await reject(answer);
    await send([quoting], answer, task.object_iri ?? actorUri.href);
    await deps.api.ackInteractionTask(task.id, "handed_off");
    return "handed_off";
  }

  if (task.kind === "note" || task.kind === "update_note" || task.kind === "quote_request") {
    const result = await deps.api.note(task.ref_id);
    if (result === null) return await reject("note_not_found");
    // The owner deleted the note before the handoff: its delete_note task follows.
    if (result.state === "gone") return await reject("note_gone");
    const record = result.record;
    if (record.actor_public_id !== task.actor_public_id) return await reject("actor_mismatch");
    // The authors that Claire gives in `recipients` after the author of the quoted object of a quote_request: the author of the parent of a reply.
    const quoted = task.kind === "quote_request" && task.object_iri !== null ? 1 : 0;
    const parentAuthors = new Map<string, Actor | null>();
    for (const iri of task.recipients.slice(quoted)) {
      const actor = await find(iri);
      // A new reply to an object of an unavailable server makes no delivery (decision A8). An edit of a reply that is out already still goes to the other recipients.
      if (actor === SERVER_UNAVAILABLE && task.kind === "note" && record.in_reply_to !== null) return await reject(SERVER_UNAVAILABLE);
      parentAuthors.set(iri, actor === SERVER_UNAVAILABLE ? null : actor);
    }
    const mentions: NoteMention[] = [];
    const resolved: ResolvedMention[] = [];
    const direct: Actor[] = [];
    for (const mention of record.mentions) {
      const target = mention.iri ?? mention.handle;
      if (target === null) continue;
      const actor = await lookup(target);
      if (actor !== null) {
        direct.push(actor);
        mentions.push({ handle: mention.handle, iri: actor.id!.href });
        if (mention.iri === null && mention.handle !== null) resolved.push({ handle: mention.handle, iri: actor.id!.href });
      } else if (mention.iri !== null) {
        const mentionHost = actorAddressHost(mention.iri);
        if (mentionHost === null || !(await deps.isBlocked(mentionHost))) {
          // The actor document is not available now. The tag stays: Claire knows the actor.
          mentions.push({ handle: mention.handle, iri: mention.iri });
        }
      }
    }
    // A reply to a thread of a group also goes to the group (FEP-1b12) when public, unlisted, or followers.
    const group = (isPubliclyFetchableVisibility(record.visibility) || record.visibility === "followers") && record.audience !== null ? await lookup(record.audience) : null;
    if (group !== null) direct.push(group);
    const note = await signIfPortable(buildNote(ctx, record, mentions, actorRecord, didKey !== null), didKey, ctx.contextLoader);
    const objectUri = noteUri(ctx, record, actorRecord);
    if (record.visibility === "direct") {
      const explicitRecipients: Actor[] = [];
      for (const iri of record.direct_recipients) {
        const target = await lookup(iri);
        if (target !== null) explicitRecipients.push(target);
      }
      const addressing = { actor: actorUri, tos: note.toIds, ccs: [] as URL[] };
      const rawActivity = task.kind !== "update_note" ? new Create({ id: new URL("#create", objectUri), object: note, published: instant(record.published_at), ...addressing }) : new Update({ id: new URL(`#updates/${Math.round(record.updated_at * 1000)}`, objectUri), object: note, published: instant(record.updated_at), ...addressing });
      const activity = await signIfPortable(rawActivity, didKey, ctx.contextLoader);
      await send(explicitRecipients, activity, objectUri.href, false);
      await deps.api.ackInteractionTask(task.id, "handed_off", null, resolved);
      return "handed_off";
    }
    if (record.visibility === "kb") {
      const kbUrl = record.target_kb_iri !== null ? new URL(record.target_kb_iri) : null;
      const addressing = { actor: actorUri, tos: note.toIds, ccs: [] as URL[], ...(kbUrl !== null ? { audience: kbUrl } : {}) };
      const rawActivity = task.kind !== "update_note" ? new Create({ id: new URL("#create", objectUri), object: note, published: instant(record.published_at), ...addressing }) : new Update({ id: new URL(`#updates/${Math.round(record.updated_at * 1000)}`, objectUri), object: note, published: instant(record.updated_at), ...addressing });
      const activity = await signIfPortable(rawActivity, didKey, ctx.contextLoader);
      if (record.kb_relay_inbox !== null) {
        let relayUrl: URL;
        try {
          relayUrl = new URL(record.kb_relay_inbox);
        } catch {
          return await reject("invalid_kb_relay");
        }
        const relayHost = httpHostOf(relayUrl);
        const kbHost = kbUrl !== null ? httpHostOf(kbUrl) : null;
        if ((relayHost !== null && await deps.isBlocked(relayHost)) || (kbHost !== null && await deps.isBlocked(kbHost))) {
          return await reject("blocked_domain");
        }
        if (task.kind === "note" && ((relayHost !== null && await deps.isUnavailable(relayHost)) || (kbHost !== null && await deps.isUnavailable(kbHost)))) {
          return await reject(SERVER_UNAVAILABLE);
        }
        const kbRecipient: Recipient = { id: kbUrl ?? relayUrl, inboxId: relayUrl, endpoints: null };
        await send([kbRecipient], activity, objectUri.href, false);
      } else {
        const explicitRecipients: Actor[] = [];
        for (const iri of record.kb_recipients) {
          const target = await lookup(iri);
          if (target !== null) explicitRecipients.push(target);
        }
        await send(explicitRecipients, activity, objectUri.href, false);
      }
      await deps.api.ackInteractionTask(task.id, "handed_off", null, resolved);
      return "handed_off";
    }
    const addressing = record.visibility === "public"
      ? { actor: actorUri, to: PUBLIC_COLLECTION, ccs: note.ccIds }
      : { actor: actorUri, to: followersUri, ccs: note.ccIds };
    // The ID of an Update has the time of the change: each edit is one activity.
    if (isPubliclyFetchableVisibility(record.visibility) && task.kind === "quote_request" && task.object_iri !== null && task.recipients.length > 0 && record.quote !== null) {
      // Section 5.4 rule 5: QuoteRequest to the author of the quoted object, then Create of the note with the quote. An author that is not available gets no request: the quote stays pending, and the note has the link.
      const author = await lookup(task.recipients[0]);
      if (author !== null) {
        const request = await signIfPortable(buildQuoteRequest(objectUri, actorUri, new URL(task.object_iri), author.id!, note), didKey, ctx.contextLoader);
        await send([author], request, objectUri.href);
        direct.push(author);
      }
    }
    // The author of the parent of a reply (owner decision 2026-12-02): Claire gives it in `recipients` (after the author of the quoted object of a quote_request). It gets the activity also when the note does not mention it, without a Mention tag and without an entry in `cc`.
    for (const [iri, actor] of parentAuthors) {
      if (mentions.some((m) => m.iri === iri)) continue;
      if (actor !== null) direct.push(actor);
    }
    const rawActivity = task.kind !== "update_note" ? new Create({ id: new URL("#create", objectUri), object: note, published: instant(record.published_at), ...addressing }) : new Update({ id: new URL(`#updates/${Math.round(record.updated_at * 1000)}`, objectUri), object: note, published: instant(record.updated_at), ...addressing });
    const activity = await signIfPortable(rawActivity, didKey, ctx.contextLoader);
    await sendToFollowersAndDirect(direct, activity, objectUri.href);
    await deps.api.ackInteractionTask(task.id, "handed_off", null, resolved);
    return "handed_off";
  }

  if (task.kind === "delete_note") {
    const objectUri = noteUri(ctx, { public_id: task.ref_id, actor_public_id: task.actor_public_id, portable_did: actorRecord?.portable_did ?? null, portable_path: null }, actorRecord);
    const tombstone = await signIfPortable(new Tombstone({ id: objectUri, formerType: Note }), didKey, ctx.contextLoader);
    const activity = await signIfPortable(new Delete({ id: new URL("#delete", objectUri), actor: actorUri, object: tombstone, to: PUBLIC_COLLECTION, cc: followersUri }), didKey, ctx.contextLoader);
    const direct: Actor[] = [];
    for (const iri of task.recipients) {
      const actor = await lookup(iri);
      if (actor !== null) direct.push(actor);
    }
    await sendToFollowersAndDirect(direct, activity, objectUri.href);
    await deps.api.ackInteractionTask(task.id, "handed_off");
    return "handed_off";
  }

  // like, undo_like, announce, undo_announce: the object is a remote object, and its author gets the activity.
  if (task.object_iri === null || task.recipients.length === 0) return await reject("no_object");
  const object = new URL(task.object_iri);
  const objectHost = httpHostOf(object);
  if (objectHost !== null && await deps.isBlocked(objectHost)) return await reject("blocked_domain");
  const found = await find(task.recipients[0]);
  if (task.kind === "like" || task.kind === "undo_like") {
    // The author is the one recipient of a like: no delivery is possible (decision A8).
    if (found === SERVER_UNAVAILABLE) return await reject(SERVER_UNAVAILABLE);
    const author = found;
    if (author === null) return await reject("actor_not_found");
    const like = await signIfPortable(new Like({ id: new URL(`#likes/${task.ref_id}`, actorUri), actor: actorUri, object, to: author.id }), didKey, ctx.contextLoader);
    const activity = task.kind === "like" ? like : await signIfPortable(new Undo({ id: new URL(`#likes/${task.ref_id}/undo`, actorUri), actor: actorUri, object: like, to: author.id }), didKey, ctx.contextLoader);
    await send([author], activity, object.href);
  } else {
    // A boost is for the followers of the account. The author on an unavailable server gets no delivery, and the followers get the boost: the address of the author stays in `cc`.
    const author = found === SERVER_UNAVAILABLE ? null : found;
    if (found === null) return await reject("actor_not_found");
    const authorId = author !== null ? author.id! : URL.canParse(task.recipients[0]) ? new URL(task.recipients[0]) : null;
    const ccs = authorId === null ? [followersUri] : [followersUri, authorId];
    const announce = await signIfPortable(new Announce({ id: new URL(`#announces/${task.ref_id}`, actorUri), actor: actorUri, object, to: PUBLIC_COLLECTION, ccs }), didKey, ctx.contextLoader);
    const activity = task.kind === "announce" ? announce : await signIfPortable(new Undo({ id: new URL(`#announces/${task.ref_id}/undo`, actorUri), actor: actorUri, object: announce, to: PUBLIC_COLLECTION, ccs }), didKey, ctx.contextLoader);
    await sendToFollowersAndDirect(author === null ? [] : [author], activity, object.href);
  }
  await deps.api.ackInteractionTask(task.id, "handed_off");
  return "handed_off";
}
