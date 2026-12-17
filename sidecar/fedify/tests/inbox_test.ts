// Inbox of the sidecar (unit FP2-3): signature check by Fedify, decision by Claire, Accept and Reject, blocked domains, body limit, and the followers collection.
// All servers are in this process. The remote server is a key pair, an actor document in the document loader, and a capture of outbound requests.

import assert from "node:assert/strict";
import { generateCryptoKeyPair, getDocumentLoader, MemoryKvStore, signObject, signRequest, verifyRequest } from "@fedify/fedify";
import { type Activity, Add, Announce, Block, Create, CryptographicKey, Delete, Endpoints, Flag, Follow, Like, Move, Multikey, Note, Person, PUBLIC_COLLECTION, Remove, Undo } from "@fedify/fedify/vocab";
import { COLLECTION_PAGE_SIZE } from "../src/collections.ts";
import { InternalApi } from "../src/internal_api.ts";
import { didKeyMaterialFromPair } from "../src/portable.ts";
import { Sidecar } from "../src/sidecar.ts";
import { fakeClaire, fixture, KEY } from "./fixtures.ts";

const ORIGIN = "https://claire.example.com";
const ALICE = "116412345678901234";
const ALICE_DID = "did:key:z6MkjiPhkzwUoc1hbLK8EsfUEX43FvYu5Uu58cnVvo5rqTLV";
const ALICE_URL = `${ORIGIN}/.well-known/apgateway/${ALICE_DID}/ap/actors/${ALICE}`;
const AS2 = "application/activity+json";
const ACCEPTED = { decision: "accepted", reply: "accept", reason: null };

const remoteKeys = await generateCryptoKeyPair("RSASSA-PKCS1-v1_5");
const remoteEdKeys = await generateCryptoKeyPair("Ed25519");

interface Delivery {
  url: string;
  request: Request;
  body: Record<string, unknown>;
}

async function remoteActor(iri: string): Promise<unknown> {
  const host = new URL(iri).origin;
  const actor = new Person({
    id: new URL(iri),
    preferredUsername: iri.split("/").pop(),
    inbox: new URL(`${iri}/inbox`),
    endpoints: new Endpoints({ sharedInbox: new URL(`${host}/inbox`) }),
    publicKey: new CryptographicKey({ id: new URL(`${iri}#main-key`), owner: new URL(iri), publicKey: remoteKeys.publicKey }),
    assertionMethod: new Multikey({ id: new URL(`${iri}#ed25519-key`), controller: new URL(iri), publicKey: remoteEdKeys.publicKey }),
  });
  return await actor.toJsonLd();
}

function setup() {
  const fake = fakeClaire();
  const api = new InternalApi({ key: KEY, transport: fake.transport, now: () => fake.now });
  const standard = getDocumentLoader();
  const fetched: string[] = [];
  // The loader of the remote server in the checks of this file. Fedify has the standard contexts in its code, so the standard loader needs no network for them.
  const loader = async (url: string) => {
    const target = new URL(url);
    if (target.hostname.endsWith(".example") && target.origin !== ORIGIN) return { contextUrl: null, documentUrl: url, document: await remoteActor(url.split("#")[0]) };
    return await standard(url);
  };
  const sidecar = new Sidecar({ api, kv: new MemoryKvStore(), now: () => fake.now });
  const deliveries: Delivery[] = [];
  const realFetch = globalThis.fetch;
  // The remote server: a GET gives an actor document, a POST is a delivery to an inbox.
  globalThis.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
    const request = new Request(input, init);
    if (request.method === "GET") {
      fetched.push(request.url);
      return new Response(JSON.stringify(await remoteActor(request.url.split("#")[0])), { headers: { "content-type": AS2 } });
    }
    deliveries.push({ url: request.url, request: request.clone(), body: JSON.parse(await request.text()) });
    return new Response(null, { status: 202 });
  };
  const post = async (path: string, activity: Activity | Record<string, unknown>, options: { key?: CryptoKey; keyId?: string; sign?: boolean; headers?: Record<string, string> } = {}) => {
    const document = "toJsonLd" in activity ? await (activity as Activity).toJsonLd() as Record<string, unknown> : activity;
    let request = new Request(`${ORIGIN}${path}`, { method: "POST", headers: { "content-type": AS2, ...options.headers }, body: JSON.stringify(document) });
    if (options.sign !== false) {
      const actor = typeof document.actor === "string" ? document.actor : "https://remote.example/users/bob";
      request = await signRequest(request, options.key ?? remoteKeys.privateKey, new URL(options.keyId ?? `${actor}#main-key`));
    }
    const response = await sidecar.handle(request);
    return { status: response.status, text: await response.text(), headers: response.headers };
  };
  return { fake, sidecar, post, deliveries, fetched, loader, restore: () => (globalThis.fetch = realFetch) };
}

// The Follow of the contract fixture: the event that the sidecar makes from it must be equal to the request body of the fixture.
function fixtureFollow(): Follow {
  const body = fixture("inbox_event_follow").request.body as { event_id: string; actor: { iri: string }; object_iri: string };
  return new Follow({ id: new URL(body.event_id), actor: new URL(body.actor.iri), object: new URL(body.object_iri) });
}

