// The normal form of a remote object for the timelines of the accounts (FEDERATION_REMOTE_READING_DESIGN.md Sections 6.2 and 6.3, unit FP4-4).
//
// Rules of this module:
// - The sidecar sends a normal form to Claire, not the raw JSON-LD. Claire stores the HTML as it is and sanitizes it only when it renders it.
// - An object is public when `to` or `cc` has the public collection. Fedify reads the short forms `as:Public` and `Public` as the same IRI.
// - The handle of an actor is `@preferredUsername@host of the actor ID`. No WebFinger request is made for it.
// - An attachment that is not in the object document is not fetched.
// - The limits of Section 6.3 apply here and in Claire: an object with more content than the limit has no normal form, and only the first attachments within the limit are kept.
// - A mention of an actor of this server is read from the object document only (unit FP4-8): a Mention tag, or the actor in `to` or `cc`. No tag is fetched.
// - The quoted object of a post is read from the object document only (unit FP4-9Q): `quote` first, then the other keys (RT9).
// - The language of a post comes from the language tags of the object only (`contentMap`, `summaryMap`, `nameMap`, or `@language`). No language is detected from the text.

import type { Context, DocumentLoader } from "@fedify/fedify";
import { type Activity, type Actor, Article, Audio, Document, getTypeId, isActor, LanguageString, Link, Mention, Note, type Object as ASObject, Page, PUBLIC_COLLECTION, Question, Video } from "@fedify/fedify/vocab";
import { isPubliclyFetchableVisibility, type MediaKind, type PollData, type PollOption, type ReceivedTranslation, type TimelineActor, type TimelineEvent, type TimelineObject, type Visibility } from "./internal_api.ts";
import { haveSameAuthority, httpHostOf, isSupportedApUrl, parseGatewayPath, samePortableOrHttpId } from "./portable.ts";
import { verifyQuoteAuthorization } from "./quotes.ts";

export const CONTENT_MAX_BYTES = 256 * 1024;
export const MAX_ATTACHMENTS = 8;
// The largest number of actors of this server in `mentioned` of one event. Claire refuses a longer list.
export const MAX_MENTIONED = 16;
export const MAX_TRANSLATION_LANGUAGES = 16;
export const MAX_DIRECT_RECIPIENTS = 64;
export const URL_MAX = 2048;

export type Post = Note | Article | Page | Question;

export interface RawDocumentCapture {
  documentLoader: DocumentLoader;
  rawObjectFor: (object: { id: URL | null }) => Record<string, unknown> | null;
}

// Wraps a DocumentLoader to keep raw JSON-LD objects so Fedify property resolution does not strip unknown fields like toot:blurhash.
export function captureFetchedDocuments(loader: DocumentLoader): RawDocumentCapture {
  const docs = new Map<string, Record<string, unknown>>();
  const indexEntry = (value: unknown) => {
    if (typeof value !== "object" || value === null || Array.isArray(value)) return;
    const entry = value as Record<string, unknown>;
    if (typeof entry.id === "string" && (entry.attachment !== undefined || entry["as:attachment"] !== undefined)) {
      docs.set(entry.id, entry);
    }
    if (typeof entry.object === "object" && entry.object !== null && !Array.isArray(entry.object)) {
      indexEntry(entry.object);
    }
  };
  const documentLoader: DocumentLoader = async (url, options) => {
    const result = await loader(url, options);
    const doc = result.document;
    if (typeof doc === "object" && doc !== null && !Array.isArray(doc)) {
      const record = doc as Record<string, unknown>;
      docs.set(url, record);
      docs.set(result.documentUrl, record);
      if (typeof record.id === "string") docs.set(record.id, record);
      for (const listKey of ["orderedItems", "items"] as const) {
        const list = record[listKey];
        if (Array.isArray(list)) for (const item of list) indexEntry(item);
      }
      indexEntry(record);
    }
    return result;
  };
  return {
    documentLoader,
    rawObjectFor: (post) => (post.id === null ? null : docs.get(post.id.href) ?? null),
  };
}

