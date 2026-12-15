// Collections dispatcher tests: public followers/following pagination, per-account hide_collections, FEP-8fcf followers synchronization, actor featured items, and actor featured tags.

import assert from "node:assert/strict";
import { generateCryptoKeyPair, MemoryKvStore, signRequest } from "@fedify/fedify";
import { Application, CryptographicKey, Endpoints } from "@fedify/fedify/vocab";
import { COLLECTION_PAGE_SIZE } from "../src/collections.ts";
import { InternalApi } from "../src/internal_api.ts";
import { Sidecar } from "../src/sidecar.ts";
import { fakeClaire, fixture, KEY } from "./fixtures.ts";

const ORIGIN = "https://claire.example.com";
const ALICE = "116412345678901234";
const ALICE_DID = "did:key:z6MkjiPhkzwUoc1hbLK8EsfUEX43FvYu5Uu58cnVvo5rqTLV";
const ALICE_URL = `${ORIGIN}/.well-known/apgateway/${ALICE_DID}/ap/actors/${ALICE}`;
const AS2 = "application/activity+json";

Deno.test("followers and following paginate when hide_collections is false, hide items when true, and preserve signed ?base-url= sync and outbound delivery", async () => {
  const fake = fakeClaire();
  fake.config = { allow_private_addresses: true };
  const api = new InternalApi({ key: KEY, transport: fake.transport, now: () => fake.now });
  const sidecar = new Sidecar({ api, kv: new MemoryKvStore(), now: () => fake.now });
  const remoteKey = await generateCryptoKeyPair("RSASSA-PKCS1-v1_5");
  const remoteActorUrl = "https://remote.example/ap/actors/server";
  const remoteDoc = await new Application({
    id: new URL(remoteActorUrl),
    preferredUsername: "remote",
    inbox: new URL("https://remote.example/inbox"),
    endpoints: new Endpoints({ sharedInbox: new URL("https://remote.example/inbox") }),
    publicKey: new CryptographicKey({ id: new URL(`${remoteActorUrl}#main-key`), owner: new URL(remoteActorUrl), publicKey: remoteKey.publicKey }),
  }).toJsonLd();

  const realFetch = globalThis.fetch;
  globalThis.fetch = ((input: RequestInfo | URL) => {
    const url = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
    if (url.startsWith(remoteActorUrl)) {
      return Promise.resolve(new Response(JSON.stringify(remoteDoc), { status: 200, headers: { "content-type": AS2 } }));
    }
    return Promise.resolve(new Response("Not Found", { status: 404 }));
  }) as typeof fetch;

  const firstFollowers = fixture("followers").response.items as unknown[];
  const nextFollowers = fixture("followers_next").response.items as unknown[];
  fake.overrides.set(`GET /internal/federation/v1/actors/${ALICE}/followers?limit=1`, {
    status: 200,
    response: { public_id: ALICE, total: 3, items: [firstFollowers[0]], next_max_id: "716412345678901233" },
  });
  fake.overrides.set(`GET /internal/federation/v1/actors/${ALICE}/followers?limit=${COLLECTION_PAGE_SIZE}`, {
    status: 200,
    response: { public_id: ALICE, total: 3, items: firstFollowers, next_max_id: "716412345678901232" },
  });
  fake.overrides.set(`GET /internal/federation/v1/actors/${ALICE}/followers?limit=${COLLECTION_PAGE_SIZE}&max_id=716412345678901232`, {
    status: 200,
    response: { public_id: ALICE, total: 3, items: nextFollowers, next_max_id: null },
  });
  fake.overrides.set(`GET /internal/federation/v1/actors/${ALICE}/followers?limit=80`, {
    status: 200,
    response: { public_id: ALICE, total: 3, items: [...firstFollowers, ...nextFollowers], next_max_id: null },
  });

  fake.overrides.set(`GET /internal/federation/v1/actors/${ALICE}/following?limit=1`, {
    status: 200,
    response: { public_id: ALICE, total: 2, items: [{ id: "10", actor_iri: "https://remote.example/users/dan" }], next_max_id: "10" },
  });
  fake.overrides.set(`GET /internal/federation/v1/actors/${ALICE}/following?limit=${COLLECTION_PAGE_SIZE}`, {
    status: 200,
    response: { public_id: ALICE, total: 2, items: [{ id: "10", actor_iri: "https://remote.example/users/dan" }], next_max_id: "10" },
  });
  fake.overrides.set(`GET /internal/federation/v1/actors/${ALICE}/following?limit=${COLLECTION_PAGE_SIZE}&max_id=10`, {
    status: 200,
    response: { public_id: ALICE, total: 2, items: [{ id: "3", actor_iri: "https://other.example/users/erin" }], next_max_id: null },
  });

  try {
    // Public GET (hide_collections: false) exposes paginated followers and following.
    const followersRoot = await (await sidecar.handle(new Request(`${ALICE_URL}/followers`, { headers: { accept: AS2 } }))).json();
    assert.equal(followersRoot.totalItems, 3);
    assert.equal(followersRoot.first, `${ALICE_URL}/followers?cursor=`);
    assert.equal(followersRoot.orderedItems, undefined);

    const followersPage1 = await (await sidecar.handle(new Request(followersRoot.first, { headers: { accept: AS2 } }))).json();
    assert.deepEqual(followersPage1.orderedItems, ["https://remote.example/users/u3", "https://remote.example/users/u2"]);
    assert.equal(followersPage1.next, `${ALICE_URL}/followers?cursor=716412345678901232`);

    const followersPage2 = await (await sidecar.handle(new Request(followersPage1.next, { headers: { accept: AS2 } }))).json();
    assert.deepEqual(followersPage2.orderedItems, ["https://remote.example/users/u1"]);
    assert.equal(followersPage2.next, undefined);

    const followingRoot = await (await sidecar.handle(new Request(`${ALICE_URL}/following`, { headers: { accept: AS2 } }))).json();
    assert.equal(followingRoot.totalItems, 2);
    assert.equal(followingRoot.first, `${ALICE_URL}/following?cursor=`);
    assert.equal(followingRoot.orderedItems, undefined);

    const followingPage1 = await (await sidecar.handle(new Request(followingRoot.first, { headers: { accept: AS2 } }))).json();
    assert.deepEqual(followingPage1.orderedItems, ["https://remote.example/users/dan"]);
    assert.equal(followingPage1.next, `${ALICE_URL}/following?cursor=10`);

    const followingPage2 = await (await sidecar.handle(new Request(followingPage1.next, { headers: { accept: AS2 } }))).json();
    assert.deepEqual(followingPage2.orderedItems, ["https://other.example/users/erin"]);
    assert.equal(followingPage2.next, undefined);

    // Invalid cursor and non-actor identifiers return 404.
    assert.equal((await sidecar.handle(new Request(`${ALICE_URL}/followers?cursor=bad`, { headers: { accept: AS2 } }))).status, 404);
    assert.equal((await sidecar.handle(new Request(`${ALICE_URL}/following?cursor=bad`, { headers: { accept: AS2 } }))).status, 404);
    assert.equal((await sidecar.handle(new Request(`${ORIGIN}/ap/actors/316412345678901234/following`, { headers: { accept: AS2 } }))).status, 404);
    assert.equal((await sidecar.handle(new Request(`${ORIGIN}/ap/actors/server/following`, { headers: { accept: AS2 } }))).status, 404);

    // Switch actor to hide_collections: true.
    fake.overrides.set(`GET /internal/federation/v1/actors/${ALICE}`, {
      status: 200,
      response: { ...fixture("actor").response, hide_collections: true },
    });

    // Public root GET returns totalItems only without exposing follower or following IRIs.
    const hiddenFollowers = await (await sidecar.handle(new Request(`${ALICE_URL}/followers`, { headers: { accept: AS2 } }))).json();
    assert.equal(hiddenFollowers.totalItems, 3);
    assert.equal(hiddenFollowers.orderedItems, undefined);
    assert.equal(hiddenFollowers.first, undefined);
    assert.equal((await sidecar.handle(new Request(`${ALICE_URL}/followers?cursor=`, { headers: { accept: AS2 } }))).status, 404);

    const hiddenFollowing = await (await sidecar.handle(new Request(`${ALICE_URL}/following`, { headers: { accept: AS2 } }))).json();
    assert.equal(hiddenFollowing.totalItems, 2);
    assert.equal(hiddenFollowing.orderedItems, undefined);
    assert.equal(hiddenFollowing.first, undefined);
    assert.equal((await sidecar.handle(new Request(`${ALICE_URL}/following?cursor=`, { headers: { accept: AS2 } }))).status, 404);

    // Outbound delivery still sees all recipients regardless of hide_collections: true.
    assert.deepEqual(
      (await sidecar.deliveryRecipients(ALICE)).map((r) => r.id?.href),
      ["https://remote.example/users/u3", "https://remote.example/users/u2", "https://remote.example/users/u1"],
    );

    // Unsigned ?base-url= does not expose matching followers.
    const unsignedSync = await sidecar.handle(new Request(`${ALICE_URL}/followers?base-url=${encodeURIComponent("https://remote.example/")}`, { headers: { accept: AS2 } }));
    assert.equal(unsignedSync.status, 200);
    const unsignedJson = await unsignedSync.json();
    assert.deepEqual(unsignedJson.orderedItems ?? [], []);

    // Signed ?base-url= matching signer origin returns only that origin's followers (unpaginated), even when hide_collections is true!
    const matchingReq = await signRequest(
      new Request(`${ALICE_URL}/followers?base-url=${encodeURIComponent("https://remote.example/")}`, { headers: { accept: AS2 } }),
      remoteKey.privateKey,
      new URL(`${remoteActorUrl}#main-key`),
    );
    const signedSync = await sidecar.handle(matchingReq);
    assert.equal(signedSync.status, 200);
    const signedJson = await signedSync.json();
    assert.deepEqual(signedJson.orderedItems, [
      "https://remote.example/users/u3",
      "https://remote.example/users/u2",
      "https://remote.example/users/u1",
    ]);

    // Signed request from remote.example asking for other.example yields empty list.
    const mismatchReq = await signRequest(
      new Request(`${ALICE_URL}/followers?base-url=${encodeURIComponent("https://other.example/")}`, { headers: { accept: AS2 } }),
      remoteKey.privateKey,
      new URL(`${remoteActorUrl}#main-key`),
    );
    const mismatchSync = await sidecar.handle(mismatchReq);
    assert.equal(mismatchSync.status, 200);
    const mismatchJson = await mismatchSync.json();
    assert.deepEqual(mismatchJson.orderedItems ?? [], []);
  } finally {
    globalThis.fetch = realFetch;
  }
});