function withBobProfile(event: Record<string, unknown>): Record<string, unknown> {
  const actor = event.actor as Record<string, unknown>;
  return {
    ...event,
    actor: {
      ...actor,
      profile: { handle: "@bob@remote.example", name: null, actor_type: "Person", url: null, icon: null, image: null, locked: false, indexable: false, gateways: [] },
    },
  };
}

Deno.test("a signed Follow gives an Accept that is signed with the key of the followed actor", async () => {
  const { fake, post, deliveries, loader, sidecar, restore } = await setup();
  try {
    const response = await post(`/ap/actors/${ALICE}/inbox`, fixtureFollow());
    assert.ok(response.status === 202 || response.status === 200, `status ${response.status}: ${response.text}`);
    // The event is the request of the contract fixture plus extracted actor profile metadata, and the decision came from Claire.
    assert.deepEqual(fake.events, [withBobProfile(fixture("inbox_event_follow").request.body as Record<string, unknown>)]);
    assert.deepEqual(sidecar.counters, { accepted: 1, rejected: 0, ignored: 0, blocked: 0, dropped: 0 });

    assert.equal(deliveries.length, 1);
    const [accept] = deliveries;
    assert.equal(accept.url, "https://remote.example/users/bob/inbox");
    assert.equal(accept.body.type, "Accept");
    assert.equal(accept.body.actor, ALICE_URL);
    assert.ok(String(accept.body.id).startsWith(`${ALICE_URL}#accepts/`));
    const object = accept.body.object as Record<string, unknown>;
    assert.equal(object.type, "Follow");
    assert.equal(object.id, "https://remote.example/activities/123");
    assert.equal(object.actor, "https://remote.example/users/bob");
    assert.equal(object.object, `${ORIGIN}/ap/actors/${ALICE}`);

    // The remote server verifies the delivery with the public key in the actor document of the sidecar.
    const remoteLoader = async (url: string) => {
      if (!url.startsWith(`${ORIGIN}/`)) return await loader(url);
      const answer = await sidecar.handle(new Request(url, { headers: { accept: AS2 } }));
      return { contextUrl: null, documentUrl: url, document: await answer.json() };
    };
    const key = await verifyRequest(accept.request, { documentLoader: remoteLoader, contextLoader: remoteLoader });
    assert.equal(key?.ownerId?.href, ALICE_URL);
    // No private key and no service key is in the delivery.
    assert.ok(!JSON.stringify(accept.body).includes('"d"'));
  } finally {
    restore();
  }
});

Deno.test("a repeated Follow with a new activity ID gets the same decision and a second Accept", async () => {
  const { fake, post, deliveries, restore } = await setup();
  try {
    fake.decision = ACCEPTED;
    for (const id of ["a1", "a2"]) {
      await post(`/ap/actors/${ALICE}/inbox`, new Follow({ id: new URL(`https://remote.example/activities/${id}`), actor: new URL("https://remote.example/users/bob"), object: new URL(ALICE_URL) }));
    }
    assert.equal(fake.events.length, 2);
    assert.deepEqual(deliveries.map((d) => d.body.type), ["Accept", "Accept"]);
    assert.notEqual(deliveries[0].body.id, deliveries[1].body.id);
  } finally {
    restore();
  }
});

Deno.test("an invalid signature gets 401 and Claire gets no event", async () => {
  const { fake, post, deliveries, restore } = await setup();
  try {
    const other = await generateCryptoKeyPair("RSASSA-PKCS1-v1_5");
    const forged = await post(`/ap/actors/${ALICE}/inbox`, fixtureFollow(), { key: other.privateKey });
    assert.equal(forged.status, 401);
    const unsigned = await post(`/ap/actors/${ALICE}/inbox`, fixtureFollow(), { sign: false });
    assert.equal(unsigned.status, 401);
    // A valid signature of a different actor is not valid for this activity.
    const stolen = await post("/ap/inbox", fixtureFollow(), { keyId: "https://other.example/users/mallory#main-key" });
    assert.equal(stolen.status, 401);
    assert.deepEqual(fake.events, []);
    assert.deepEqual(deliveries, []);
  } finally {
    restore();
  }
});

Deno.test("a blocked domain gets 403 after the signature check, no event, and no reply", async () => {
  const { fake, post, deliveries, sidecar, restore } = await setup();
  try {
    const follow = new Follow({ id: new URL("https://sub.blocked.example/activities/9"), actor: new URL("https://sub.blocked.example/users/eve"), object: new URL(ALICE_URL) });
    const signed = await post(`/ap/actors/${ALICE}/inbox`, follow);
    assert.equal(signed.status, 403);
    assert.equal((await post("/ap/inbox", new Follow({ id: new URL("https://blocked.example/activities/10"), actor: new URL("https://blocked.example/users/eve"), object: new URL(ALICE_URL) }))).status, 403);
    // Without a valid signature the answer is 401: the request learns nothing about the blocks.
    assert.equal((await post(`/ap/actors/${ALICE}/inbox`, follow, { sign: false })).status, 401);
    assert.deepEqual(fake.events, []);
    assert.deepEqual(deliveries, []);
    assert.equal(sidecar.counters.blocked, 2);
    assert.equal(await sidecar.isBlocked("notblocked.example"), false);
    assert.equal(await sidecar.isBlocked("example"), false);
  } finally {
    restore();
  }
});