export interface LoadOptions {
  documentLoader?: DocumentLoader;
  contextLoader?: DocumentLoader;
  verifyPortableObject?: Context<void>["verifyPortableObject"];
  isBlocked?: (host: string) => Promise<boolean>;
  // Raw JSON-LD object document from an embedded Create or Update activity so unknown extension fields remain readable.
  rawObject?: Record<string, unknown> | null;
  // Current Unix time in seconds for deterministic poll closure checks.
  nowSeconds?: number;
  // Originating activity and resolved author actor for visibility classification.
  activity?: Activity | null;
  authorActor?: Actor | null;
}

export interface ClassifiedVisibility {
  visibility: Visibility;
  target_kb_iri: string | null;
  direct_recipients: string[];
}

const KB_ACTOR_PATH_RE = /^\/ap\/kb\/[1-9][0-9]{0,18}$/;

export function isKbActorIri(url: URL): boolean {
  return (url.protocol === "https:" || url.protocol === "http:") && KB_ACTOR_PATH_RE.test(url.pathname) && url.search === "" && url.hash === "" && url.href.length <= URL_MAX;
}

// The post types of Section 6.1. Page is the post type of FEP-1b12 forums. A Question is stored as text without votes.
export function isPost(value: unknown): value is Post {
  return value instanceof Note || value instanceof Article || value instanceof Page || value instanceof Question;
}

export function classifyVisibility(object: ASObject, activity: Activity | null = null, authorActor: Actor | null = null): ClassifiedVisibility {
  if (object.toIds.some((id) => id.href === PUBLIC_COLLECTION.href)) {
    return { visibility: "public", target_kb_iri: null, direct_recipients: [] };
  }
  if (object.ccIds.some((id) => id.href === PUBLIC_COLLECTION.href)) {
    return { visibility: "unlisted", target_kb_iri: null, direct_recipients: [] };
  }
  const objectRecipients = [...object.toIds, ...object.ccIds];
  const kbCandidates = [...object.audienceIds, ...object.toIds, ...(activity !== null ? [...activity.audienceIds, ...activity.toIds] : [])];
  const kbTarget = kbCandidates.find(isKbActorIri);
  if (kbTarget !== undefined) {
    return { visibility: "kb", target_kb_iri: kbTarget.href, direct_recipients: [] };
  }
  const allRecipients = [...objectRecipients, ...(activity !== null ? [...activity.toIds, ...activity.ccIds] : [])];
  if (authorActor?.followersId != null && allRecipients.some((id) => samePortableOrHttpId(id, authorActor.followersId!))) {
    return { visibility: "followers", target_kb_iri: null, direct_recipients: [] };
  }
  const attribution = object.attributionId ?? activity?.actorId ?? null;
  if (attribution !== null && authorActor?.followersId == null) {
    const followersMatch = allRecipients.find((id) => id.pathname.endsWith("/followers") && id.href.length <= URL_MAX && haveSameAuthority(id, attribution));
    if (followersMatch !== undefined) {
      return { visibility: "followers", target_kb_iri: null, direct_recipients: [] };
    }
  }
  const rawDirect = objectRecipients.length > 0 ? objectRecipients : (activity !== null ? [...activity.toIds, ...activity.ccIds] : []);
  const seen = new Set<string>();
  const directRecipients: string[] = [];
  for (const id of rawDirect) {
    if (id.href === PUBLIC_COLLECTION.href || !isSupportedApUrl(id) || id.href.length > URL_MAX) continue;
    if (authorActor?.followersId != null && samePortableOrHttpId(id, authorActor.followersId)) continue;
    if (seen.has(id.href)) continue;
    seen.add(id.href);
    directRecipients.push(id.href);
    if (directRecipients.length >= MAX_DIRECT_RECIPIENTS) break;
  }
  return { visibility: "direct", target_kb_iri: null, direct_recipients: directRecipients };
}

export function isPublic(object: ASObject): boolean {
  return isPubliclyFetchableVisibility(classifyVisibility(object).visibility);
}

function plain(value: string | LanguageString | null, limit: number): string | null {
  return value === null ? null : value.toString().slice(0, limit);
}

function href(value: URL | Link | null): string | null {
  if (value instanceof URL) return value.href;
  return value instanceof Link ? value.href?.href ?? null : null;
}

function seconds(value: Temporal.Instant | null): number | null {
  return value === null ? null : value.epochMilliseconds / 1000;
}

const MAX_GATEWAYS = 16;

