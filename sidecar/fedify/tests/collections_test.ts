// Collections dispatcher tests: FEP-8fcf followers synchronization, actor featured items, and actor featured tags.

import assert from "node:assert/strict";
import { generateCryptoKeyPair, MemoryKvStore, signRequest } from "@fedify/fedify";
import { Application, CryptographicKey, Endpoints } from "@fedify/fedify/vocab";
import { InternalApi } from "../src/internal_api.ts";
import { Sidecar } from "../src/sidecar.ts";
import { fakeClaire, fixture, KEY } from "./fixtures.ts";

const ORIGIN = "https://claire.example.com";
const ALICE = "116412345678901234";
const ALICE_DID = "did:key:z6MkjiPhkzwUoc1hbLK8EsfUEX43FvYu5Uu58cnVvo5rqTLV";
const ALICE_URL = `${ORIGIN}/.well-known/apgateway/${ALICE_DID}/ap/actors/${ALICE}`;
const AS2 = "application/activity+json";

Deno.test("followers returns totalItems only anonymously and filters by signed ?base-url= origin", async () => {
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

  fake.overrides.set(`GET /internal/federation/v1/actors/${ALICE}/followers?limit=1`, {
    status: 200,
    response: {
      public_id: ALICE,
      total: 3,
      items: [(fixture("followers").response.items as unknown[])[0]],
      next_max_id: null,
    },
  });
  fake.overrides.set(`GET /internal/federation/v1/actors/${ALICE}/followers?limit=80`, {
    status: 200,
    response: {
      public_id: ALICE,
      total: 3,
      items: [
        ...(fixture("followers").response.items as unknown[]),
        ...(fixture("followers_next").response.items as unknown[]),
      ],
      next_max_id: null,
    },
  });

  try {
    // Anonymous root GET returns totalItems only without exposing follower IRIs.
    const anon = await sidecar.handle(new Request(`${ALICE_URL}/followers`, { headers: { accept: AS2 } }));
    assert.equal(anon.status, 200);
    const anonJson = await anon.json();
    assert.equal(anonJson.totalItems, 3);
    assert.equal(anonJson.orderedItems, undefined);
    assert.equal(anonJson.first, undefined);

    // Unsigned ?base-url= does not expose matching followers.
    const unsignedSync = await sidecar.handle(new Request(`${ALICE_URL}/followers?base-url=${encodeURIComponent("https://remote.example/")}`, { headers: { accept: AS2 } }));
    assert.equal(unsignedSync.status, 200);
    const unsignedJson = await unsignedSync.json();
    assert.deepEqual(unsignedJson.orderedItems ?? [], []);

    // Signed ?base-url= matching signer origin returns only that origin's followers.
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
