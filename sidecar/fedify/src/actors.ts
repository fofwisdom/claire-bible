// Actor dispatcher, handle/profile alias mapping, FEP-3b86 WebFinger links, and NodeInfo 2.1 (FN6).

import type { Context, FederationBuilder } from "@fedify/fedify";
import { Application, Endpoints, Image, Person, PropertyValue, Tombstone } from "@fedify/fedify/vocab";
import { type ActorMedia, type ActorRecord, type InternalApi, SERVER_ACTOR_ID, type ServerConfig } from "./internal_api.ts";

export const SERVER_ACTOR_USERNAME = "claire";
export const PUBLIC_ID = /^[1-9][0-9]{0,18}$/;
const MAX_PROFILE_FIELDS = 4;
const FIELD_URL_RE = /https?:\/\/[^\s<>"']+/g;

export function instant(seconds: number): Temporal.Instant {
  return Temporal.Instant.fromEpochMilliseconds(Math.round(seconds * 1000));
}

function escapeHtml(text: string): string {
  return text.replace(/[&<>"]/g, (ch) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[ch] ?? ch));
}

export function escapeSummaryHtml(text: string): string {
  return escapeHtml(text).replace(/\n/g, "<br/>");
}

function actorMediaImage(media: ActorMedia): Image {
  return new Image({ url: new URL(media.url), mediaType: media.media_type, width: media.width, height: media.height });
}

// Formats a profile field value as HTML and adds safe links for http and https URLs.
export function formatFieldValueHtml(value: string): string {
  let out = "";
  let cursor = 0;
  for (const match of value.matchAll(FIELD_URL_RE)) {
    const index = match.index ?? 0;
    let raw = match[0];
    let trailing = "";
    while (raw.length > 0 && /[.,;:!?)]$/.test(raw)) {
      if (raw.endsWith(")") && (raw.match(/\(/g)?.length ?? 0) >= (raw.match(/\)/g)?.length ?? 0)) break;
      trailing = raw.slice(-1) + trailing;
      raw = raw.slice(0, -1);
    }
    out += escapeHtml(value.slice(cursor, index));
    try {
      const parsed = new URL(raw);
      if (parsed.protocol === "http:" || parsed.protocol === "https:") {
        out += `<a href="${escapeHtml(parsed.href)}" rel="nofollow noopener noreferrer me" translate="no">${escapeHtml(raw)}</a>${escapeHtml(trailing)}`;
        cursor = index + match[0].length;
        continue;
      }
    } catch {
      // An invalid URL stays as plain text.
    }
    out += escapeHtml(match[0]);
    cursor = index + match[0].length;
  }
  return out + escapeHtml(value.slice(cursor));
}

export async function buildPerson(ctx: Context<void>, record: ActorRecord): Promise<Person> {
  const identifier = record.public_id;
  const keys = await ctx.getActorKeyPairs(identifier);
  const attachments = record.fields.slice(0, MAX_PROFILE_FIELDS).map((field) => new PropertyValue({ name: field.name, value: formatFieldValueHtml(field.value) }));
  return new Person({
    id: ctx.getActorUri(identifier),
    preferredUsername: record.username,
    name: record.display_name,
    url: new URL(record.profile_url),
    inbox: ctx.getInboxUri(identifier),
    outbox: ctx.getOutboxUri(identifier),
    followers: ctx.getFollowersUri(identifier),
    following: ctx.getFollowingUri(identifier),
    featured: ctx.getFeaturedUri(identifier),
    featuredTags: ctx.getFeaturedTagsUri(identifier),
    endpoints: new Endpoints({ sharedInbox: ctx.getInboxUri() }),
    publicKey: keys[0]?.cryptographicKey,
    assertionMethods: keys.map((k) => k.multikey),
    published: record.activated_at === null ? null : instant(record.activated_at),
    discoverable: record.discoverable,
    indexable: record.indexable,
    manuallyApprovesFollowers: false,
    ...(record.summary ? { summary: `<p>${escapeSummaryHtml(record.summary)}</p>` } : {}),
    ...(record.icon === null ? {} : { icon: actorMediaImage(record.icon) }),
    ...(record.image === null ? {} : { image: actorMediaImage(record.image) }),
    ...(attachments.length > 0 ? { attachments } : {}),
  });
}

export interface ActorBuilderDeps {
  api: InternalApi;
  origin: string;
  handleHost: string;
  config: () => Promise<ServerConfig>;
  keyPairs: (identifier: string) => Promise<CryptoKeyPair[]>;
}

const ALIAS_PROFILE_PATH = /^\/@([^/]+)\/?$/;

export function registerActors(builder: FederationBuilder<void>, deps: ActorBuilderDeps): void {
  const inbox = (identifier: string) => new URL(`/ap/actors/${identifier}/inbox`, deps.origin);
  const sharedInbox = new URL("/ap/inbox", deps.origin);
  const canonicalHostname = new URL(deps.origin).hostname.toLowerCase();
  const handleHostname = deps.handleHost.split(":")[0].toLowerCase();

  builder
    .setActorDispatcher("/ap/actors/{identifier}", async (ctx, identifier) => {
      if (identifier === SERVER_ACTOR_ID) {
        const config = await deps.config();
        const keys = await ctx.getActorKeyPairs(identifier);
        return new Application({
          id: ctx.getActorUri(identifier),
          preferredUsername: SERVER_ACTOR_USERNAME,
          name: config.handle_host,
          inbox: inbox(identifier),
          endpoints: new Endpoints({ sharedInbox }),
          publicKey: keys[0]?.cryptographicKey,
          assertionMethods: keys.map((k) => k.multikey),
          manuallyApprovesFollowers: true,
        });
      }
      if (!PUBLIC_ID.test(identifier)) return null;
      const result = await deps.api.actorResult(identifier);
      if (result === null) return null;
      if (result.state === "gone") {
        return new Tombstone({ id: ctx.getActorUri(identifier), formerType: Person, deleted: instant(result.gone_at) });
      }
      return await buildPerson(ctx, result.record);
    })
    .mapHandle(async (_ctx, username) => {
      if (username.toLowerCase() === SERVER_ACTOR_USERNAME) return SERVER_ACTOR_ID;
      return (await deps.api.actorByUsername(username))?.public_id ?? null;
    })
    .mapAlias((_ctx, resource) => {
      if (resource.protocol !== "http:" && resource.protocol !== "https:") return null;
      const host = resource.hostname.toLowerCase();
      if (host !== canonicalHostname && host !== handleHostname) return null;
      const match = ALIAS_PROFILE_PATH.exec(resource.pathname);
      if (match === null) return null;
      try {
        const username = decodeURIComponent(match[1]);
        return username ? { username } : null;
      } catch {
        return null;
      }
    })
    .setKeyPairsDispatcher((_ctx, identifier) => deps.keyPairs(identifier));

  // Publish home-server FEP-3b86 Activity Intents and OStatus subscribe templates in WebFinger JRD responses.
  builder.setWebFingerLinksDispatcher(() => [
    { rel: "https://w3id.org/fep/3b86/Follow", template: `${deps.origin}/syndication?intent=follow&object={object}` },
    { rel: "https://w3id.org/fep/3b86/Like", template: `${deps.origin}/syndication?intent=like&object={object}` },
    { rel: "https://w3id.org/fep/3b86/Announce", template: `${deps.origin}/syndication?intent=announce&object={object}` },
    { rel: "https://w3id.org/fep/3b86/Create", template: `${deps.origin}/syndication?inReplyTo={inReplyTo}` },
    { rel: "https://w3id.org/fep/3b86/Object", template: `${deps.origin}/syndication?object={object}` },
    { rel: "http://ostatus.org/schema/1.0/subscribe", template: `${deps.origin}/syndication?uri={uri}` },
  ]);

  builder.setNodeInfoDispatcher("/nodeinfo/2.1", async () => {
    const config = await deps.config();
    return {
      software: { name: config.software.name, version: config.software.version },
      protocols: ["activitypub"],
      openRegistrations: false,
      // Federated actors only. Private non-actor accounts remain hidden (design Section 5.1 rule 6).
      usage: { users: { total: config.federated_actors }, localPosts: config.local_posts, localComments: config.local_comments },
    };
  });
}