// Extracts deduplicated HTTP(S) gateway origins from a portable actor document.
export function actorGateways(actor: Actor): string[] {
  const seen = new Set<string>();
  const out: string[] = [];
  const add = (url: URL | null | undefined) => {
    if (url === null || url === undefined) return;
    if (url.protocol !== "https:" && url.protocol !== "http:") return;
    const origin = url.origin;
    if (!origin || origin === "null" || origin.length > URL_MAX || seen.has(origin)) return;
    seen.add(origin);
    out.push(origin);
  };
  for (const gw of actor.gateways) {
    add(gw);
    if (out.length >= MAX_GATEWAYS) return out;
  }
  if (out.length === 0 && actor.gateway !== null) add(actor.gateway);
  if (out.length === 0 && actor.id !== null && parseGatewayPath(actor.id.pathname) !== null && (actor.id.protocol === "https:" || actor.id.protocol === "http:")) {
    add(actor.id);
  }
  return out;
}

export interface ActorSummary {
  iri: string;
  type: TimelineEvent["actor_type"];
  name: string | null;
  handle: string | null;
  url: string | null;
  icon: string | null;
  image: string | null;
  locked: boolean;
  indexable: boolean;
  gateways: string[];
}

// Returns an HTTP(S) URL string up to URL_MAX characters, or null for unsupported schemes or oversized values.
export function safeHttpUrl(url: URL | Link | null): string | null {
  const value = url instanceof Link ? url.href : url;
  return value === null || (value.protocol !== "https:" && value.protocol !== "http:") || value.href.length > URL_MAX ? null : value.href;
}

// Reads an embedded media object (without fetching) and falls back to its direct URL reference.
export async function actorMediaUrl(embedded: () => Promise<ASObject | null>, directId: URL | null): Promise<string | null> {
  try {
    const media = await embedded();
    if (media !== null) {
      const fromMedia = safeHttpUrl(media.url) ?? safeHttpUrl(media.id);
      if (fromMedia !== null) return fromMedia;
    }
  } catch {
    // Embedded object read only: fall back to the direct URL reference when present.
  }
  return safeHttpUrl(directId);
}

// Extracts the synchronous TimelineActor fields from an ActivityPub Actor.
export function actorProfile(actor: Actor): TimelineActor | null {
  if (actor.id === null) return null;
  const rawUsername = actor.preferredUsername?.toString().trim() ?? null;
  const username = rawUsername !== null && rawUsername !== "" ? rawUsername : null;
  const host = httpHostOf(actor.id) ?? (actor.gateway ? httpHostOf(actor.gateway) : null);
  return {
    iri: actor.id.href,
    name: plain(actor.name, 512),
    handle: username === null || host === null ? null : `@${username}@${host}`.slice(0, 512),
    url: safeHttpUrl(actor.url),
    type: actorType(actor),
    locked: actor.manuallyApprovesFollowers ?? false,
    gateways: actorGateways(actor),
  };
}

// Extracts full actor profile metadata (including embedded icon and image) without network fetches.
export async function actorSummary(actor: Actor, contextLoader?: DocumentLoader): Promise<ActorSummary | null> {
  const basic = actorProfile(actor);
  if (basic === null) return null;
  const mediaLoad = { documentLoader: noFetch, contextLoader, suppressError: true as const };
  const [icon, image] = await Promise.all([
    actorMediaUrl(() => actor.getIcon(mediaLoad), actor.iconId),
    actorMediaUrl(() => actor.getImage(mediaLoad), actor.imageId),
  ]);
  return {
    iri: basic.iri,
    type: basic.type ?? null,
    name: basic.name,
    handle: basic.handle,
    url: basic.url ?? null,
    icon,
    image,
    locked: basic.locked ?? false,
    indexable: actor.indexable ?? false,
    gateways: basic.gateways,
  };
}

// Extracts a full TimelineActor (with embedded icon) from an ActivityPub Actor without network fetches.
export async function timelineActorProfile(actor: Actor, contextLoader?: DocumentLoader): Promise<TimelineActor | null> {
  const summary = await actorSummary(actor, contextLoader);
  if (summary === null) return null;
  return {
    iri: summary.iri,
    name: summary.name,
    handle: summary.handle,
    icon: summary.icon,
    url: summary.url,
    type: summary.type,
    locked: summary.locked,
    gateways: summary.gateways,
  };
}