Deno.test("the rules for other servers stay in memory until the entity tag in the config changes", async () => {
  const { fake, sidecar, restore } = await setup();
  try {
    const blockCalls = () => fake.calls.filter((c) => c.endsWith("/server-rules")).length;
    assert.equal(await sidecar.isBlocked("blocked.example"), true);
    assert.equal(await sidecar.isBlocked("remote.example"), false);
    fake.now += 600;
    assert.equal(await sidecar.isBlocked("BLOCKED.example."), true);
    assert.equal(blockCalls(), 1);

    fake.config = { server_rules_etag: '"changed"' };
    fake.overrides.set("GET /internal/federation/v1/server-rules", { status: 200, response: { suspended: ["remote.example", "192.0.2.7"], unavailable: ["down.example"], reject_media: ["media.example"], purged: [], private_allowlist: [] } });
    fake.now += 600;
    assert.equal(await sidecar.isBlocked("remote.example"), true);
    assert.equal(await sidecar.isBlocked("blocked.example"), false);
    assert.equal(await sidecar.isBlocked("192.0.2.7"), true);
    assert.equal(await sidecar.isBlocked("2.7"), false);
    // An unavailable host is an exact host, and it is not a blocked domain. A domain with the option "reject media files" only is not blocked.
    assert.equal(await sidecar.isUnavailable("DOWN.example."), true);
    assert.equal(await sidecar.isUnavailable("sub.down.example"), false);
    assert.equal(await sidecar.isUnavailable("remote.example"), false);
    assert.equal(await sidecar.isBlocked("down.example"), false);
    assert.equal(await sidecar.isBlocked("media.example"), false);
    assert.equal(blockCalls(), 2);
  } finally {
    restore();
  }
});

Deno.test("Undo(Follow) and Delete of the actor go to Claire with the fields of the contract, and get no reply", async () => {
  const { fake, post, deliveries, restore } = await setup();
  try {
    const bob = new URL("https://remote.example/users/bob");
    const undo = new Undo({ id: new URL("https://remote.example/activities/124"), actor: bob, object: new Follow({ id: new URL("https://remote.example/activities/123"), actor: bob, object: new URL(`${ORIGIN}/ap/actors/${ALICE}`) }) });
    await post(`/ap/actors/${ALICE}/inbox`, undo);
    assert.deepEqual(fake.events[0], withBobProfile(fixture("inbox_event_undo_follow").request.body as Record<string, unknown>));

    // The shared inbox has no recipient.
    await post("/ap/inbox", new Delete({ id: new URL("https://remote.example/activities/125"), actor: bob, object: bob }));
    assert.deepEqual(fake.events[1], withBobProfile(fixture("inbox_event_delete_actor").request.body as Record<string, unknown>));
    assert.deepEqual(deliveries, []);
  } finally {
    restore();
  }
});

Deno.test("a type outside the v1 set goes to Claire, is counted as ignored, and gets no reply", async () => {
  const { fake, post, deliveries, sidecar, restore } = await setup();
  try {
    fake.decision = { decision: "ignored", reply: null, reason: "unsupported_type" };
    const response = await post(`/ap/actors/${ALICE}/inbox`, new Announce({ id: new URL("https://remote.example/activities/130"), actor: new URL("https://remote.example/users/bob"), object: new URL(`${ORIGIN}/ap/objects/1`) }));
    assert.ok(response.status < 300);
    assert.equal(fake.events[0].type, "Announce");
    assert.equal(sidecar.counters.ignored, 1);
    assert.deepEqual(deliveries, []);
  } finally {
    restore();
  }
});

Deno.test("a rejected Follow gets a Reject only when the followed actor has a key", async () => {
  const { fake, post, deliveries, sidecar, restore } = await setup();
  try {
    const bob = new URL("https://remote.example/users/bob");
    // The Follow of alice came to the shared inbox, and Claire refused it for a reason that permits a reply.
    fake.decision = { decision: "rejected", reply: null, reason: "recipient_mismatch" };
    await post("/ap/inbox", new Follow({ id: new URL("https://remote.example/activities/140"), actor: bob, object: new URL(ALICE_URL) }));
    assert.equal(deliveries.length, 1);
    assert.equal(deliveries[0].body.type, "Reject");
    assert.equal(deliveries[0].body.actor, ALICE_URL);
    assert.equal((deliveries[0].body.object as Record<string, unknown>).id, "https://remote.example/activities/140");

    // An account that is not an actor has no key: no reply. A blocked domain gets no delivery.
    for (const reason of ["not_an_actor", "blocked_domain", "invalid_actor"]) {
      fake.decision = { decision: "rejected", reply: null, reason };
      await post("/ap/inbox", new Follow({ id: new URL(`https://remote.example/activities/${reason}`), actor: bob, object: new URL(ALICE_URL) }));
    }
    assert.equal(deliveries.length, 1);
    assert.equal(sidecar.counters.rejected, 4);
  } finally {
    restore();
  }
});

