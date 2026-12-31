// Actor dispatcher, handle/profile alias mapping, FEP-3b86 WebFinger links, and NodeInfo 2.1 (FN6).

import type { Context, FederationBuilder } from "@fedify/fedify";
import { Application, Endpoints, Image, Person, PropertyValue, Service, Tombstone } from "@fedify/fedify/vocab";
import { type ActorMedia, type ActorRecord, type AgentActorRecord, type InternalApi, SCRIPTORIUM_ACTOR_ID, SERVER_ACTOR_ID, type ServerConfig } from "./internal_api.ts";
import { actorPortablePath, compatibleActorId, compatibleActorSubId, compatibleHashlinkUrl, type DidKeyMaterial, parseGatewayPath, portableIdUrl, signIfPortable } from "./portable.ts";

export const SERVER_ACTOR_USERNAME = "claire";
export const SCRIPTORIUM_ACTOR_USERNAME = "scriptorium";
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

function actorMediaImage(media: ActorMedia, record: ActorRecord): Image {
  const hashlinkUrl = compatibleHashlinkUrl(record.portable_did, media.digest_multibase, record.gateways);
  return new Image({
    url: hashlinkUrl ?? new URL(media.url),
    mediaType: media.media_type,
    width: media.width,
    height: media.height,
    ...(hashlinkUrl !== null && media.digest_multibase !== null ? { digestMultibase: media.digest_multibase } : {}),
  });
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

export async function buildPerson(ctx: Context<void>, record: ActorRecord, didKey: DidKeyMaterial | null = null): Promise<Person> {
  const identifier = record.public_id;
  const keys = await ctx.getActorKeyPairs(identifier);
  const attachments = record.fields.slice(0, MAX_PROFILE_FIELDS).map((field) => new PropertyValue({ name: field.name, value: formatFieldValueHtml(field.value) }));
  const gateways = record.gateways.map((gateway) => new URL(gateway));
  const aliases = record.aliases.map((alias) => new URL(alias));
  const id = compatibleActorId(record, () => ctx.getActorUri(identifier));
  // The key owner and the controller are the actor ID of this document. Fedify gives the canonical ap+ef61 IRI for a portable actor, but a server without FEP-ef61 (Mastodon) accepts a key only when its owner is the URI of the actor document.
  const publicKey = keys[0]?.cryptographicKey.clone({ owner: id });
  const assertionMethods = keys.map((k) => k.multikey.clone({ controller: id }));
  const person = new Person({
    id,
    preferredUsername: record.username,
    name: record.display_name,
    url: new URL(record.profile_url),
    inbox: compatibleActorSubId(record, "/inbox", () => ctx.getInboxUri(identifier)),
    outbox: compatibleActorSubId(record, "/outbox", () => ctx.getOutboxUri(identifier)),
    followers: compatibleActorSubId(record, "/followers", () => ctx.getFollowersUri(identifier)),
    following: compatibleActorSubId(record, "/following", () => ctx.getFollowingUri(identifier)),
    featured: compatibleActorSubId(record, "/featured", () => ctx.getFeaturedUri(identifier)),
    featuredTags: compatibleActorSubId(record, "/tags", () => ctx.getFeaturedTagsUri(identifier)),
    endpoints: new Endpoints({ sharedInbox: ctx.getInboxUri() }),
    publicKey,
    assertionMethods,
    ...(gateways.length > 0 ? { gateways } : {}),
    ...(aliases.length > 0 ? { aliases } : {}),
    ...(record.moved_to !== null ? { successor: new URL(record.moved_to) } : {}),
    published: record.activated_at === null ? null : instant(record.activated_at),
    discoverable: record.discoverable,
    indexable: record.indexable,
    manuallyApprovesFollowers: false,
    ...(record.summary ? { summary: `<p>${escapeSummaryHtml(record.summary)}</p>` } : {}),
    ...(record.icon === null ? {} : { icon: actorMediaImage(record.icon, record) }),
    ...(record.image === null ? {} : { image: actorMediaImage(record.image, record) }),
    ...(attachments.length > 0 ? { attachments } : {}),
  });
  return record.portable_did === null ? person : await signIfPortable(person, didKey, ctx.contextLoader);
}

export async function buildScriptorium(ctx: Context<void>, sharedInbox: URL): Promise<Application> {
  const id = ctx.getActorUri(SCRIPTORIUM_ACTOR_ID);
  const keys = await ctx.getActorKeyPairs(SCRIPTORIUM_ACTOR_ID);
  return new Application({
    id,
    preferredUsername: SCRIPTORIUM_ACTOR_USERNAME,
    name: "Scriptorium",
    summary: "<p>Automated knowledge base contributor announcements for this server.</p>",
    inbox: ctx.getInboxUri(SCRIPTORIUM_ACTOR_ID),
    outbox: ctx.getOutboxUri(SCRIPTORIUM_ACTOR_ID),
    followers: ctx.getFollowersUri(SCRIPTORIUM_ACTOR_ID),
    endpoints: new Endpoints({ sharedInbox }),
    publicKey: keys[0]?.cryptographicKey.clone({ owner: id }),
    assertionMethods: keys.map((k) => k.multikey.clone({ controller: id })),
    discoverable: true,
    indexable: true,
    manuallyApprovesFollowers: false,
  });
}

export async function buildAgentService(ctx: Context<void>, record: AgentActorRecord, sharedInbox: URL): Promise<Service> {
  const id = ctx.getActorUri(record.public_id);
  const keys = await ctx.getActorKeyPairs(record.public_id);
  const attachments = record.fields.map((field) => new PropertyValue({ name: field.name, value: formatFieldValueHtml(field.value) }));
  return new Service({
    id,
    preferredUsername: record.handle_local,
    name: record.display_name,
    attribution: ctx.getActorUri(record.owner_public_id),
    inbox: ctx.getInboxUri(record.public_id),
    outbox: ctx.getOutboxUri(record.public_id),
    followers: ctx.getFollowersUri(record.public_id),
    endpoints: new Endpoints({ sharedInbox }),
    publicKey: keys[0]?.cryptographicKey.clone({ owner: id }),
    assertionMethods: keys.map((k) => k.multikey.clone({ controller: id })),
    published: instant(record.created_at),
    discoverable: true,
    indexable: true,
    manuallyApprovesFollowers: false,
    ...(record.persona_summary ? { summary: `<p>${escapeSummaryHtml(record.persona_summary)}</p>` } : {}),
    ...(attachments.length > 0 ? { attachments } : {}),
  });
}

export interface ActorBuilderDeps {
  api: InternalApi;
  origin: string;
  handleHost: string;
  config: () => Promise<ServerConfig>;
  keyPairs: (identifier: string) => Promise<CryptoKeyPair[]>;
  didKey: (identifier: string) => Promise<DidKeyMaterial | null>;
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
      if (identifier === SCRIPTORIUM_ACTOR_ID) {
        return await buildScriptorium(ctx, sharedInbox);
      }
      if (!PUBLIC_ID.test(identifier)) return null;
      const result = await deps.api.actorResult(identifier);
      if (result === null) {
        const agent = await deps.api.agentActor(identifier);
        return agent === null ? null : await buildAgentService(ctx, agent, sharedInbox);
      }
      if (result.state === "gone") {
        const didKey = ctx.portableRequest ? await deps.didKey(identifier) : null;
        const tombstoneId = ctx.portableRequest ? ctx.portableRequest.id : ctx.getActorUri(identifier);
        return await signIfPortable(new Tombstone({ id: tombstoneId, formerType: Person, deleted: instant(result.gone_at) }), didKey, ctx.contextLoader);
      }
      return await buildPerson(ctx, result.record, await deps.didKey(identifier));
    })
    .mapPortableActorId(async (_ctx, identifier) => {
      if (identifier === SERVER_ACTOR_ID || identifier === SCRIPTORIUM_ACTOR_ID || !PUBLIC_ID.test(identifier)) return null;
      const actor = await deps.api.actor(identifier);
      if (actor === null || actor.portable_did === null) return null;
      return portableIdUrl(actor.portable_did, actorPortablePath(actor.public_id, actor.portable_actor_path));
    })
    .mapHandle(async (_ctx, username) => {
      const lower = username.toLowerCase();
      if (lower === SERVER_ACTOR_USERNAME) return SERVER_ACTOR_ID;
      if (lower === SCRIPTORIUM_ACTOR_USERNAME) return SCRIPTORIUM_ACTOR_ID;
      const human = await deps.api.actorByUsername(username);
      if (human !== null) return human.public_id;
      if (lower.includes(".")) {
        const agent = await deps.api.agentActorByHandle(lower);
        if (agent !== null) return agent.public_id;
      }
      return null;
    })
    .mapAlias(async (_ctx, resource) => {
      if (resource.protocol !== "http:" && resource.protocol !== "https:") return null;
      const host = resource.hostname.toLowerCase();
      if (host !== canonicalHostname && host !== handleHostname) return null;
      const gateway = parseGatewayPath(resource.pathname);
      if (gateway !== null) {
        const actorMatch = /^\/ap\/actors\/([1-9][0-9]{0,18})$/.exec(gateway.path);
        if (actorMatch !== null) return { identifier: actorMatch[1] };
        const resolved = await deps.api.portable(gateway.did, gateway.path);
        return resolved?.state === "found" && resolved.kind === "actor" ? { identifier: resolved.public_id } : null;
      }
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