// The profile of the author of a post from the actor document that a read gave. When the document is not available, or is not the document of the author, the profile has the ID only.
export function authorProfile(read: unknown, authorId: URL): TimelineActor {
  return (isActor(read) && read.id !== null && samePortableOrHttpId(read.id, authorId) ? actorProfile(read) : null) ?? { iri: authorId.href, name: null, handle: null, gateways: [] };
}

// Async variant of authorProfile that also extracts embedded actor icon metadata.
export async function timelineAuthorProfile(read: unknown, authorId: URL, contextLoader?: DocumentLoader): Promise<TimelineActor> {
  const profile = isActor(read) && read.id !== null && samePortableOrHttpId(read.id, authorId) ? await timelineActorProfile(read, contextLoader) : null;
  return profile ?? { iri: authorId.href, name: null, handle: null, gateways: [] };
}

// A loader that refuses each request: only data that is in the document is read.
export const noFetch: DocumentLoader = (url) => Promise.reject(new Error(`no fetch of ${url}`));

// The type of an actor for Claire, or null for a type outside the list of the contract.
export function actorType(actor: Actor): TimelineEvent["actor_type"] {
  const typeId = getTypeId(actor);
  const name = typeId.hash.slice(1) || typeId.href.split("/").pop() || "";
  return (["Person", "Group", "Service", "Application", "Organization"] as const).find((known) => known === name) ?? null;
}

// The actors of this server (`{origin}/ap/actors/{id}` or Compatible Identifiers on this gateway) that a post mentions with a Mention tag or addresses in `to` or `cc`, MAX_MENTIONED at most.
export async function localMentions(post: Post, origin: string, options: LoadOptions): Promise<string[]> {
  const prefix = `${origin}/ap/actors/`;
  const isActorIri = (iri: string) => {
    if (iri === `${prefix}scriptorium`) return true;
    if (iri.startsWith(prefix) && /^[1-9][0-9]{0,18}$/.test(iri.slice(prefix.length))) return true;
    if (!iri.startsWith(`${origin}/`)) return false;
    try {
      const gateway = parseGatewayPath(new URL(iri).pathname);
      if (gateway === null || gateway.path.startsWith("/ap/objects/")) return false;
      if (gateway.path.startsWith("/ap/actors/")) return /^\/ap\/actors\/[1-9][0-9]{0,18}$/.test(gateway.path);
      return !/\/(?:followers|following|outbox|inbox|featured|tags|replies|likes|shares)$/.test(gateway.path);
    } catch {
      return false;
    }
  };
  const found = new Set<string>();
  for await (const tag of post.getTags({ documentLoader: noFetch, contextLoader: options.contextLoader, suppressError: true })) {
    if (tag instanceof Mention && tag.href !== null && isActorIri(tag.href.href)) found.add(tag.href.href);
  }
  for (const id of [...post.toIds, ...post.ccIds]) if (isActorIri(id.href)) found.add(id.href);
  return [...found].slice(0, MAX_MENTIONED);
}

// The object that a post quotes, or null (unit FP4-9Q, RT9). FEP-044f `quote` is first; `quoteUrl` is the fallback, and Fedify reads the keys `quoteUrl`, `_misskey_quote`, and `quoteUri` as that property. A Page has no quote property.
export function quotedObject(post: Post): string | null {
  if (post instanceof Page) return null;
  const quoted = post.quoteId ?? post.quoteUrl;
  return quoted === null || !isSupportedApUrl(quoted) ? null : quoted.href.slice(0, 2048);
}

const BLURHASH_MAX = 128;

function safeUrlStrings(value: unknown): string[] {
  if (typeof value === "string") return [value];
  if (Array.isArray(value)) return value.flatMap(safeUrlStrings);
  if (typeof value === "object" && value !== null) {
    const record = value as Record<string, unknown>;
    return [...safeUrlStrings(record.href), ...safeUrlStrings(record.url), ...safeUrlStrings(record["@id"]), ...safeUrlStrings(record.id)];
  }
  return [];
}