Deno.test("when the internal API is not available the inbox gives no success answer and sends no reply", async () => {
  const { fake, post, deliveries, sidecar, restore } = await setup();
  try {
    // The config and the blocks are in memory. Then Claire stops.
    await sidecar.isBlocked("remote.example");
    fake.failStatus = 503;
    const response = await post(`/ap/actors/${ALICE}/inbox`, fixtureFollow());
    assert.ok(response.status >= 500, `status ${response.status}`);
    assert.deepEqual(deliveries, []);
    assert.equal(sidecar.counters.accepted, 0);
  } finally {
    restore();
  }
});

Deno.test("a body larger than the inbox limit gets 413 before the signature check", async () => {
  const { fake, post, restore } = await setup();
  try {
    fake.config = { limits: { inbox_body_bytes: 600 } };
    const large = { "@context": "https://www.w3.org/ns/activitystreams", id: "https://remote.example/activities/big", type: "Follow", actor: "https://remote.example/users/bob", object: ALICE_URL, summary: "x".repeat(700) };
    assert.equal((await post(`/ap/actors/${ALICE}/inbox`, large, { sign: false })).status, 413);
    assert.equal((await post("/ap/inbox", large)).status, 413);
    assert.deepEqual(fake.events, []);
  } finally {
    restore();
  }
});

Deno.test("inbox paths accept POST only, and are 404 when federation is not active or the account is not an actor", async () => {
  const { fake, post, sidecar, restore } = await setup();
  try {
    for (const path of [`/ap/actors/${ALICE}/inbox`, "/ap/inbox"]) {
      const get = await sidecar.handle(new Request(`${ORIGIN}${path}`, { headers: { accept: AS2 } }));
      assert.equal(get.status, 405);
      assert.equal(get.headers.get("allow"), "POST");
    }
    assert.equal((await post("/ap/actors/316412345678901234/inbox", fixtureFollow())).status, 404);
    assert.equal((await post(`/ap/actors/${ALICE}`, fixtureFollow())).status, 405);
    assert.deepEqual(fake.events, []);
  } finally {
    restore();
  }
});

Deno.test("the followers collection paginates publicly and hides items when hide_collections is true", async () => {
  const { fake, sidecar, restore } = await setup();
  try {
    fake.overrides.set(`GET /internal/federation/v1/actors/${ALICE}/followers?limit=1`, { status: 200, response: { ...fixture("followers").response, items: [(fixture("followers").response.items as unknown[])[0]] } });
    fake.overrides.set(`GET /internal/federation/v1/actors/${ALICE}/followers?limit=${COLLECTION_PAGE_SIZE}`, {
      status: 200,
      response: {
        public_id: ALICE,
        total: 3,
        items: [...(fixture("followers").response.items as unknown[]), ...(fixture("followers_next").response.items as unknown[])],
        next_max_id: null,
      },
    });
    const actor = await (await sidecar.handle(new Request(ALICE_URL, { headers: { accept: AS2 } }))).json();
    assert.equal(actor.followers, `${ALICE_URL}/followers`);

    const publicRes = await sidecar.handle(new Request(`${ALICE_URL}/followers`, { headers: { accept: AS2 } }));
    assert.equal(publicRes.status, 200);
    const publicCollection = await publicRes.json();
    assert.equal(publicCollection.id, `${ALICE_URL}/followers`);
    assert.equal(publicCollection.type, "OrderedCollection");
    assert.equal(publicCollection.totalItems, 3);
    assert.equal(publicCollection.first, `${ALICE_URL}/followers?cursor=`);

    const firstPage = await (await sidecar.handle(new Request(publicCollection.first, { headers: { accept: AS2 } }))).json();
    assert.deepEqual(firstPage.orderedItems, [
      "https://remote.example/users/u3",
      "https://remote.example/users/u2",
      "https://remote.example/users/u1",
    ]);

    fake.overrides.set(`GET /internal/federation/v1/actors/${ALICE}`, { status: 200, response: { ...fixture("actor").response, hide_collections: true } });
    const response = await sidecar.handle(new Request(`${ALICE_URL}/followers`, { headers: { accept: AS2 } }));
    assert.equal(response.status, 200);
    const text = await response.text();
    const collection = JSON.parse(text);
    assert.equal(collection.id, `${ALICE_URL}/followers`);
    assert.equal(collection.type, "OrderedCollection");
    assert.equal(collection.totalItems, 3);
    assert.equal(collection.first, undefined);
    assert.ok(collection.orderedItems === undefined || collection.orderedItems.length === 0);
    assert.ok(!text.includes("remote.example"), "no follower is in the hidden public collection");

    // An account that is not an actor, and the server actor, have no collection.
    for (const id of ["316412345678901234", "server"]) {
      assert.equal((await sidecar.handle(new Request(`${ORIGIN}/ap/actors/${id}/followers`, { headers: { accept: AS2 } }))).status, 404);
    }
  } finally {
    restore();
  }
});

