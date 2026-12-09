// Assembles the FederationBuilder from actor, object, collection, and inbox modules plus explicit Fedify 2.4.6 runtime options (FN6).

import { createExponentialBackoffPolicy, createFederationBuilder, type FederationBuilder, type FederationOptions } from "@fedify/fedify";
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
  return builder;
}

export type FederationRuntimeOptions = Pick<FederationOptions<void>, "userAgent" | "documentLoaderTimeout" | "signatureTimeWindow" | "firstKnock" | "inboxChallengePolicy" | "maxHttpSignatures" | "publicKeyTtl" | "httpMessageSignaturesSpecTtl" | "outboxRetryPolicy" | "inboxRetryPolicy" | "taskRetryPolicy" | "trailingSlashInsensitive" | "permanentFailureStatusCodes" | "kvPrefixes">;

export function federationRuntimeOptions(origin: string, softwareVersion: string): FederationRuntimeOptions {
  const retryPolicy = createExponentialBackoffPolicy({
    maxAttempts: 10,
    initialDelay: { seconds: 5 },
    maxDelay: { hours: 12 },
  });
  return {
    userAgent: { software: `ClaireBible/${softwareVersion}`, url: origin },
    documentLoaderTimeout: { seconds: 15 },
    signatureTimeWindow: { hours: 1 },
    firstKnock: "rfc9421",
    inboxChallengePolicy: {
      enabled: true,
      components: ["@method", "@target-uri", "@authority", "content-digest"],
      requestNonce: false,
    },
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