function rawString(value: unknown): string | null {
  if (typeof value === "string") {
    const trimmed = value.trim();
    return trimmed ? trimmed.slice(0, BLURHASH_MAX) : null;
  }
  if (Array.isArray(value)) {
    for (const item of value) {
      const found = rawString(item);
      if (found !== null) return found;
    }
    return null;
  }
  if (typeof value === "object" && value !== null) {
    return rawString((value as Record<string, unknown>)["@value"]);
  }
  return null;
}

// Reads toot:blurhash from raw attachment items because Fedify Document objects omit unknown extension properties.
async function attachmentBlurhashes(post: Post, options: LoadOptions): Promise<Map<string, string>> {
  let doc: Record<string, unknown> | null = options.rawObject ?? null;
  if (doc === null) {
    try {
      const loaded = await post.toJsonLd({ contextLoader: options.contextLoader });
      if (typeof loaded === "object" && loaded !== null && !Array.isArray(loaded)) doc = loaded as Record<string, unknown>;
    } catch {
      return new Map();
    }
  }
  if (doc === null) return new Map();
  const raw = doc.attachment ?? doc["as:attachment"];
  const items = Array.isArray(raw) ? raw : raw !== undefined ? [raw] : [];
  const hashes = new Map<string, string>();
  for (const item of items) {
    if (typeof item !== "object" || item === null || Array.isArray(item)) continue;
    const record = item as Record<string, unknown>;
    const hash = rawString(record.blurhash) ?? rawString(record["toot:blurhash"]) ?? rawString(record["http://joinmastodon.org/ns#blurhash"]);
    if (hash === null) continue;
    for (const url of safeUrlStrings(record.url ?? record["as:url"])) {
      if (!hashes.has(url)) hashes.set(url, hash);
    }
  }
  return hashes;
}

function safeHttpHref(value: URL | Link | null): string | null {
  const url = value instanceof Link ? value.href : value;
  return url === null || (url.protocol !== "https:" && url.protocol !== "http:") || url.href.length > 2048 ? null : url.href;
}

function attachmentKind(attachment: Document): MediaKind {
  if (attachment instanceof Video) return "video";
  if (attachment instanceof Audio) return "audio";
  const mediaType = attachment.mediaType?.toLowerCase() ?? "";
  if (mediaType.startsWith("video/")) return "video";
  if (mediaType.startsWith("audio/")) return "audio";
  return "image";
}

function attachmentDuration(attachment: Document): number | null {
  if (!(attachment instanceof Video || attachment instanceof Audio) || attachment.duration === null) return null;
  try {
    const seconds = attachment.duration.total({ unit: "second" });
    return Number.isFinite(seconds) && seconds >= 0 ? seconds : null;
  } catch {
    return null;
  }
}

async function attachmentPosterUrl(attachment: Document, contextLoader?: DocumentLoader): Promise<string | null> {
  const load = { documentLoader: noFetch, contextLoader, suppressError: true as const };
  const icon = await attachment.getIcon(load);
  const fromIcon = safeHttpHref(icon?.url ?? attachment.iconId ?? null);
  if (fromIcon !== null) return fromIcon;
  const preview = await attachment.getPreview(load);
  if (preview instanceof Document) return safeHttpHref(preview.url ?? preview.id);
  return safeHttpHref(preview?.id ?? attachment.previewId ?? null);
}

const MAX_POLL_OPTIONS = 32;
const POLL_OPTION_MAX = 512;