Deno.test("the delivery code reads all follower pages from Claire", async () => {
  const { sidecar, restore } = await setup();
  try {
    const recipients = await sidecar.followerRecipients(ALICE, 2);
    const expected = [...(fixture("followers").response.items as { actor_iri: string }[]), ...(fixture("followers_next").response.items as { actor_iri: string }[])];
    assert.deepEqual(recipients.map((r) => r.id?.href), expected.map((item) => item.actor_iri));
    assert.equal(recipients[0].inboxId?.href, "https://remote.example/users/u3/inbox");
    assert.equal(recipients[0].endpoints?.sharedInbox?.href, "https://remote.example/inbox");
    assert.equal(recipients[1].endpoints, null);
    assert.deepEqual(await sidecar.followerRecipients("316412345678901234"), []);
  } finally {
    restore();
  }
});

Deno.test("an RFC 9421 signed Follow passes when TLS terminates at a proxy forwarding plain HTTP", async () => {
  const { fake, deliveries, sidecar, restore } = await setup();
  try {
    const follow = fixtureFollow();
    const document = await follow.toJsonLd() as Record<string, unknown>;
    const actor = typeof document.actor === "string" ? document.actor : "https://remote.example/users/bob";
    const signed = await signRequest(
      new Request(`${ORIGIN}/ap/actors/${ALICE}/inbox`, { method: "POST", headers: { "content-type": AS2 }, body: JSON.stringify(document) }),
      remoteKeys.privateKey,
      new URL(`${actor}#main-key`),
      { spec: "rfc9421" },
    );
    assert.match(signed.headers.get("signature-input") ?? "", /"@target-uri"/);
    const proxied = new Request(signed.url.replace(/^https:/, "http:"), { method: "POST", headers: signed.headers, body: await signed.arrayBuffer() });
    const response = await sidecar.handle(proxied);
    assert.equal(response.status, 202);
    assert.deepEqual(fake.events, [withBobProfile(fixture("inbox_event_follow").request.body as Record<string, unknown>)]);
    assert.equal(deliveries.length, 1);
    assert.equal(deliveries[0].body.type, "Accept");
  } finally {
    restore();
  }
});

Deno.test("inboxChallengePolicy emits RFC 9421 Accept-Signature on 401 signature failures", async () => {
  const { post, restore } = await setup();
  try {
    const unsigned = await post(`/ap/actors/${ALICE}/inbox`, fixtureFollow(), { sign: false });
    assert.equal(unsigned.status, 401);
    const challenge = unsigned.headers.get("accept-signature") ?? "";
    assert.match(challenge, /"@method"/);
    assert.match(challenge, /"@target-uri"/);
    assert.match(challenge, /"@authority"/);
    assert.match(challenge, /"content-digest"/);
    assert.equal(unsigned.headers.get("cache-control"), "no-store");
    assert.equal(unsigned.headers.get("vary"), "Accept, Signature");
  } finally {
    restore();
  }
});

Deno.test("Add and Remove inbox activities forward target_iri and object_iri to Claire", async () => {
  const { fake, post, restore } = await setup();
  try {
    fake.decision = { decision: "accepted", reply: null, reason: null };
    const bob = new URL("https://remote.example/users/bob");
    const featured = new URL("https://remote.example/users/bob/featured");
    const noteId = new URL("https://remote.example/notes/10");
    assert.equal((await post(`/ap/actors/${ALICE}/inbox`, new Add({ id: new URL("https://remote.example/activities/add-1"), actor: bob, object: noteId, target: featured }))).status, 202);
    assert.equal((await post("/ap/inbox", new Remove({ id: new URL("https://remote.example/activities/remove-1"), actor: bob, object: noteId, target: featured }))).status, 202);
    assert.deepEqual(fake.events.map((e) => ({ type: e.type, object_iri: e.object_iri, target_iri: e.target_iri, recipient_public_id: e.recipient_public_id })), [
      { type: "Add", object_iri: noteId.href, target_iri: featured.href, recipient_public_id: ALICE },
      { type: "Remove", object_iri: noteId.href, target_iri: featured.href, recipient_public_id: null },
    ]);
  } finally {
    restore();
  }
});

