import assert from "node:assert/strict";
import {
  PHASE3_ALREADY_COMPLETED_ITEMS,
  PHASE3_SEALED_SPEC,
  prepareActorAuthorize,
  prepareC2sInboxDispatcher,
  prepareC2sMediaUploader,
  prepareC2sOutboxListeners,
  prepareDefineTask,
  prepareEmojiReact,
  prepareFeaturedCollection,
  prepareLikedDispatcher,
  prepareRouteActivity,
  registerSealedPhase3Hooks,
} from "../src/phase3_prep.ts";
import { SealedPreparationError } from "../src/sealed_prep.ts";

function assertSealed(operation: string, fn: () => unknown): void {
  assert.throws(
    fn,
    (error: unknown) => {
      assert.ok(error instanceof SealedPreparationError);
      assert.equal(error.featureId, PHASE3_SEALED_SPEC.featureId);
      assert.equal(error.operation, operation);
      assert.match(error.message, /SEALED PREPARATION ONLY/);
      return true;
    },
  );
}

Deno.test("phase3_prep metadata stays sealed and lists completed FN8 items", () => {
  assert.equal(PHASE3_SEALED_SPEC.sealed, true);
  assert.equal(PHASE3_SEALED_SPEC.featureId, "PREP-5-FEDIFY-PHASE3-FN8");
  assert.equal(PHASE3_SEALED_SPEC.itemNumber, 5);
  assert.ok(PHASE3_SEALED_SPEC.redesignRequiredReasons.length >= 4);
  assert.ok(PHASE3_ALREADY_COMPLETED_ITEMS.length >= 3);
});

Deno.test("phase3_prep hook and every per-capability guard fail closed", () => {
  const c2sPlan = {
    outboxPath: "/ap/actors/{identifier}/outbox",
    inboxPath: "/ap/actors/{identifier}/inbox",
    mediaUploadPath: "/ap/media",
    oauthResource: "https://example.test/api/mastodon",
  };
  assertSealed("registerSealedPhase3Hooks", () => registerSealedPhase3Hooks({}));
  assertSealed("prepareC2sOutboxListeners", () => prepareC2sOutboxListeners(c2sPlan));
  assertSealed("prepareC2sInboxDispatcher", () => prepareC2sInboxDispatcher(c2sPlan));
  assertSealed("prepareC2sMediaUploader", () => prepareC2sMediaUploader(c2sPlan));
  assertSealed(
    "prepareActorAuthorize",
    () => prepareActorAuthorize({ actorPath: "/ap/actors/{identifier}", stealthDenyStatus: 404, allowAnonymousPublicActors: true }),
  );
  assertSealed(
    "prepareLikedDispatcher",
    () => prepareLikedDispatcher({ path: "/ap/actors/{identifier}/liked", respectsHideCollections: true, pageSize: 20 }),
  );
  assertSealed("prepareRouteActivity", () => prepareRouteActivity("lane_a"));
  assertSealed("prepareDefineTask", () => prepareDefineTask("outbox_poll"));
  assertSealed(
    "prepareEmojiReact",
    () => prepareEmojiReact({ enabled: false, holdDecision: "PI11", allowedContentModes: ["unicode"] }),
  );
  assertSealed(
    "prepareFeaturedCollection",
    () => prepareFeaturedCollection({ fep: "FEP-7aa9", path: "/ap/actors/{identifier}/collections", separateFromPinnedNotes: true, maxItems: 25 }),
  );
});

Deno.test("live sidecar entry points do not import phase3_prep.ts", async () => {
  const mainSource = await Deno.readTextFile(new URL("../src/main.ts", import.meta.url));
  const federationSource = await Deno.readTextFile(new URL("../src/federation.ts", import.meta.url));
  assert.equal(mainSource.includes("phase3_prep"), false);
  assert.equal(federationSource.includes("phase3_prep"), false);
});
