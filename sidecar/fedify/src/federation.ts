// Assembles the FederationBuilder from actor, object, collection, and inbox modules plus explicit Fedify 2.4.7 runtime options (FN6).

import { actorDehydrator, type ActivityTransformer, autoIdAssigner, createExponentialBackoffPolicy, createFederationBuilder, type FederationBuilder, type FederationOptions } from "@fedify/fedify";
import { encodeMultibase } from "@fedify/vocab-runtime";
import { getRetainedSignedRepresentation } from "@fedify/vocab-runtime/internal/signed-representation";
import { type ActorBuilderDeps, registerActors } from "./actors.ts";
import { type CollectionBuilderDeps, registerCollections } from "./collections.ts";
import { type InboxBuilderDeps, registerInbox } from "./inbox.ts";
import { type DeliveryGone } from "./internal_api.ts";
import { type ObjectBuilderDeps, registerObjects } from "./objects.ts";
import { ALL_KV_PREFIXES } from "./purge.ts";

export interface FederationAssemblyDeps extends ActorBuilderDeps, ObjectBuilderDeps, CollectionBuilderDeps, InboxBuilderDeps {
  onPermanentFailure: (gone: DeliveryGone) => Promise<void>;
}

export function assembleFederationBuilder(deps: FederationAssemblyDeps): FederationBuilder<void> {
  const builder = createFederationBuilder<void>();
  builder.setOutboxPermanentFailureHandler(async (_ctx, values) => {
    await deps.onPermanentFailure({
      inbox: values.inbox.href,
      status: values.statusCode > 0 ? values.statusCode : null,
      reason: values.reason,
      actor_ids: values.actorIds.map((id) => id.href),
    });
  });
  registerActors(builder, deps);
  registerObjects(builder, deps);
  registerCollections(builder, deps);
  registerInbox(builder, deps);
  builder.setHashlinkMediaDispatcher(async (ctx, media) => {
    const canonicalDigest = new TextDecoder().decode(encodeMultibase("base58btc", media.multihash));
    const method = ctx.request.method === "HEAD" ? "HEAD" : "GET";
    const upstream = await deps.api.hashlinkMedia(canonicalDigest, method, ctx.request.headers.get("range"));
    if (upstream === null) return null;
    const headers = new Headers();
    for (const name of ["content-type", "content-length", "content-range", "accept-ranges"]) {
      const value = upstream.headers.get(name);
      if (value !== null) headers.set(name, value);
    }
    if (upstream.status === 200) {
      headers.set("cache-control", "public, max-age=31536000, immutable");
    } else {
      headers.set("cache-control", "private, no-store");
    }
    headers.set("x-content-type-options", "nosniff");
    return new Response(method === "HEAD" ? null : upstream.body, { status: upstream.status, headers });
  });
  return builder;
}

export type FederationRuntimeOptions = Pick<FederationOptions<void>, "userAgent" | "documentLoaderTimeout" | "signatureTimeWindow" | "firstKnock" | "inboxChallengePolicy" | "portableInboxForwarding" | "activityTransformers" | "maxHttpSignatures" | "publicKeyTtl" | "httpMessageSignaturesSpecTtl" | "outboxRetryPolicy" | "inboxRetryPolicy" | "taskRetryPolicy" | "trailingSlashInsensitive" | "permanentFailureStatusCodes" | "kvPrefixes">;

// Preserve pre-signed portable activities instead of cloning them inside actorDehydrator, keeping their captured JSON-LD representation intact.
const preserveSignedActorDehydrator: ActivityTransformer<void> = (activity, ctx) => (
  getRetainedSignedRepresentation(activity) !== undefined ? activity : actorDehydrator(activity, ctx)
);

export function federationRuntimeOptions(origin: string, softwareVersion: string): FederationRuntimeOptions {
  const retryPolicy = createExponentialBackoffPolicy({
    maxAttempts: 10,
    initialDelay: { seconds: 5 },
    maxDelay: { hours: 12 },
  });
  return {
    userAgent: { software: `ClaireBible/${softwareVersion}`, url: origin },
    documentLoaderTimeout: { seconds: 10 },
    signatureTimeWindow: { hours: 1 },
    firstKnock: "rfc9421",
    inboxChallengePolicy: {
      enabled: true,
      components: ["@method", "@target-uri", "@authority", "content-digest"],
      requestNonce: false,
    },
    portableInboxForwarding: {
      maxTargets: 5,
      ttl: { days: 30 },
      deadline: { seconds: 10 },
    },
    activityTransformers: [autoIdAssigner, preserveSignedActorDehydrator],
    maxHttpSignatures: 10,
    publicKeyTtl: { days: 30 },
    httpMessageSignaturesSpecTtl: { days: 90 },
    outboxRetryPolicy: retryPolicy,
    inboxRetryPolicy: retryPolicy,
    taskRetryPolicy: retryPolicy,
    trailingSlashInsensitive: false,
    permanentFailureStatusCodes: [404, 410],
    kvPrefixes: ALL_KV_PREFIXES,
  };
}