Deno.test("actor Person references and serves /featured and /tags collections", async () => {
  const fake = fakeClaire();
  const api = new InternalApi({ key: KEY, transport: fake.transport, now: () => fake.now });
  const sidecar = new Sidecar({ api, kv: new MemoryKvStore(), now: () => fake.now });
  fake.overrides.set(`GET /internal/federation/v1/actors/${ALICE}/featured`, {
    status: 200,
    response: fixture("actor_featured").response,
  });
  fake.overrides.set(`GET /internal/federation/v1/actors/${ALICE}/featured-tags`, {
    status: 200,
    response: fixture("actor_featured_tags").response,
  });

  const actor = await (await sidecar.handle(new Request(ALICE_URL, { headers: { accept: AS2 } }))).json();
  assert.equal(actor.featured, `${ALICE_URL}/featured`);
  assert.equal(actor.featuredTags, `${ALICE_URL}/tags`);

  const featuredResp = await sidecar.handle(new Request(`${ALICE_URL}/featured`, { headers: { accept: AS2 } }));
  assert.equal(featuredResp.status, 200);
  const featured = await featuredResp.json();
  assert.equal(featured.totalItems, 1);
  assert.equal(featured.orderedItems.length, 1);
  assert.equal(featured.orderedItems[0].id, `${ORIGIN}/.well-known/apgateway/${ALICE_DID}/ap/objects/816412345678901234`);

  const tagsResp = await sidecar.handle(new Request(`${ALICE_URL}/tags`, { headers: { accept: AS2 } }));
  assert.equal(tagsResp.status, 200);
  const tags = await tagsResp.json();
  assert.equal(tags.totalItems, 1);
  assert.deepEqual(
    (tags.orderedItems as Record<string, unknown>[]).map(({ type, href, name }) => ({ type, href, name })),
    [{ type: "Hashtag", href: "https://claire.example.com/tags/philosophy", name: "#philosophy" }],
  );
});