async function extractPoll(post: Post, options: LoadOptions): Promise<{ poll: PollData | null; optionNames: (readonly (string | LanguageString)[])[] }> {
  if (!(post instanceof Question)) return { poll: null, optionNames: [] };
  const load = { documentLoader: noFetch, contextLoader: options.contextLoader, suppressError: true as const };
  const readOptions = async (stream: AsyncIterable<ASObject>): Promise<{ items: PollOption[]; names: (readonly (string | LanguageString)[])[] }> => {
    const items: PollOption[] = [];
    const names: (readonly (string | LanguageString)[])[] = [];
    for await (const option of stream) {
      if (items.length >= MAX_POLL_OPTIONS) break;
      const title = plain(option.name, POLL_OPTION_MAX)?.trim() ?? "";
      if (!title) continue;
      let votesCount = 0;
      const replies = await option.getReplies(load);
      if (replies !== null && replies.totalItems !== null && Number.isSafeInteger(replies.totalItems) && replies.totalItems >= 0) {
        votesCount = replies.totalItems;
      }
      items.push({ title, votes_count: votesCount });
      names.push(option.names);
    }
    return { items, names };
  };
  const exclusive = await readOptions(post.getExclusiveOptions(load));
  const multiple = exclusive.items.length === 0;
  const chosen = multiple ? await readOptions(post.getInclusiveOptions(load)) : exclusive;
  if (chosen.items.length === 0) return { poll: null, optionNames: [] };
  const votersCount = post.voters !== null && Number.isSafeInteger(post.voters) && post.voters >= 0 ? post.voters : null;
  const closedInstant = post.closed instanceof Temporal.Instant ? post.closed : null;
  const closedAt = seconds(closedInstant ?? post.endTime ?? null);
  const nowSec = options.nowSeconds ?? Date.now() / 1000;
  const closed = post.closed === true || closedInstant !== null || (closedAt !== null && closedAt <= nowSec);
  return {
    poll: { multiple, options: chosen.items, voters_count: votersCount, closed_at: closedAt, closed },
    optionNames: chosen.names,
  };
}

// The language of a post, or null when the object gives none. The language is the first language tag of the content that is not `und` (undetermined); without one, the same of the summary, and then of the name. An object with `content` and `contentMap` has a plain text first and the text with the language after it, thus each value is read, not only the first one.
export function postLanguage(post: Post): string | null {
  for (const values of [post.contents, post.summaries, post.names]) {
    for (const value of values) {
      if (value instanceof LanguageString && value.locale.language !== "und") return value.locale.baseName.slice(0, 64);
    }
  }
  return null;
}

function localizedText(values: readonly (string | LanguageString)[], targetLower: string, limit: number): string | null {
  for (const value of values) {
    if (value instanceof LanguageString && value.locale.language !== "und" && value.locale.baseName.toLowerCase() === targetLower) {
      return value.toString().slice(0, limit);
    }
  }
  return null;
}

function extractReceivedTranslations(
  post: Post,
  primaryLanguage: string | null,
  poll: PollData | null,
  pollOptionNames: (readonly (string | LanguageString)[])[],
  attachmentNamesList: (readonly (string | LanguageString)[])[],
): ReceivedTranslation[] {
  const fepMeta = new Map<string, { language: string; translatorIri: string | null; sourceUpdated: string | null }>();
  for (const tr of post.translations) {
    if (tr.language === null || tr.language.language === "und") continue;
    const tag = tr.language.baseName.slice(0, 64);
    const key = tag.toLowerCase();
    if (fepMeta.has(key)) continue;
    const translatorUrl = tr.translatorId ?? tr.translatorIds[0] ?? null;
    const translatorIri = translatorUrl !== null && isSupportedApUrl(translatorUrl) && translatorUrl.href.length <= URL_MAX ? translatorUrl.href : null;
    const sourceUpdated = tr.sourceUpdated !== null ? tr.sourceUpdated.toString() : null;
    fepMeta.set(key, { language: tag, translatorIri, sourceUpdated });
  }
  const primaryLower = primaryLanguage?.toLowerCase() ?? null;
  const candidateTags = new Map<string, string>();
  for (const [key, meta] of fepMeta) {
    if (key !== primaryLower) candidateTags.set(key, meta.language);
  }
  const collect = (values: readonly (string | LanguageString)[]) => {
    for (const value of values) {
      if (!(value instanceof LanguageString) || value.locale.language === "und") continue;
      const tag = value.locale.baseName.slice(0, 64);
      const key = tag.toLowerCase();
      if (key === primaryLower || candidateTags.has(key)) continue;
      candidateTags.set(key, tag);
    }
  };
  collect(post.contents);
  collect(post.summaries);
  collect(post.names);
  for (const optNames of pollOptionNames) collect(optNames);
  for (const attNames of attachmentNamesList) collect(attNames);

  const encoder = new TextEncoder();
  const results: ReceivedTranslation[] = [];
  for (const [key, displayLang] of candidateTags) {
    if (results.length >= MAX_TRANSLATION_LANGUAGES) break;
    const name = localizedText(post.names, key, 4096);
    const summary = localizedText(post.summaries, key, 16384);
    const rawContent = localizedText(post.contents, key, CONTENT_MAX_BYTES * 2) ?? "";
    if (encoder.encode(rawContent).byteLength > CONTENT_MAX_BYTES) continue;
    let pollOptions: string[] = [];
    if (poll !== null && pollOptionNames.length === poll.options.length) {
      const translatedOpts = pollOptionNames.map((optNames) => localizedText(optNames, key, POLL_OPTION_MAX));
      if (translatedOpts.some((v) => v !== null)) {
        pollOptions = translatedOpts.map((v, i) => v ?? poll.options[i].title);
      }
    }
    let attachmentNames: (string | null)[] = [];
    if (attachmentNamesList.length > 0) {
      const translatedAtts = attachmentNamesList.map((attNames) => localizedText(attNames, key, 4096));
      if (translatedAtts.some((v) => v !== null)) {
        attachmentNames = translatedAtts;
      }
    }
    if (name === null && summary === null && rawContent === "" && pollOptions.length === 0 && attachmentNames.length === 0) {
      continue;
    }
    const meta = fepMeta.get(key) ?? null;
    results.push({
      language: meta?.language ?? displayLang,
      origin: meta !== null ? "fep22cd" : "langmap",
      translator_iri: meta?.translatorIri ?? null,
      source_updated: meta?.sourceUpdated ?? null,
      name,
      summary,
      content_html: rawContent,
      poll_options: pollOptions,
      attachment_names: attachmentNames,
    });
  }
  return results;
}