Deno.test("reply Create forwarding sends proof-signed activities via forwardActivity and skips unsigned ones", async () => {
  const { fake, post, deliveries, restore } = await setup();
  try {
    const bob = new URL("https://remote.example/users/bob");
    fake.followed.add(bob.href);
    // Alice has one follower on the sender's origin (excluded by excludeBaseUris) and one on other.example (forwarded).
    fake.overrides.set(`GET /internal/federation/v1/actors/${ALICE}/followers?limit=80`, {
      status: 200,
      response: {
        public_id: ALICE,
        total: 2,
        items: [
          { id: "1", actor_iri: "https://remote.example/users/u1", inbox_iri: "https://remote.example/users/u1/inbox", shared_inbox_iri: "https://remote.example/inbox" },
          { id: "2", actor_iri: "https://other.example/users/carol", inbox_iri: "https://other.example/users/carol/inbox", shared_inbox_iri: "https://other.example/inbox" },
        ],
        next_max_id: null,
      },
    });
    fake.timelineDecision = { decision: "accepted", reason: null, items: 1, notices: [], forward_actor_public_ids: [ALICE] };

    // Proof-signed reply Create is forwarded with its original proof to other.example only.
    const reply = new Note({
      id: new URL("https://remote.example/notes/reply-1"),
      attribution: bob,
      content: "<p>A proof-signed reply</p>",
      replyTarget: new URL(`${ORIGIN}/ap/objects/816412345678901234`),
      to: PUBLIC_COLLECTION,
    });
    const signedCreate = await signObject(
      new Create({ id: new URL("https://remote.example/activities/reply-1"), actor: bob, object: reply, to: PUBLIC_COLLECTION }),
      remoteEdKeys.privateKey,
      new URL("https://remote.example/users/bob#ed25519-key"),
    );
    assert.equal((await post(`/ap/actors/${ALICE}/inbox`, signedCreate)).status, 202);
    assert.equal(deliveries.length, 1);
    assert.equal(deliveries[0].url, "https://other.example/inbox");
    assert.equal(deliveries[0].body.id, "https://remote.example/activities/reply-1");
    assert.ok("proof" in deliveries[0].body);

    // HTTP-signed-only reply Create (no OIP/LDS proof) is skipped cleanly by skipIfUnsigned: true.
    deliveries.length = 0;
    const unsignedReply = new Note({
      id: new URL("https://remote.example/notes/reply-2"),
      attribution: bob,
      content: "<p>An unsigned reply</p>",
      replyTarget: new URL(`${ORIGIN}/ap/objects/816412345678901234`),
      to: PUBLIC_COLLECTION,
    });
    assert.equal((await post(`/ap/actors/${ALICE}/inbox`, new Create({ id: new URL("https://remote.example/activities/reply-2"), actor: bob, object: unsignedReply, to: PUBLIC_COLLECTION }))).status, 202);
    assert.equal(deliveries.length, 0);
  } finally {
    restore();
  }
});

Deno.test("inbound Flag and Block / Undo(Block) forward object_iris, report_content, and object_iri to Claire", async () => {
  const { fake, post, restore } = await setup();
  try {
    fake.decision = { decision: "accepted", reply: null, reason: null };
    const bob = new URL("https://remote.example/users/bob");
    const reportedPost = new URL(`${ORIGIN}/ap/objects/816412345678901234`);
    const flag = new Flag({
      id: new URL("https://remote.example/activities/flag-1"),
      actor: bob,
      objects: [new URL(ALICE_URL), reportedPost],
      content: "Harassment report",
    });
    assert.equal((await post("/ap/inbox", flag)).status, 202);
    assert.equal((await post(`/ap/actors/${ALICE}/inbox`, new Block({ id: new URL("https://remote.example/activities/block-1"), actor: bob, object: new URL(ALICE_URL) }))).status, 202);
    assert.equal((await post(`/ap/actors/${ALICE}/inbox`, new Undo({ id: new URL("https://remote.example/activities/unblock-1"), actor: bob, object: new Block({ id: new URL("https://remote.example/activities/block-1"), actor: bob, object: new URL(ALICE_URL) }) }))).status, 202);

    assert.deepEqual(fake.events.map((e) => ({ type: e.type, object_type: e.object_type, object_iri: e.object_iri, object_iris: e.object_iris, report_content: e.report_content })), [
      { type: "Flag", object_type: null, object_iri: ALICE_URL, object_iris: [ALICE_URL, reportedPost.href], report_content: "Harassment report" },
      { type: "Block", object_type: null, object_iri: ALICE_URL, object_iris: [], report_content: null },
      { type: "Undo", object_type: "Block", object_iri: ALICE_URL, object_iris: [], report_content: null },
    ]);
  } finally {
    restore();
  }
});

