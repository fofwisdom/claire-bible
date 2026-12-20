/**
 * Sealed preparatory scaffold for remaining Fedify Phase 3 (FN8) deferred hooks.
 *
 * This module is not imported by main.ts, federation.ts, or any live sidecar path. Every exported hook and guard calls requireUnsealed(PHASE3_SEALED_SPEC, operation) and fails closed.
 */

import { BASELINE_COMMIT, BASELINE_CONTRACT_VERSION, BASELINE_FEDIFY_VERSION, requireUnsealed, type SealedFeatureSpec } from "./sealed_prep.ts";

export const PHASE3_ALREADY_COMPLETED_ITEMS: readonly string[] = Object.freeze([
  "FNU3: FEP-ef61/FEP-fe34 portable identity (mapPortableActorId, mapPortableOwner, setHashlinkMediaDispatcher, verifyPortableObject, portableInboxForwarding, fetchPortableMedia) and Move account migration.",
  "FNU6: setObjectDispatcher.authorize (stealth-deny 404 semantics) and FEP-22cd Translation objects.",
  "FNU7: setFollowingDispatcher, unlisted visibility, accounts.moved_locked read-only lock, and pinned notes in /featured.",
]);

export const PHASE3_SEALED_SPEC: SealedFeatureSpec = Object.freeze({
  featureId: "PREP-5-FEDIFY-PHASE3-FN8",
  itemNumber: 5,
  title: `Fedify Phase 3 remaining FN8 deferred hooks (baseline ${BASELINE_COMMIT}, Fedify ${BASELINE_FEDIFY_VERSION}, contract ${BASELINE_CONTRACT_VERSION})`,
  designDocs: Object.freeze([
    "docs/design/FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md",
    "docs/design/USER_HOME_ACTIVITYPUB_DESIGN.md",
    "docs/design/FEDERATION_REMOTE_READING_DESIGN.md",
  ]),
  currentCodeAnchors: Object.freeze([
    "sidecar/fedify/src/federation.ts",
    "sidecar/fedify/src/actors.ts",
    "sidecar/fedify/src/collections.ts",
    "sidecar/fedify/src/objects.ts",
    "sidecar/fedify/src/inbox.ts",
    "sidecar/fedify/src/queues.ts",
    "sidecar/fedify/src/main.ts",
    "src/claire/api/federation_routes.py",
    "src/claire/api/oauth.py",
    "src/claire/api/mastodon_api/routes.py",
  ]),
  redesignRequiredReasons: Object.freeze([
    `Sealed preparation only: redesign against HEAD ${BASELINE_COMMIT} (claire.db v96, client.db v26, auth.db v12) is required before unsealing.`,
    `Align remaining FN8 hooks with Fedify ${BASELINE_FEDIFY_VERSION}, Internal Contract ${BASELINE_CONTRACT_VERSION}, and the Lane A / Lane B boundary.`,
    "Reconcile ActivityPub C2S (setOutboxListeners, setInboxDispatcher, setMediaUploader) with BO1-BO9 built-in OAuth 2.1, FNU5 Mastodon/Flare client API, and accounts.moved_locked (added in claire.db v94; current HEAD e4aa3d10 is claire.db v96 with volatile ingest cockpit telemetry and two-stage meta-graph entry with organic cluster contours).",
    "Match setActorDispatcher.authorize with FNU6 stealth-deny (404) semantics so private or non-actor accounts never leak existence.",
    "Consolidate polling loops in main.ts onto defineTask only after validating fedify.db split queue behavior (fedify_msg_task in queues.ts).",
    "Keep EmojiReact deferred while PI11 is on hold, and separate FEP-7aa9 FeaturedCollection from FNU7 pinned notes in /featured.",
  ]),
  sealed: true as const,
});

export interface C2sDispatcherPlan {
  readonly outboxPath: string;
  readonly inboxPath: string;
  readonly mediaUploadPath: string;
  readonly oauthResource: string;
}

export interface ActorAuthorizePlan {
  readonly actorPath: string;
  readonly stealthDenyStatus: 404;
  readonly allowAnonymousPublicActors: boolean;
}

export interface LikedCollectionPlan {
  readonly path: string;
  readonly respectsHideCollections: boolean;
  readonly pageSize: number;
}

export interface EmojiReactPlan {
  readonly enabled: false;
  readonly holdDecision: "PI11";
  readonly allowedContentModes: readonly ("unicode" | "custom_emoji")[];
}

export interface FeaturedCollectionPlan {
  readonly fep: "FEP-7aa9";
  readonly path: string;
  readonly separateFromPinnedNotes: true;
  readonly maxItems: number;
}

export function registerSealedPhase3Hooks(_builder: unknown): never {
  return requireUnsealed(PHASE3_SEALED_SPEC, "registerSealedPhase3Hooks");
}

export function prepareC2sOutboxListeners(_plan: C2sDispatcherPlan): never {
  return requireUnsealed(PHASE3_SEALED_SPEC, "prepareC2sOutboxListeners");
}

export function prepareC2sInboxDispatcher(_plan: C2sDispatcherPlan): never {
  return requireUnsealed(PHASE3_SEALED_SPEC, "prepareC2sInboxDispatcher");
}

export function prepareC2sMediaUploader(_plan: C2sDispatcherPlan): never {
  return requireUnsealed(PHASE3_SEALED_SPEC, "prepareC2sMediaUploader");
}

export function prepareActorAuthorize(_plan: ActorAuthorizePlan): never {
  return requireUnsealed(PHASE3_SEALED_SPEC, "prepareActorAuthorize");
}

export function prepareLikedDispatcher(_plan: LikedCollectionPlan): never {
  return requireUnsealed(PHASE3_SEALED_SPEC, "prepareLikedDispatcher");
}

export function prepareRouteActivity(_targetLane: "lane_a" | "lane_b"): never {
  return requireUnsealed(PHASE3_SEALED_SPEC, "prepareRouteActivity");
}

export function prepareDefineTask(_taskName: string): never {
  return requireUnsealed(PHASE3_SEALED_SPEC, "prepareDefineTask");
}

export function prepareEmojiReact(_plan: EmojiReactPlan): never {
  return requireUnsealed(PHASE3_SEALED_SPEC, "prepareEmojiReact");
}

export function prepareFeaturedCollection(_plan: FeaturedCollectionPlan): never {
  return requireUnsealed(PHASE3_SEALED_SPEC, "prepareFeaturedCollection");
}