// The normal form of a post with the given author, or the reason why it has none.
export async function normalObject(post: Post, author: TimelineActor, options: LoadOptions): Promise<TimelineObject | "no_id" | "too_large"> {
  if (post.id === null) return "no_id";
  const content = post.content?.toString() ?? "";
  if (new TextEncoder().encode(content).byteLength > CONTENT_MAX_BYTES) return "too_large";
  const blurhashes = await attachmentBlurhashes(post, options);
  const attachments: TimelineObject["attachments"] = [];
  const attachmentNamesList: (readonly (string | LanguageString)[])[] = [];
  // The loader refuses each request: only an attachment that is in the document is read.
  for await (const attachment of post.getAttachments({ documentLoader: noFetch, contextLoader: options.contextLoader, suppressError: true })) {
    if (attachments.length >= MAX_ATTACHMENTS) break;
    if (!(attachment instanceof Document)) continue;
    const url = href(attachment.url);
    if (url === null) continue;
    const kind = attachmentKind(attachment);
    const posterUrl = await attachmentPosterUrl(attachment, options.contextLoader);
    const duration = attachmentDuration(attachment);
    attachments.push({ kind, url, media_type: attachment.mediaType?.slice(0, 128) ?? null, name: plain(attachment.name, 4096), width: attachment.width, height: attachment.height, blurhash: blurhashes.get(url) ?? null, poster_url: posterUrl, duration });
    attachmentNamesList.push(attachment.names);
  }
  const { poll, optionNames } = await extractPoll(post, options);
  const quote = quotedObject(post);
  const quoteAuthorized = quote === null ? null : await verifyQuoteAuthorization(post, quote, options);
  const typeId = getTypeId(post);
  const primaryLang = postLanguage(post);
  const vis = classifyVisibility(post, options.activity ?? null, options.authorActor ?? null);
  const translations = extractReceivedTranslations(post, primaryLang, poll, optionNames, attachmentNamesList);
  return {
    object_iri: post.id.href,
    url: href(post.url),
    type: (typeId.hash.slice(1) || typeId.href) as TimelineObject["type"],
    author,
    name: plain(post.name, 4096),
    summary: plain(post.summary, 16384),
    sensitive: post.sensitive ?? false,
    content_html: content,
    language: primaryLang,
    published_at: seconds(post.published),
    updated_at: seconds(post.updated),
    attachments,
    poll,
    context: post.contextIds[0]?.href ?? null,
    in_reply_to: post.replyTargetId?.href ?? null,
    quote,
    quote_authorized: quoteAuthorized,
    visibility: vis.visibility,
    target_kb_iri: vis.target_kb_iri,
    direct_recipients: vis.direct_recipients,
    translations,
  };
}