Deno.test("a signed portable Follow receives an Accept that references the Follow IRI cleanly without failing compound proofs", async () => {
  const { fake, sidecar, deliveries, restore } = await setup();
  try {
    fake.decision = ACCEPTED;
    const erinDid = await didKeyMaterialFromPair(remoteEdKeys.privateKey, remoteEdKeys.publicKey);
    const erinOrigin = "https://other.example";
    const erinActor = `${erinOrigin}/.well-known/apgateway/${erinDid.did}/ap/actors/erin`;
    const followId = new URL(`${erinActor}#follows/99`);
    const signedErin = await signObject(
      new Person({
        id: new URL(erinActor),
        preferredUsername: "erin",
        inbox: new URL(`${erinActor}/inbox`),
        endpoints: new Endpoints({ sharedInbox: new URL(`${erinOrigin}/inbox`) }),
        publicKey: new CryptographicKey({ id: new URL(`${erinActor}#main-key`), owner: new URL(erinActor), publicKey: remoteKeys.publicKey }),
        assertionMethod: new Multikey({ id: erinDid.verificationMethod, controller: new URL(erinActor), publicKey: erinDid.publicKey }),
      }),
      erinDid.privateKey,
      erinDid.verificationMethod,
    );
    const erinJson = await signedErin.toJsonLd();
    const setupFetch = globalThis.fetch;
    globalThis.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
      const request = new Request(input, init);
      if (request.method === "GET" && request.url.startsWith(erinActor)) return new Response(JSON.stringify(erinJson), { headers: { "content-type": AS2 } });
      return await setupFetch(request);
    };
    const signedFollow = await signObject(new Follow({ id: followId, actor: new URL(erinActor), object: new URL(ALICE_URL) }), erinDid.privateKey, erinDid.verificationMethod);
    const followReq = await signRequest(new Request(`${ORIGIN}/ap/actors/${ALICE}/inbox`, { method: "POST", headers: { "content-type": AS2 }, body: JSON.stringify(await signedFollow.toJsonLd()) }), remoteKeys.privateKey, new URL(`${erinActor}#main-key`));
    const res = await sidecar.handle(followReq);
    assert.ok(res.status === 202 || res.status === 200, `status ${res.status}: ${await res.text()}`);
    assert.equal(fake.events.length, 1);
    assert.equal(deliveries.length, 1);
    assert.equal(deliveries[0].body.type, "Accept");
    assert.equal(deliveries[0].body.object, followId.href);
    assert.ok("proof" in deliveries[0].body);

    const receiverFake = fakeClaire();
    receiverFake.config.canonical_origin = erinOrigin;
    receiverFake.decision = ACCEPTED;
    const receiverSidecar = new Sidecar({ api: new InternalApi({ key: KEY, transport: receiverFake.transport, now: () => receiverFake.now }), kv: new MemoryKvStore(), now: () => receiverFake.now });
    const aliceActorJson = await (await sidecar.handle(new Request(ALICE_URL, { headers: { accept: AS2 } }))).json();
    globalThis.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
      const request = new Request(input, init);
      if (request.method === "GET" && request.url.startsWith(ALICE_URL.split("#")[0])) return new Response(JSON.stringify(aliceActorJson), { headers: { "content-type": AS2 } });
      return await setupFetch(request);
    };
    const acceptDeliveryReq = new Request(`${erinOrigin}/ap/inbox`, { method: "POST", headers: deliveries[0].request.headers, body: JSON.stringify(deliveries[0].body) });
    const acceptRes = await receiverSidecar.handle(acceptDeliveryReq);
    assert.equal(acceptRes.status, 202, `expected 202 on receiver inbox, got ${acceptRes.status}: ${await acceptRes.text()}`);
  } finally {
    restore();
  }
});

Deno.test("inbound portable Undo(Like) with fragment ID preserves object_type Like and object_iri without actor resolution conflict", async () => {
  const { fake, sidecar, restore } = await setup();
  try {
    fake.decision = { decision: "accepted", reply: null, reason: null };
    const erinDid = await didKeyMaterialFromPair(remoteEdKeys.privateKey, remoteEdKeys.publicKey);
    const erinOrigin = "https://other.example";
    const erinActor = `${erinOrigin}/.well-known/apgateway/${erinDid.did}/ap/actors/erin`;
    const localNote = `${ORIGIN}/.well-known/apgateway/${ALICE_DID}/ap/objects/816412345678901234`;
    const signedErin = await signObject(
      new Person({
        id: new URL(erinActor),
        preferredUsername: "erin",
        inbox: new URL(`${erinActor}/inbox`),
        endpoints: new Endpoints({ sharedInbox: new URL(`${erinOrigin}/inbox`) }),
        publicKey: new CryptographicKey({ id: new URL(`${erinActor}#main-key`), owner: new URL(erinActor), publicKey: remoteKeys.publicKey }),
        assertionMethod: new Multikey({ id: erinDid.verificationMethod, controller: new URL(erinActor), publicKey: erinDid.publicKey }),
      }),
      erinDid.privateKey,
      erinDid.verificationMethod,
    );
    const erinJson = await signedErin.toJsonLd();
    const realFetch = globalThis.fetch;
    globalThis.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
      const req = new Request(input, init);
      if (req.method === "GET" && req.url.startsWith(erinActor)) return new Response(JSON.stringify(erinJson), { headers: { "content-type": AS2 } });
      return await realFetch(req);
    };
    const like = await signObject(new Like({ id: new URL(`${erinActor}#likes/11`), actor: new URL(erinActor), object: new URL(localNote) }), erinDid.privateKey, erinDid.verificationMethod);
    const undo = await signObject(new Undo({ id: new URL(`${erinActor}#likes/11/undo`), actor: new URL(erinActor), object: like }), erinDid.privateKey, erinDid.verificationMethod);
    const req = await signRequest(new Request(`${ORIGIN}/ap/actors/${ALICE}/inbox`, { method: "POST", headers: { "content-type": AS2 }, body: JSON.stringify(await undo.toJsonLd()) }), remoteKeys.privateKey, new URL(`${erinActor}#main-key`));
    const res = await sidecar.handle(req);
    assert.equal(res.status, 202, await res.text());
    assert.equal(fake.events.length, 1);
    assert.equal(fake.events[0].type, "Undo");
    assert.equal(fake.events[0].object_type, "Like");
    assert.equal(fake.events[0].object_iri, localNote);
  } finally {
    restore();
  }
});

Deno.test("inbound Move verifies target actor alsoKnownAs and rejects missing alias, mismatched object, self-move, or blocked target", async () => {
  const { fake, sidecar, restore } = setup();
  try {
    fake.decision = { decision: "accepted", reply: null, reason: null };
    const oldDid = await didKeyMaterialFromPair(remoteEdKeys.privateKey, remoteEdKeys.publicKey);
    const oldActor = `https://remote.example/.well-known/apgateway/${oldDid.did}/ap/actors/old-erin`;
    const newActorKeys = await generateCryptoKeyPair("Ed25519");
    const newDid = await didKeyMaterialFromPair(newActorKeys.privateKey, newActorKeys.publicKey);
    const newActor = `https://other.example/.well-known/apgateway/${newDid.did}/ap/actors/new-erin`;
    const noAliasTarget = "https://other.example/users/no-alias";

    const buildRemotePerson = async (id: string, keyPair: CryptoKeyPair, didMat: Awaited<ReturnType<typeof didKeyMaterialFromPair>> | null, aliases: string[] = []) => {
      const person = new Person({
        id: new URL(id),
        preferredUsername: "erin",
        inbox: new URL(`${id}/inbox`),
        publicKey: new CryptographicKey({ id: new URL(`${id}#main-key`), owner: new URL(id), publicKey: remoteKeys.publicKey }),
        assertionMethods: didMat ? [new Multikey({ id: didMat.verificationMethod, controller: new URL(didMat.did), publicKey: keyPair.publicKey })] : [],
        aliases: aliases.map((a) => new URL(a)),
      });
      const signed = didMat ? await signObject(person, didMat.privateKey, didMat.verificationMethod) : person;
      return await signed.toJsonLd();
    };

    const oldJson = await buildRemotePerson(oldActor, remoteEdKeys, oldDid);
    const newJson = await buildRemotePerson(newActor, newActorKeys, newDid, [oldActor]);
    const noAliasJson = await buildRemotePerson(noAliasTarget, newActorKeys, null, []);

    const realFetch = globalThis.fetch;
    globalThis.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
      const req = new Request(input, init);
      if (req.method === "GET" && req.url.startsWith(oldActor)) return new Response(JSON.stringify(oldJson), { headers: { "content-type": AS2 } });
      if (req.method === "GET" && req.url.startsWith(newActor)) return new Response(JSON.stringify(newJson), { headers: { "content-type": AS2 } });
      if (req.method === "GET" && req.url.startsWith(noAliasTarget)) return new Response(JSON.stringify(noAliasJson), { headers: { "content-type": AS2 } });
      return await realFetch(req);
    };

    const sendMove = async (idSuffix: string, objectUrl: string, targetUrl: string) => {
      const move = await signObject(new Move({ id: new URL(`${oldActor}#moves/${idSuffix}`), actor: new URL(oldActor), object: new URL(objectUrl), target: new URL(targetUrl) }), oldDid.privateKey, oldDid.verificationMethod);
      const req = await signRequest(new Request(`${ORIGIN}/ap/actors/${ALICE}/inbox`, { method: "POST", headers: { "content-type": AS2 }, body: JSON.stringify(await move.toJsonLd()) }), remoteKeys.privateKey, new URL(`${oldActor}#main-key`));
      const res = await sidecar.handle(req);
      assert.equal(res.status, 202, await res.text());
    };

    // Valid portable Move whose target alsoKnownAs includes oldActor forwards object_iri=oldActor and target_iri=newActor.
    await sendMove("ok", oldActor, newActor);
    assert.equal(fake.events.length, 1);
    assert.equal(fake.events[0].type, "Move");
    assert.equal(fake.events[0].object_type, null);
    assert.equal(fake.events[0].object_iri, oldActor);
    assert.equal(fake.events[0].target_iri, newActor);

    // Missing alsoKnownAs, mismatched object, self-move, and blocked target domain are dropped without inbox events.
    await sendMove("no-alias", oldActor, noAliasTarget);
    await sendMove("mismatch", "https://remote.example/users/someone-else", newActor);
    await sendMove("self", oldActor, oldActor);
    await sendMove("blocked", oldActor, "https://blocked.example/users/new-erin");
    assert.equal(fake.events.length, 1);
  } finally {
    restore();
  }
});
